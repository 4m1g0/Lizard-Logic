"""Runs the protocol decoders of libsigrokdecode without libsigrokdecode.

The decoders (weblogic/decoders, unmodified) are Python classes that call `self.wait(conditions)` to move to the next sample that meets
some conditions and `self.put(...)` to publish results.  The C library looks at the samples one by one; here numpy reduces each block of
samples to the points where something changes, and wait() jumps between them.  The observable behaviour is meant to be identical and is
checked against the expected results of the sigrok-test project (tests/conformance.py).
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import time
import types
from bisect import bisect_left, bisect_right
from pathlib import Path

import numpy as np

OUTPUT_ANN, OUTPUT_PYTHON, OUTPUT_BINARY, OUTPUT_LOGIC, OUTPUT_META = range(5)
SRD_CONF_SAMPLERATE = 10000
BLOCK = 1 << 20
BUNDLED = Path(__file__).parent / "decoders"


class Decoder:
    """Base class of the decoders (`sigrokdecode.Decoder`)."""
    _chmap: list = []
    _outputs: list
    _above: tuple = ()
    _sink = None
    _eng = None
    samplenum = 0
    matched = None

    def register(self, output_type, proto_id=None, meta=None):
        key = (output_type, proto_id or self.id, meta)
        outs = self.__dict__.setdefault("_outputs", [])
        if key not in outs:
            outs.append(key)
        return outs.index(key)

    def put(self, ss, es, out, data):
        kind = self._outputs[out][0]
        if kind == OUTPUT_PYTHON:
            for d in self._above:
                d.decode(ss, es, data)
        if self._sink is not None:
            self._sink(self, kind, int(ss), int(es), data, self._outputs[out])

    def has_channel(self, i):
        if not 0 <= i < len(self._chmap):
            raise IndexError("invalid channel index")
        return self._chmap[i] is not None

    def wait(self, conds=None):
        return self._eng.wait(conds)


def install(paths) -> None:
    """Make `import sigrokdecode` and the decoder packages importable.  Only for the decoder processes."""
    m = types.ModuleType("sigrokdecode")
    m.Decoder, m.SRD_CONF_SAMPLERATE = Decoder, SRD_CONF_SAMPLERATE
    m.OUTPUT_ANN, m.OUTPUT_PYTHON, m.OUTPUT_BINARY, m.OUTPUT_LOGIC, m.OUTPUT_META = range(5)
    sys.modules["sigrokdecode"] = m
    for p in reversed([str(p) for p in paths]):
        if p not in sys.path:
            sys.path.insert(0, p)


def search_paths() -> list[Path]:
    """The bundled decoders, after the user's own ones (same places as sigrok)."""
    own = [Path(p) for p in os.environ.get("SIGROKDECODE_DIR", "").split(os.pathsep) if p]
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return [p for p in [*own, data / "libsigrokdecode/decoders"] if p.is_dir()] + [BUNDLED]


def load(name: str) -> type:
    return importlib.import_module(name).Decoder


# ---------------------------------------------------------------- the engine
class _Cond:
    """The terms of one condition that do not depend on the position."""
    __slots__ = ("edges", "mask", "val", "never", "pos", "block", "level")

    def __init__(self, terms, nch: int, used: list) -> None:
        self.edges, self.mask, self.val, self.never, self.block, self.pos = [], 0, 0, False, None, ()
        for ch, t in terms:
            t = t[0] if t else "?"
            if not 0 <= ch < nch or t not in "hlrfen":
                self.never = True
            elif used[ch] is None:                              # an unconnected channel reads as a constant 0
                self.never |= t in "hrfe"
            elif t in "hl":
                bit = 1 << used[ch]
                if self.mask & bit and bool(self.val & bit) != (t == "h"):
                    self.never = True
                self.mask |= bit
                self.val |= bit if t == "h" else 0
            else:
                self.edges.append((1 << used[ch], t))
        self.level = all(t == "n" for _, t in self.edges)       # can be true at the sample where the decoder already is


class Engine:
    def __init__(self, dec: Decoder, source, chmap: list, initial: dict | None = None) -> None:
        """source.block(i) -> array of samples starting at i (waits for them), or None at the end.  chmap: bit of each channel or None."""
        self.dec, self.source, self.chmap = dec, source, chmap
        self.used = chmap
        self.mask = 0
        for b in chmap:
            if b is not None:
                self.mask |= 1 << b
        self.initial = initial or {}
        self.cur, self.started = 0, False
        self.b0 = self.b1 = 0
        self.conds: dict = {}
        self.pins: dict = {}
        self.prev = None
        self.eof = False
        self.serial = 0

    # ---- blocks
    def _load(self) -> bool:
        a = self.source.block(self.b1)
        if a is None:
            return False
        first = self.b1 == 0
        self.b0, self.b1 = self.b1, self.b1 + len(a)
        if a.dtype != np.uint8 or self.mask != 0xff:
            a = a & a.dtype.type(self.mask)
        if first:
            p = int(a[0])
            for ch, v in self.initial.items():
                if v in (0, 1) and self.chmap[ch] is not None:
                    bit = 1 << self.chmap[ch]
                    p = p | bit if v else p & ~bit
            self.prev = p
        self.codes = a.tobytes() if a.dtype == np.uint8 else a.tolist()
        ch = np.flatnonzero(a[1:] != a[:-1])
        ch += 1
        self.p = np.concatenate([[0], ch]) + self.b0                  # where each run of equal samples starts
        self.v = a[self.p - self.b0]
        self.pv = np.empty_like(self.v)                               # the value before each run
        self.pv[0], self.pv[1:] = self.prev, self.v[:-1]
        self.prev = int(a[-1])
        self.serial += 1
        return True

    def _positions(self, c: _Cond) -> list:
        """Samples of this block where the condition begins to be true."""
        v, pv, t = self.v, self.pv, self.v.dtype.type
        ok = (v & t(c.mask)) == t(c.val)
        plain = True
        still = None
        for bit, kind in c.edges:
            b = t(bit)
            if kind == "r":
                ok &= (v & ~pv & b) != 0
            elif kind == "f":
                ok &= (~v & pv & b) != 0
            elif kind == "e":
                ok &= ((v ^ pv) & b) != 0
            else:                                                     # no edge: true from the second sample of a run at the latest
                still = ok.copy() if still is None else still
                ok &= ((v ^ pv) & b) == 0
                continue
            plain = False
        if plain and still is None:
            ok &= (pv & t(c.mask)) != t(c.val)
        out = self.p[ok]
        if still is not None and plain:
            nxt = np.append(self.p[1:], self.b1)
            late = still & ~ok & (nxt - self.p > 1)
            out = np.sort(np.concatenate([out, self.p[late] + 1]))
        return out.tolist()

    # ---- the call that every decoder makes
    def wait(self, conds):
        if self.cur >= self.b1 and not self._more():
            self._end()
        cur = self.cur
        dec = self.dec
        if not conds:
            n = 1 if self.started else 0
            lst, one = ({"skip": n},), True
        else:
            lst = (conds,) if type(conds) is dict else conds
        fresh, self.started = not self.started, True                 # sample 0 has not been looked at: edges from the initial pins count
        # compile: (condition, absolute position from which it may match or None)
        todo = []
        now = False
        for c in lst:
            skip, terms = None, []
            for k, t in c.items():
                if k.__class__ is str:
                    skip = t
                else:
                    terms.append((k, t))
            if skip is not None and not terms:
                q = cur + skip if skip >= 0 else None
                todo.append((None, q))
                now |= q == cur
                continue
            key = tuple(terms)
            o = self.conds.get(key)
            if o is None:
                o = self.conds[key] = _Cond(terms, len(self.chmap), self.used)
            q = cur if skip is None else cur + skip if skip >= 0 else None
            todo.append((o, None if o.never else q))
            # at the current sample there are no edges any more: only levels can match
            if q == cur and not o.never and (self._true_at(o, cur) if fresh else o.level and (self.codes[cur - self.b0] & o.mask) == o.val):
                now = True
        if now:
            code = self.codes[cur - self.b0]
            dec.matched = tuple([q == cur and (o is None or (self._true_at(o, cur) if fresh else o.level and (code & o.mask) == o.val)) for o, q in todo])
            dec.samplenum = cur
            return self._pins(code)
        lo = cur + 1
        while True:
            b1 = self.b1
            best = b1
            hits = []
            for o, q in todo:
                h = None
                if q is None:
                    pass
                elif o is None:
                    h = q
                else:
                    if o.block != self.serial:
                        o.pos, o.block = self._positions(o), self.serial
                    x = q if q > lo else lo
                    if x < b1:
                        if x == q and q > cur and self._true_at(o, q):
                            h = q
                        else:
                            i = bisect_left(o.pos, x)
                            if i < len(o.pos):
                                h = o.pos[i]
                hits.append(h)
                if h is not None and h < best:
                    best = h
            if best < b1:
                self.cur = best
                dec.samplenum = best
                dec.matched = tuple([h == best for h in hits])
                return self._pins(self.codes[best - self.b0])
            self.cur = b1
            if not self._more():
                self._end()
            lo = self.b0

    def _true_at(self, o: _Cond, q: int) -> bool:
        i = q - self.b0
        v = self.codes[i]
        if (v & o.mask) != o.val:
            return False
        if not o.edges:
            return True
        p = self.codes[i - 1] if i else int(self.pv[0])
        return all((v & ~p if k == "r" else p & ~v if k == "f" else v ^ p) & b != 0 if k != "n" else not (v ^ p) & b for b, k in o.edges)

    def _pins(self, code: int) -> tuple:
        t = self.pins.get(code)
        if t is None:
            t = self.pins[code] = tuple([0xff if b is None else code >> b & 1 for b in self.chmap])
        return t

    def _more(self) -> bool:
        if not self.eof:
            flush(self.source)
            self.eof = not self._load()
        return not self.eof

    def _end(self):
        self.dec.samplenum = self.b1
        raise EOFError("samples exhausted")


def flush(source) -> None:
    """Some decoders publish what they were holding; the C library ignores their errors (some fail before the first transfer)."""
    for d in source.flush:
        try:
            d.flush()
        except Exception:
            pass


class ArraySource:
    """All the samples are already there."""
    flush: list = []

    def __init__(self, a: np.ndarray, block: int = BLOCK) -> None:
        self.a, self.n = a, block

    def block(self, i: int):
        a = self.a[i:i + self.n]
        return np.asarray(a) if len(a) else None


class LiveSource:
    """Follows a capture that may still be growing."""

    def __init__(self, reader, idle=None, start: int = 0, end: int | None = None) -> None:
        self.r, self.idle, self.end, self.flush = reader, idle or (lambda i: None), end, []

    def block(self, i: int):
        while True:
            over = self.r.head.over                                   # before the count: afterwards it cannot grow
            n = self.r.head.count
            if n > i:
                self.idle(i)
                return np.asarray(self.r.samples[i:min(n, i + BLOCK)])
            if over:
                return None
            self.idle(i)
            time.sleep(0.03)


# ---------------------------------------------------------------- stacks
def _option(spec: dict, v):
    """Give a value that comes from JSON or a command line the type of the option."""
    d = spec["default"]
    if isinstance(d, bool) or isinstance(d, str):
        return str(v) if isinstance(d, str) else bool(v)
    if isinstance(d, int):
        return int(v)
    return float(v) if isinstance(d, float) else v


def channels_of(cls) -> list[dict]:
    return [*getattr(cls, "channels", ()), *getattr(cls, "optional_channels", ())]


def build(stack: list[dict], source, rate: int | None, sink, strict: bool = True) -> list[Decoder]:
    """stack: [{"id", "options", "channels": {id: bit}, "initial": {id: 0|1}}], the first one reads the samples."""
    decs: list[Decoder] = []
    for spec in stack:
        cls = load(spec["id"])
        d = cls()
        given = spec.get("options") or {}
        d.options = {o["id"]: _option(o, given[o["id"]]) if o["id"] in given else o["default"] for o in getattr(cls, "options", ())}
        chans = channels_of(cls)
        m = spec.get("channels") or {}
        d._chmap = [m.get(c["id"]) for c in chans]
        d._sink = sink
        if not decs:
            missing = [c["name"] for c in getattr(cls, "channels", ()) if m.get(c["id"]) is None]
            if missing and strict:
                raise ValueError(f"channel not assigned: {', '.join(missing)}")
            ini = spec.get("initial") or {}
            d._eng = Engine(d, source, d._chmap, {i: ini[c["id"]] for i, c in enumerate(chans) if c["id"] in ini})
        decs.append(d)
    for a, b in zip(decs, decs[1:]):
        a._above = (b,)
    for d in decs:
        if hasattr(d, "metadata"):
            d.metadata(SRD_CONF_SAMPLERATE, rate or 0)
    for d in decs:
        d.start()
        d.samplenum, d.matched = 0, None
    source.flush = [d for d in decs if hasattr(d, "flush")]
    return decs


def run(decs: list[Decoder]) -> None:
    try:
        decs[0].decode()
    except EOFError:
        pass
    flush(decs[0]._eng.source)


# ---------------------------------------------------------------- list of decoders
def describe(cls) -> dict:
    def pairs(x):
        return [{"id": a[0], "name": a[1]} for a in x]
    anns = pairs(getattr(cls, "annotations", ()))
    rows = [{"id": r[0], "name": r[1], "classes": list(r[2])} for r in getattr(cls, "annotation_rows", ())]
    if not rows and anns:
        rows = [{"id": "all", "name": cls.name, "classes": list(range(len(anns)))}]
    loose = [i for i in range(len(anns)) if not any(i in r["classes"] for r in rows)]
    if loose:
        rows.append({"id": "other", "name": "Other", "classes": loose})
    return {"id": cls.id, "name": cls.name, "longname": cls.longname, "desc": cls.desc, "tags": list(getattr(cls, "tags", ())),
            "inputs": list(cls.inputs), "outputs": list(cls.outputs),
            "channels": [{**{k: c[k] for k in ("id", "name", "desc")}, "required": True} for c in getattr(cls, "channels", ())]
            + [{**{k: c[k] for k in ("id", "name", "desc")}, "required": False} for c in getattr(cls, "optional_channels", ())],
            "options": [{"id": o["id"], "desc": o["desc"], "default": o["default"], "values": list(o.get("values", ()))} for o in getattr(cls, "options", ())],
            "annotations": anns, "rows": rows, "binary": pairs(getattr(cls, "binary", ()))}


def catalogue() -> tuple[list[dict], dict]:
    """Every decoder that loads, and why the others do not."""
    out, bad = {}, {}
    for base in search_paths():
        for p in sorted(base.iterdir()):
            if p.name in out or p.name == "common" or not (p / "__init__.py").exists():
                continue
            try:
                out[p.name] = describe(load(p.name))
                bad.pop(p.name, None)
            except Exception as e:                                    # a broken decoder must not hide the rest
                bad[p.name] = f"{type(e).__name__}: {e}"
    return sorted(out.values(), key=lambda d: d["name"].lower()), bad


if __name__ == "__main__":                                            # python -m weblogic.srd: prints the list as JSON
    sys.dont_write_bytecode = True
    install(search_paths())
    json.dump(catalogue(), sys.stdout)
