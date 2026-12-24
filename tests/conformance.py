"""Compares every decoder with the expected results of the sigrok-test project, over its real captures.

    git clone --depth 1 https://github.com/sigrokproject/sigrok-test   (and sigrok-dumps, next to it)
    python tests/conformance.py /path/to/folder [decoder ...]
"""
import configparser
import io
import multiprocessing as mp
import re
import sys
import time
import zipfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent.parent))
from weblogic import srd                                     # noqa: E402


def read_sr(path):
    z = zipfile.ZipFile(path)
    c = configparser.ConfigParser(strict=False)
    c.read_string(z.read("metadata").decode())
    d = c["device 1"]
    unit = int(d["unitsize"])
    base = d["capturefile"]
    names = [n for n in z.namelist() if re.fullmatch(re.escape(base) + r"(-\d+)?", n)]
    names.sort(key=lambda n: int(n[len(base) + 1:] or 0))
    raw = b"".join(z.read(n) for n in names)
    from weblogic.files import parse_rate
    if unit not in (1, 2, 4, 8):
        full = 4 if unit == 3 else 8
        m = np.zeros((len(raw) // unit, full), np.uint8)
        m[:, :unit] = np.frombuffer(raw, np.uint8).reshape(-1, unit)
        raw, unit = m.tobytes(), full
    return np.frombuffer(raw, {1: "u1", 2: "<u2", 4: "<u4", 8: "<u8"}[unit]), parse_rate(d.get("samplerate", "0")) if "samplerate" in d else None


def parse(path):
    tests = []
    for line in path.read_text().split("\n"):
        f = line.split()
        if not f or f[0].startswith("#"):
            continue
        k = f.pop(0)
        if k == "test":
            tests.append({"name": f[0], "stack": [], "out": []})
        elif k == "protocol-decoder":
            s = {"id": f.pop(0), "channels": {}, "options": {}, "initial": {}}
            for a, b in zip(f[::2], f[1::2]):
                o, v = b.split("=")
                {"channel": lambda: s["channels"].__setitem__(o, int(v)), "option": lambda: s["options"].__setitem__(o, v),
                 "initial_pin": lambda: s["initial"].__setitem__(o, int(v))}[a]()
            tests[-1]["stack"].append(s)
        elif k == "input":
            tests[-1]["input"] = f
        elif k == "output":
            tests[-1]["out"].append({"pd": f[0], "type": f[1], **dict(zip(f[2::2], f[3::2]))})
    return tests


def one(job):
    root, pd, t, block = job
    srd.install(srd.search_paths()[-1:])
    lines, res, err, took, n = {}, [], None, 0.0, 0
    try:
        a, rate = read_sr(root / "sigrok-dumps" / t["input"][0])
        n = len(a)

        def sink(dec, kind, ss, es, data, out):
            dec = type(dec)                                  # flexray uses self.id for something else
            if kind == srd.OUTPUT_ANN:
                name = dec.annotations[data[0]][0]
                x = f"{ss}-{es} {dec.id}: {name}:" + "".join(f' "{s.split(chr(0))[0]}"' for s in data[1]) + "\n"
                for key in ((dec.id, "annotation", None), (dec.id, "annotation", name)):
                    lines.setdefault(key, []).append(x)
            elif kind == srd.OUTPUT_PYTHON:
                lines.setdefault((dec.id, "python", None), []).append(f"{ss}-{es} {dec.id}: {data!r}\n")
            elif kind == srd.OUTPUT_BINARY:
                x = f"{ss}-{es} {dec.id}:" + "".join(f" {b:02x}" for b in data[1]) + "\n"
                for key in ((dec.id, "binary", None), (dec.id, "binary", dec.binary[data[0]][0])):
                    lines.setdefault(key, []).append(x)
        t0 = time.perf_counter()
        srd.run(srd.build(t["stack"], srd.ArraySource(a, block), rate, sink, strict=False))
        took = time.perf_counter() - t0
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
        if not any(o["type"] == "exception" for o in t["out"]):
            import traceback
            err += " | " + traceback.format_exc(limit=-3).replace("\n", " ")
    for o in t["out"]:
        name = f"{pd}/{t['name']}/{o['type']}/{o.get('class', '')}"
        if o["type"] == "exception":
            res.append((name, None if err and err.startswith(o["match"]) else f"expected {o['match']}, got {err}"))
        elif err:
            res.append((name, err))
        else:
            want = io.open(root / "sigrok-test/decoder/test" / o["pd"] / o["match"], newline="").readlines()
            got = lines.get((o["pd"], o["type"], o.get("class")), [])
            # what the reference tool does when it writes: texts end at a NUL, and a text with several lines takes several lines
            got = "".join(got).splitlines(True)
            want = "".join(want).splitlines(True)
            if want == got:
                res.append((name, None))
            else:
                i = next((i for i, (x, y) in enumerate(zip(want, got)) if x != y), min(len(want), len(got)))
                res.append((name, f"line {i + 1} of {len(want)}/{len(got)}: want {want[i:i + 1]} got {got[i:i + 1]}"))
    return res, took, n, f"{pd}/{t['name']}"


def size(root, t):
    p = root / "sigrok-dumps" / t["input"][0]
    return p.stat().st_size if p.exists() else 0


if __name__ == "__main__":
    root, only = Path(sys.argv[1]), sys.argv[2:]
    jobs = [(root, c.parent.name, t, b) for c in sorted((root / "sigrok-test/decoder/test").glob("*/test.conf")) if not only or c.parent.name in only
            for t in parse(c) for b in (srd.BLOCK, 4099)
            if b == srd.BLOCK or size(root, t) < 200_000]       # an odd small block checks the joints between blocks; short captures only
    jobs.sort(key=lambda j: -size(root, j[2]))                   # the long ones first, so that no process is left alone with one at the end
    good = bad = 0
    slow = []
    with mp.get_context("spawn").Pool(maxtasksperchild=20) as pool:
        for res, took, n, name in pool.imap_unordered(one, jobs, 1):
            slow.append((took, n, name))
            for r, why in res:
                good, bad = good + (why is None), bad + (why is not None)
                if why:
                    print("FAIL", r, "·", why[:600])
    print(f"{good} equal, {bad} different, {len({j[1] for j in jobs})} decoders")
    for took, n, name in sorted(slow, reverse=True)[:6]:
        print(f"  {took:.2f} s  {n:>11} samples  {name}")
    sys.exit(bool(bad))
