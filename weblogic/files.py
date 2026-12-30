"""Reading and writing captures: sigrok sessions (.sr), VCD, CSV and raw samples."""
from __future__ import annotations

import configparser
import io
import json
import re
import zipfile
from pathlib import Path

import numpy as np

from .capture import DTYPES, Capture, Writer

STEP = 1 << 22
SETUP = "web-logic.json"                     # extra member of our .sr files: names, colours, decoders...  Other programs ignore it


class FileError(Exception):
    pass


def parse_rate(s) -> int:
    m = re.fullmatch(r"\s*([\d.]+)\s*([kKmMG]?)\s*(Hz)?\s*", str(s))
    if not m:
        raise FileError(f"not a sample rate: {s!r}")
    return round(float(m[1]) * {"": 1, "k": 1e3, "K": 1e3, "M": 1e6, "m": 1e6, "G": 1e9}[m[2]])


def _unit(channels: int) -> int:
    if channels > 32:
        raise FileError(f"{channels} channels: the most that can be shown is 32")
    return 1 if channels <= 8 else 2 if channels <= 16 else 4


# ---------------------------------------------------------------- reading
def load(path: Path, name: str, folder: Path, opts: dict | None = None) -> dict:
    """Import a file into an empty capture folder.  Returns {"names": [...], "setup": {...} | None}."""
    ext, opts = name.lower().rsplit(".", 1)[-1], opts or {}
    with open(path, "rb") as f:
        head = f.read(4)
    if head[:2] == b"PK" or ext == "sr":
        return _load_sr(path, folder)
    if ext == "vcd":
        return _load_vcd(path, folder)
    if ext == "csv":
        return _load_csv(path, folder, opts)
    return _load_raw(path, folder, opts)


def _load_sr(path: Path, folder: Path) -> dict:
    try:
        z = zipfile.ZipFile(path)
        ini = configparser.ConfigParser(strict=False, interpolation=None)
        ini.read_string("\n".join(x.strip() for x in z.read("metadata").decode().splitlines()))       # old files indent some of the keys
        dev = next(ini[s] for s in ini.sections() if s.startswith("device"))
    except (zipfile.BadZipFile, KeyError, StopIteration, configparser.Error, UnicodeDecodeError) as e:
        raise FileError(f"not a sigrok session file ({e})") from None
    base = dev.get("capturefile")
    if not base:
        raise FileError("this session has no logic channels (analog data is not supported)")
    unit = dev.getint("unitsize", 1)
    probes = {int(m[1]): v for k, v in dev.items() if (m := re.fullmatch(r"probe(\d+)", k))}
    n = max([*probes, dev.getint("total probes", 0) or 1])
    keep = _unit(n)
    parts = [i for i in z.namelist() if re.fullmatch(re.escape(base) + r"(-\d+)?", i)]
    parts.sort(key=lambda i: int(i[len(base) + 1:] or 0))
    total = sum(z.getinfo(i).file_size for i in parts) // unit
    w = Writer(folder, keep, parse_rate(dev.get("samplerate", "0")), max(1, total))
    rest = b""
    for p in parts:
        with z.open(p) as f:
            while b := f.read(STEP * unit):
                b = rest + b
                cut = len(b) // unit * unit
                a, rest = np.frombuffer(b[:cut], np.uint8), b[cut:]
                if unit != keep:
                    m = np.zeros((len(a) // unit, keep), np.uint8)
                    k = min(unit, keep)
                    m[:, :k] = a.reshape(-1, unit)[:, :k]
                    a = m.reshape(-1)
                w.write(a)
    w.close()
    setup = json.loads(z.read(SETUP)) if SETUP in z.namelist() else None
    return {"names": [probes.get(i + 1, f"D{i}") for i in range(n)], "used": [i for i in range(n) if i + 1 in probes], "setup": setup}


def _load_raw(path: Path, folder: Path, opts: dict) -> dict:
    n = int(opts.get("channels") or 8)
    unit, rate = _unit(n), parse_rate(opts.get("rate") or 0)
    if not rate:
        raise FileError("say the sample rate of the file")
    w = Writer(folder, unit, rate, max(1, path.stat().st_size // unit))
    with open(path, "rb") as f:
        while b := f.read(STEP * unit):
            w.write(b[:len(b) // unit * unit])
    w.close()
    return {"names": [f"D{i}" for i in range(n)], "setup": None}


class _Runs:
    """Writes a signal given as (time, value) changes."""

    def __init__(self, w: Writer) -> None:
        self.w, self.t, self.v = w, 0, 0

    def until(self, t: int) -> None:
        n = t - self.t
        while n > 0:
            k = min(n, STEP)
            self.w.write(np.full(k, self.v, DTYPES[self.w.unitsize]))
            n -= k
        self.t = max(t, self.t)


def _load_vcd(path: Path, folder: Path) -> dict:
    ids: dict[str, list[int]] = {}
    names, scale, scope = [], 1e-9, []
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    head, sep, body = text.partition("$enddefinitions")
    if not sep:
        raise FileError("not a VCD file")
    for m in re.finditer(r"\$(\w+)\s+(.*?)\s*\$end", head, re.S):
        k, v = m[1], m[2].split()
        if k == "timescale":
            t = re.fullmatch(r"(\d+)\s*(s|ms|us|ns|ps|fs)", "".join(v))
            if not t:
                raise FileError("unknown time scale")
            scale = int(t[1]) * {"s": 1, "ms": 1e-3, "us": 1e-6, "ns": 1e-9, "ps": 1e-12, "fs": 1e-15}[t[2]]
        elif k == "var" and len(v) >= 4:
            width = int(v[1])
            ids.setdefault(v[2], [])
            if v[0] == "real" or ids[v[2]]:
                continue
            for b in range(width):
                ids[v[2]].append(len(names))
                names.append(v[3] if width == 1 else f"{v[3]}[{width - 1 - b}]")
    if not names:
        raise FileError("the VCD file has no signals")
    unit = _unit(len(names))
    toks = body.split("$end", 1)[-1].split()
    times = np.array([int(t[1:]) for t in toks if t[0] == "#" and t[1:].isdigit()] or [0], dtype=np.int64)
    base = int(times[0])
    step = int(np.gcd.reduce(np.diff(times))) if len(times) > 1 else 1        # the coarsest sampling that keeps every change exact
    step = max(1, step)
    rate = 1 / (scale * step)
    total = int(times[-1] - base) // step + 1
    if total * unit > 1 << 36:
        raise FileError("the VCD file covers too long a time at its resolution")
    w = Writer(folder, unit, max(1, round(rate)), total)
    r, i = _Runs(w), 0
    v = 0
    while i < len(toks):
        t = toks[i]
        c = t[0]
        if c == "#":
            r.until((int(t[1:]) - base) // step)
        elif c in "01xXzZ" and t[1:] in ids:
            for b in ids[t[1:]]:
                r.v = v = v | 1 << b if c == "1" else v & ~(1 << b)
        elif c in "bB" and i + 1 < len(toks):
            i += 1
            chans = ids.get(toks[i], [])
            for b, x in zip(chans, t[1:].rjust(len(chans), "0")):
                v = v | 1 << b if x == "1" else v & ~(1 << b)
            r.v = v
        elif c in "rR":
            i += 1
        i += 1
    r.until(total)
    w.close()
    return {"names": names, "setup": None}


def _load_csv(path: Path, folder: Path, opts: dict) -> dict:
    """Columns of 0 and 1.  A first column with increasing times sets the rate; otherwise each line is a sample."""
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = [ln.strip() for ln in f if ln.strip() and ln.lstrip()[0] not in ";#"]
    if not lines:
        raise FileError("empty file")
    sep = max(",;\t", key=lines[-1].count)
    names = None
    try:
        [float(x) for x in lines[0].split(sep)]
    except ValueError:
        names = [x.strip().strip('"') for x in lines.pop(0).split(sep)]
    try:
        m = np.loadtxt(io.StringIO("\n".join(lines)), delimiter=sep, ndmin=2)
    except ValueError as e:
        raise FileError(f"the CSV file has something other than numbers ({e})") from None
    timed = m.shape[1] > 1 and (not np.isin(m[:, 0], (0, 1)).all() or (names and "time" in names[0].lower()))
    if timed:
        t, m = m[:, 0], m[:, 1:]
        names = names[1:] if names else None
    n = m.shape[1]
    unit = _unit(n)
    v = ((m != 0).astype(np.uint32) << np.arange(n, dtype=np.uint32)).sum(axis=1).astype(DTYPES[unit])
    rate = parse_rate(opts["rate"]) if opts.get("rate") else 0
    if timed and len(t) > 1:
        d = np.diff(t)
        if (d <= 0).any():
            raise FileError("the times of the first column do not increase")
        rate = rate or min(10 ** 9, round(1 / d.min()))
        at = np.round((t - t[0]) * rate).astype(np.int64)
        total = int(at[-1]) + 1
        if total * unit > 1 << 36:
            raise FileError("the file covers too long a time at that rate")
        w = Writer(folder, unit, rate, total)
        r = _Runs(w)
        for a, x in zip(at.tolist(), v.tolist()):
            r.until(a)
            r.v = x
        r.until(total)
    else:
        if not rate:
            raise FileError("the file has no times: say its sample rate")
        w = Writer(folder, unit, rate, len(v))
        w.write(v)
    w.close()
    return {"names": names or [f"D{i}" for i in range(n)], "setup": None}


# ---------------------------------------------------------------- writing
def _changes(cap: Capture, a: int, b: int, mask: int):
    """(positions, values) of the changes, by blocks."""
    s, prev = cap.reader.samples, None
    for i in range(a, b, STEP):
        x = np.asarray(s[i:min(i + STEP, b)]) & DTYPES[cap.unitsize](mask)
        p = np.concatenate([[x[0] if prev is None else prev], x[:-1]])
        at = np.flatnonzero(x != p)
        if prev is None:
            at = np.concatenate([[0], at])
        prev = x[-1]
        yield at + i, x[at]


def _rate_text(r: int) -> str:
    for u, n in (("GHz", 10 ** 9), ("MHz", 10 ** 6), ("kHz", 1000)):
        if r >= n and r % n == 0:
            return f"{r // n} {u}"
    return f"{r} Hz"


def save(cap: Capture, out: Path, fmt: str, chans: list[tuple[int, str]], a: int = 0, b: int | None = None, setup: dict | None = None, every: bool = False) -> None:
    b = min(cap.count, b if b is not None else cap.count)
    a = max(0, min(a, b))
    if b <= a:
        raise FileError("there is nothing to save")
    mask = sum(1 << c for c, _ in chans)
    clean = [(c, re.sub(r"\s+", "_", n.strip()) or f"D{c}") for c, n in chans]
    if fmt == "sr":
        s, unit = cap.reader.samples, cap.unitsize
        n = max(c for c, _ in chans) + 1
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            z.writestr("version", "2")
            z.writestr("metadata", "[global]\nsigrok version=0.5.2\n\n[device 1]\ncapturefile=logic-1\n" f"total probes={n}\nsamplerate={_rate_text(cap.rate)}\n"
                       "total analog=0\n" + "".join(f"probe{c + 1}={nm}\n" for c, nm in clean) + f"unitsize={unit}\n")
            for i, x in enumerate(range(a, b, STEP)):
                z.writestr(f"logic-1-{i + 1}", (np.asarray(s[x:min(x + STEP, b)]) & DTYPES[unit](mask)).tobytes())
            if setup is not None:
                z.writestr(SETUP, json.dumps(setup))
    elif fmt == "bin":
        with open(out, "wb") as f:
            for i in range(a, b, STEP):
                f.write((np.asarray(cap.reader.samples[i:min(i + STEP, b)]) & DTYPES[cap.unitsize](mask)).tobytes())
    elif fmt == "vcd":
        unit, tick = next(((u, n) for u, n in (("ns", 10 ** 9), ("ps", 10 ** 12)) if n % cap.rate == 0), ("ps", 10 ** 12))
        ids = {c: chr(33 + i) for i, (c, _) in enumerate(clean)}
        with open(out, "w") as f:
            f.write(f"$version Lizard Logic $end\n$timescale 1 {unit} $end\n$scope module logic $end\n")
            f.writelines(f"$var wire 1 {ids[c]} {nm} $end\n" for c, nm in clean)
            f.write("$upscope $end\n$enddefinitions $end\n")
            prev = None
            for at, v in _changes(cap, a, b, mask):
                for t, x in zip(at.tolist(), v.tolist()):
                    d = mask if prev is None else x ^ prev
                    f.write(f"#{(t - a) * tick // cap.rate} " + " ".join(f"{x >> c & 1}{ids[c]}" for c, _ in clean if d >> c & 1) + "\n")
                    prev = x
            f.write(f"#{(b - a) * tick // cap.rate}\n")
    elif fmt == "csv":
        with open(out, "w") as f:
            f.write(",".join(["Time[s]", *[nm.replace(",", "_") for _, nm in clean]]) + "\n")
            row = {}
            digits = max(6, len(str(cap.rate)) + 2)

            def put(t, x):
                if x not in row:
                    row[x] = "".join(f",{x >> c & 1}" for c, _ in clean) + "\n"
                f.write(f"{(t - a) / cap.rate:.{digits}f}{row[x]}")
            if every:
                for i in range(a, b, STEP):
                    for t, x in enumerate((np.asarray(cap.reader.samples[i:min(i + STEP, b)])).tolist(), i):
                        put(t, x & mask)
            else:
                last = x = None
                for at, v in _changes(cap, a, b, mask):
                    for t, x in zip(at.tolist(), v.tolist()):
                        put(t, x)
                        last = t
                if last != b - 1:
                    put(b - 1, x)
    else:
        raise FileError(f"unknown format {fmt!r}")
