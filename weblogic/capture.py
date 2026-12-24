"""Samples of one capture.

The samples live in a file that is memory-mapped by everybody: the acquisition process appends, the server reads it to draw and the
decoder processes read it to decode, all at the same time and without copies.  A small header file (also mapped) says how many samples
there are.  To draw any zoom level at once, the server keeps a pyramid with the AND and the OR of every 64, 64² and 64³ samples: a
channel whose AND and OR differ inside a column changed there, so no pulse is ever lost, however narrow.
"""
from __future__ import annotations

import mmap
import os
import shutil
import threading
from pathlib import Path

import numpy as np

STARTING, WAITING, RUNNING, DONE, FAILED = range(5)
STATE_NAMES = ["starting", "waiting", "running", "done", "failed"]
DTYPES = {1: np.uint8, 2: np.uint16, 4: np.uint32}
TILE = 1024                             # columns in a tile
FACTORS = (64, 64 ** 2, 64 ** 3)
_HEAD = 4096
_COUNT, _STATE, _TRIGGER, _STOP, _UNIT, _RATE, _SEEN, _OVER = range(8)


class Header:
    """Counters shared between processes (each one is an aligned 64-bit word, so reads and writes are atomic)."""

    def __init__(self, path: Path, create: bool = False) -> None:
        if create:
            path.write_bytes(bytes(_HEAD))
        self._f = open(path, "r+b")
        self._m = mmap.mmap(self._f.fileno(), _HEAD)
        self.w = np.frombuffer(self._m, dtype=np.int64, count=16)

    count = property(lambda s: int(s.w[_COUNT]), lambda s, v: s.w.__setitem__(_COUNT, v))
    state = property(lambda s: int(s.w[_STATE]), lambda s, v: s.w.__setitem__(_STATE, v))
    stop = property(lambda s: bool(s.w[_STOP]), lambda s, v: s.w.__setitem__(_STOP, int(v)))
    unitsize = property(lambda s: int(s.w[_UNIT]), lambda s, v: s.w.__setitem__(_UNIT, v))
    rate = property(lambda s: int(s.w[_RATE]), lambda s, v: s.w.__setitem__(_RATE, v))
    seen = property(lambda s: int(s.w[_SEEN]), lambda s, v: s.w.__setitem__(_SEEN, v))      # samples examined while waiting for the trigger

    @property
    def trigger(self) -> int | None:
        return int(self.w[_TRIGGER]) - 1 if self.w[_TRIGGER] else None

    @trigger.setter
    def trigger(self, v: int | None) -> None:
        self.w[_TRIGGER] = 0 if v is None else v + 1

    @property
    def over(self) -> bool:
        return self.state >= DONE

    @property
    def message(self) -> str:
        return bytes(self._m[256:2048]).split(b"\0", 1)[0].decode(errors="replace")

    @message.setter
    def message(self, s: str) -> None:
        b = s.encode()[:1700] + b"\0"
        self._m[256:256 + len(b)] = b


class Writer:
    """Used by whoever produces samples: a device process or a file importer."""

    def __init__(self, folder: Path, unitsize: int, rate: int, limit: int) -> None:
        self.head = Header(folder / "head.bin")
        self.head.unitsize, self.head.rate = unitsize, rate
        self.unitsize, self.limit, self.count = unitsize, limit, 0
        self._f = open(folder / "data.bin", "r+b", buffering=0)
        self._f.truncate(max(1, limit) * unitsize)              # sparse: takes no space until written
        self.head.state = RUNNING                               # from now on the file may be mapped

    def write(self, data) -> bool:
        """Append samples; False when the capture is complete."""
        a = np.frombuffer(data, dtype=np.uint8) if not isinstance(data, np.ndarray) else data.view(np.uint8)
        a = a[:(self.limit - self.count) * self.unitsize]
        view = memoryview(a)
        while len(view):
            view = view[self._f.write(view):]
        self.count += len(a) // self.unitsize
        self.head.count = self.count
        return self.count < self.limit

    def close(self, error: str = "") -> None:
        try:
            self._f.truncate(max(1, self.count * self.unitsize))
        except OSError:                                         # Windows does not shrink a mapped file
            pass
        self._f.close()
        if error:
            self.head.message = error
        self.head.state = FAILED if error else DONE


class Reader:
    """Read-only view of the samples, for the server and for the decoder processes."""

    def __init__(self, folder: Path | str) -> None:
        self.folder = Path(folder)
        self.head = Header(self.folder / "head.bin")
        self._map: np.ndarray | None = None

    @property
    def samples(self) -> np.ndarray:
        if self._map is None:
            if self.head.state in (STARTING, WAITING) or not self.head.unitsize:
                return np.zeros(0, np.uint8)
            self._map = np.memmap(self.folder / "data.bin", dtype=DTYPES[self.head.unitsize], mode="r")
        return self._map


class _Grow:
    def __init__(self, dtype) -> None:
        self.a, self.n = np.empty(1024, dtype), 0

    def append(self, v: np.ndarray) -> None:
        if self.n + len(v) > len(self.a):
            b = np.empty(max(len(self.a) * 2, self.n + len(v)), self.a.dtype)
            b[:self.n] = self.a[:self.n]
            self.a = b
        self.a[self.n:self.n + len(v)] = v
        self.n += len(v)


def _reduce64(a: np.ndarray, op) -> np.ndarray:
    """op over every 64 samples; len(a) is a multiple of 64.  Works on 64-bit words, several samples at a time."""
    bits, out = a.dtype.itemsize * 8, a.dtype
    v = np.ascontiguousarray(a).view(np.uint64)
    n = len(a) // 64
    while len(v) > n:
        v = op(v[0::2], v[1::2])
    w = 64
    while w > bits:
        w //= 2
        v = op(v, v >> np.uint64(w))
    return v.astype(out)                                        # keeps the low bits


class Capture:
    """A capture as the server sees it."""

    def __init__(self, folder: Path | str) -> None:
        self.folder = Path(folder)
        self.reader = Reader(self.folder)
        self.head = self.reader.head
        self.lock = threading.Lock()
        self._lv: list[tuple[_Grow, _Grow]] = []

    @classmethod
    def create(cls, folder: Path) -> "Capture":
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "data.bin").write_bytes(b"")
        Header(folder / "head.bin", create=True)
        return cls(folder)

    count = property(lambda s: s.head.count)
    rate = property(lambda s: s.head.rate)
    unitsize = property(lambda s: s.head.unitsize or 1)
    state = property(lambda s: STATE_NAMES[s.head.state])

    def delete(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)

    # ------------------------------------------------------------ pyramid
    def update(self) -> int:
        """Extend the pyramid with what has arrived; returns the samples it covers."""
        with self.lock:
            n, s = self.head.count, self.reader.samples
            if not len(s):
                return 0
            if not self._lv:
                self._lv = [(_Grow(s.dtype), _Grow(s.dtype)) for _ in FACTORS]
            a, o = self._lv[0]
            while a.n * 64 + 64 <= n:
                i = a.n * 64
                part = s[i:min(i + (1 << 24), n // 64 * 64)]
                x, y = _reduce64(part, np.bitwise_and), _reduce64(part, np.bitwise_or)
                o.append(y)
                a.append(x)
            for (pa, po), (a, o) in zip(self._lv, self._lv[1:]):
                i, e = a.n * 64, pa.n // 64 * 64
                if e > i:
                    o.append(_reduce64(po.a[i:e], np.bitwise_or))
                    a.append(_reduce64(pa.a[i:e], np.bitwise_and))
            return n

    def columns(self, k: int, first: int, ncols: int) -> tuple[np.ndarray, np.ndarray]:
        """AND and OR of columns of 2**k samples, starting at column `first`; the last one may be incomplete."""
        n, s, step = self.head.count, self.reader.samples, 1 << k
        a0, a1 = first * step, min((first + ncols) * step, n)
        if a1 <= a0:
            return np.zeros(0, s.dtype), np.zeros(0, s.dtype)
        with self.lock:
            f, src = 1, None
            for fac, lv in zip(FACTORS, self._lv):
                if fac <= step and lv[0].n:
                    f, src = fac, lv
            m = step // f
            full = min(a1, src[0].n * f if src else a1) // step
            c = max(0, full - first)
            xs = (src[0].a, src[1].a) if src else (s, s)
            lo = a0 // f
            out = []
            for x, op in zip(xs, (np.bitwise_and, np.bitwise_or)):
                v = np.asarray(x[lo:lo + c * m])
                if m > 1:
                    v = op.reduce(v.reshape(c, m), axis=1) if m < 16 or c == 0 else op.reduceat(v, np.arange(0, c * m, m))
                out.append(v)
            tail = []
            for col in range(first + c, -(-a1 // step)):          # columns at the end that the pyramid does not cover yet
                tail.append(self._range(col * step, min((col + 1) * step, a1)))
        if tail:
            out = [np.concatenate([o, np.array(t, dtype=o.dtype)]) for o, t in zip(out, zip(*tail))]
        return out[0], out[1]

    def _range(self, a: int, b: int) -> tuple[int, int]:
        """AND and OR of [a, b), using the pyramid where it can."""
        s, x, y = self.reader.samples, [], []
        while a < b:
            for f, (la, lo) in zip(reversed(FACTORS), reversed(self._lv)):
                e = min(b // f, la.n)
                if a % f == 0 and e > a // f:
                    x.append(np.bitwise_and.reduce(la.a[a // f:e])); y.append(np.bitwise_or.reduce(lo.a[a // f:e]))
                    a = e * f
                    break
            else:
                e = min(b, (a // 64 + 1) * 64) if self._lv and a // 64 < self._lv[0][0].n else b
                x.append(np.bitwise_and.reduce(s[a:e])); y.append(np.bitwise_or.reduce(s[a:e]))
                a = e
        return int(np.bitwise_and.reduce(np.array(x))), int(np.bitwise_or.reduce(np.array(y)))

    # ------------------------------------------------------------ edges
    def level(self, ch: int, i: int) -> int:
        return int(self.reader.samples[i]) >> ch & 1

    def _find(self, ch: int, v: int, a: int, b: int, back: bool) -> int | None:
        """First (or last, if back) sample of [a, b) where the channel is v."""
        s = self.reader.samples
        bit = s.dtype.type(1 << ch)

        def hit(arr) -> int | None:
            m = (arr & bit != 0) == bool(v)
            i = int(m[::-1].argmax() if back else m.argmax()) if len(m) else 0
            if not len(m) or not m[len(m) - 1 - i if back else i]:
                return None
            return len(m) - 1 - i if back else i

        def scan(level: int, lo: int, hi: int) -> int | None:       # [lo, hi) in elements of that level
            f = FACTORS[level - 1] if level else 1
            arr = s if level == 0 else self._lv[level - 1][1 if v else 0].a
            step = 1 << 16
            while lo < hi:
                x = max(lo, hi - step) if back else lo
                y = hi if back else min(hi, lo + step)
                i = hit(arr[x:y])
                if i is not None:
                    i += x
                    if level == 0:
                        return i
                    g = 64 if level > 1 else f
                    return scan(level - 1, i * g, (i + 1) * g)
                lo, hi = (lo, x) if back else (y, hi)
            return None

        def climb(level: int, lo: int, hi: int) -> int | None:
            """Look near the start at this level, and in the middle at a coarser one."""
            top = level >= len(self._lv) or hi - lo < 4096
            if not top:
                l, h = -(-lo // 64), min(hi // 64, self._lv[level][0].n)
                top = h <= l
            if top:
                return scan(level, lo, hi)
            parts = [(level, lo, l * 64), None, (level, h * 64, hi)]
            for p in reversed(parts) if back else parts:
                r = climb(level + 1, l, h) if p is None else scan(*p)
                if r is not None:
                    return r
            return None

        return climb(0, a, b)

    def next_edge(self, ch: int, i: int) -> int | None:
        """First sample after i whose level differs from the one before it."""
        n = self.head.count
        if not 0 <= i < n:
            return None
        with self.lock:
            return self._find(ch, 1 - self.level(ch, i), i + 1, n, False)

    def prev_edge(self, ch: int, i: int) -> int | None:
        """Sample where the level that i has began (None: it already had it at the start)."""
        if not 0 <= i < self.head.count:
            return None
        with self.lock:
            j = self._find(ch, 1 - self.level(ch, i), 0, i, True)
        return None if j is None else j + 1

    def stats(self, a: int, b: int, nch: int) -> list[dict]:
        """Edges, frequency and duty cycle of each channel in [a, b)."""
        a, b = max(0, a), min(b, self.head.count)
        s = self.reader.samples
        rise, fall, high = [0] * nch, [0] * nch, [0] * nch
        first, last = [None] * nch, [None] * nch
        for i in range(a, b, 1 << 22):
            x = np.asarray(s[i:min(i + (1 << 22), b)])
            p = np.asarray(s[max(i - 1, a):min(i + (1 << 22), b) - 1])
            q = x[1:] if i == a else x
            r, f = q & ~p, p & ~q
            for c in range(nch):
                bit = x.dtype.type(1 << c)
                high[c] += int(np.count_nonzero(x & bit))
                e = np.flatnonzero(r & bit)
                if len(e):
                    base = i + (1 if i == a else 0)
                    first[c] = first[c] if first[c] is not None else base + int(e[0])
                    last[c] = base + int(e[-1])
                rise[c] += len(e)
                fall[c] += int(np.count_nonzero(f & bit))
        out = []
        for c in range(nch):
            f = (rise[c] - 1) * self.rate / (last[c] - first[c]) if rise[c] > 1 and self.rate else None
            out.append({"rising": rise[c], "falling": fall[c], "freq": f, "duty": high[c] / (b - a) if b > a else None})
        return out
