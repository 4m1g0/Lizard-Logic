"""Decoding in other processes.  Each stack of decoders has its own, so several work at once and none of them slows the screen down; it follows
the capture while it is being made and sends what it finds to the server, which keeps it in compact arrays."""
from __future__ import annotations

import bisect
import multiprocessing as mp
import sys
import threading
import time
from array import array

import numpy as np

from . import srd
from .capture import Reader

_ctx = mp.get_context("spawn")
MAX_WIDTH = 60                          # characters of a text that are worth sending to draw


# ---------------------------------------------------------------- the process
def _worker(folder: str, stack: list[dict], conn) -> None:
    import signal
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    sys.dont_write_bytecode = True
    srd.install(srd.search_paths())
    try:
        reader = Reader(folder)
        while reader.head.state < 2:                               # nothing recorded yet
            time.sleep(0.05)
        out = _Out(conn, stack)
        source = srd.LiveSource(reader, out.tick)
        decs = srd.build(stack, source, reader.head.rate or None, out.put)
        out.decs = {id(d): i for i, d in enumerate(decs)}
        srd.run(decs)
        out.send(reader.head.count)
        conn.send(("done", None))
    except (BrokenPipeError, OSError, KeyboardInterrupt):
        pass
    except Exception as e:
        try:
            if "out" in locals():
                out.send(None)
            conn.send(("error", explain(e)))
        except OSError:
            pass


def explain(e: Exception) -> str:
    n = type(e).__name__
    if n == "SamplerateError":
        return "This decoder needs to know the sample rate."
    if n == "LibraryError":
        return f"This decoder needs a library that is not installed ({e})."
    return str(e) if isinstance(e, ValueError) else f"The decoder failed: {n}: {e}"


class _Out:
    def __init__(self, conn, stack) -> None:
        self.conn, self.decs = conn, {}
        self.rowof = []
        for s in stack:
            d = srd.describe(srd.load(s["id"]))
            self.rowof.append({c: i for i, r in reversed(list(enumerate(d["rows"]))) for c in r["classes"]})
        self.texts: dict = {}
        self.t, self.n = time.monotonic(), 0
        self._new()

    def _new(self) -> None:
        self.rows: dict = {}
        self.fresh: list = []
        self.bins: dict = {}
        self.metas: dict = {}
        self.n = 0

    def put(self, dec, kind, ss, es, data, out) -> None:
        d = self.decs.get(id(dec), 0)
        if kind == srd.OUTPUT_ANN:
            cls = int(data[0])
            key = tuple(data[1])
            i = self.texts.get(key)
            if i is None:
                i = self.texts[key] = len(self.texts)
                self.fresh.append([str(x) for x in key])
            k = (d, self.rowof[d].get(cls, 0))
            r = self.rows.get(k)
            if r is None:
                r = self.rows[k] = (array("q"), array("q"), array("H"), array("L"))
            r[0].append(ss); r[1].append(es); r[2].append(cls); r[3].append(i)
        elif kind == srd.OUTPUT_BINARY:
            self.bins.setdefault((d, int(data[0])), []).append((ss, bytes(data[1])))
        elif kind == srd.OUTPUT_META:
            self.metas[d, out[2][1]] = data
        else:
            return
        self.n += 1
        if self.n >= 4000:
            self.send(ss)

    def tick(self, pos: int) -> None:
        if time.monotonic() - self.t > 0.1:
            self.send(pos)

    def send(self, pos) -> None:
        self.conn.send(("data", {"pos": pos, "texts": self.fresh, "rows": {k: tuple(np.asarray(x) for x in v) for k, v in self.rows.items()},
                                 "bins": self.bins, "metas": self.metas}))
        self._new()
        self.t = time.monotonic()


# ---------------------------------------------------------------- what the server keeps
class Row:
    TYPES = (np.int64, np.int64, np.uint16, np.uint32)

    def __init__(self) -> None:
        self.n = 0
        self.c = [np.empty(256, t) for t in self.TYPES]             # start, end, class, text
        self.far = np.empty(256, np.int64)                          # the furthest end so far: makes the ends searchable
        self.sorted = True

    def add(self, cols) -> None:
        k, n = len(cols[0]), self.n
        if n + k > len(self.far):
            size = max(2 * len(self.far), n + k)
            self.c = [np.concatenate([x[:n], np.empty(size - n, x.dtype)]) for x in self.c]
            self.far = np.concatenate([self.far[:n], np.empty(size - n, np.int64)])
        for x, y in zip(self.c, cols):
            x[n:n + k] = y
        ss = self.c[0][max(0, n - 1):n + k]
        self.n = n + k
        if (np.diff(ss) < 0).any():                                 # some decoders publish out of order: put the affected end in order
            low = int(ss[1:].min() if len(ss) > 1 else ss[0])
            i = int(np.searchsorted(np.maximum.accumulate(self.c[0][:n]), low, "right")) if n else 0
            o = np.argsort(self.c[0][i:self.n], kind="stable") + i
            for x in self.c:
                x[i:self.n] = x[o]
            n = i
        self.far[n:self.n] = np.maximum.accumulate(self.c[1][n:self.n])
        if n:
            np.maximum(self.far[n:self.n], self.far[n - 1], out=self.far[n:self.n])

    def view(self, a: float, b: float, spp: float) -> dict:
        """What there is to draw in [a, b) when a pixel is spp samples: the annotations that can be seen, and blocks where they are too many."""
        ss, es, cls, txt = (x[:self.n] for x in self.c)
        i, j = int(np.searchsorted(self.far[:self.n], a, "left")), int(np.searchsorted(ss, b, "right"))
        if j <= i:
            return {"i": [], "blocks": []}
        s, e = ss[i:j], es[i:j]
        wide = e - s >= 3 * spp
        if j - i <= 300:
            wide[:] = True
        idx = np.flatnonzero(wide) + i
        thin = np.flatnonzero(~wide) + i
        blocks = []
        if len(thin):
            s, e = ss[thin], np.maximum.accumulate(es[thin])
            cut = np.flatnonzero(s[1:] - e[:-1] > 1.5 * spp) + 1
            lo, hi = np.concatenate([[0], cut]), np.concatenate([cut, [len(thin)]]) - 1
            blocks = np.stack([s[lo], e[hi], hi - lo + 1, cls[thin[lo]]], axis=1).tolist()
        return {"i": idx, "blocks": blocks}


class Decode:
    """One stack working on one capture."""

    def __init__(self, folder, stack: list[dict], info: dict) -> None:
        self.stack, self.info = stack, info
        self.rows: dict[tuple[int, int], Row] = {}
        self.texts: list[list[str]] = []
        self.bins: dict[tuple[int, int], tuple[bytearray, array, array]] = {}
        self.metas: dict = {}
        self.pos, self.done, self.error, self.version = 0, False, "", 0
        self.lock = threading.Lock()
        self._sorted: tuple = (None, None)
        self.conn, child = _ctx.Pipe(duplex=False)
        self.proc = _ctx.Process(target=_worker, args=(str(folder), stack, child), daemon=True)
        self.proc.start()
        child.close()
        self.th = threading.Thread(target=self._read, daemon=True)
        self.th.start()

    def _read(self) -> None:
        try:
            while True:
                k, m = self.conn.recv()
                if k == "data":
                    with self.lock:
                        self.texts += m["texts"]
                        for key, cols in m["rows"].items():
                            self.rows.setdefault(key, Row()).add(cols)
                        for key, items in m["bins"].items():
                            data, at, ss = self.bins.setdefault(key, (bytearray(), array("q"), array("q")))
                            for s, b in items:
                                at.append(len(data)); ss.append(s)
                                data += b
                        self.metas.update(m["metas"])
                        self.pos = max(self.pos, m["pos"] or 0)
                        self.version += 1
                elif k == "error":
                    self.error = m
                    break
                else:
                    break
        except (EOFError, OSError):
            if not self.done:
                self.error = "The decoder process ended unexpectedly."
        self.done = True
        self.version += 1

    def stop(self) -> None:
        self.done = True
        if self.proc.is_alive():
            self.proc.terminate()
        self.proc.join(2)
        self.conn.close()

    def status(self) -> dict:
        return {"pos": self.pos, "done": self.done, "error": self.error, "version": self.version, "counts": {f"{d}.{r}": x.n for (d, r), x in self.rows.items()},
                "binary": {f"{d}.{c}": len(x[0]) for (d, c), x in self.bins.items()}, "meta": [[d, k, v] for (d, k), v in self.metas.items()]}

    def view(self, a: float, b: float, spp: float) -> dict:
        out = {}
        with self.lock:
            for (d, r), row in self.rows.items():
                v = row.view(a, b, spp)
                out[f"{d}.{r}"] = {"a": [[int(row.c[0][i]), int(row.c[1][i]), int(row.c[2][i]), short(self.texts[row.c[3][i]])] for i in v["i"]], "b": v["blocks"]}
        return out

    # ---- table
    def table(self, rows: list[tuple[int, int]] | None, text: str = "", offset: int = 0, limit: int = 200, at: float | None = None, span=None, skip: frozenset = frozenset()) -> dict:
        with self.lock:
            keys = [k for k in sorted(self.rows) if rows is None or k in rows]
            tag = (tuple(keys), text, self.version, span, skip)
            if self._sorted[0] != tag:
                parts = [self._pick(k, text, span, skip) for k in keys]
                owner = np.concatenate([np.full(len(p), i, np.int32) for i, p in enumerate(parts)]) if parts else np.empty(0, np.int32)
                idx = np.concatenate(parts) if parts else np.empty(0, np.int64)
                ss = np.concatenate([self.rows[k].c[0][p] for k, p in zip(keys, parts)]) if parts else np.empty(0, np.int64)
                o = np.lexsort((owner, ss))
                self._sorted = (tag, (owner[o], idx[o], ss[o]))
            owner, idx, ss = self._sorted[1]
            if at is not None:
                offset = max(0, int(np.searchsorted(ss, at, "right")) - 1)
                first = offset
                offset = max(0, offset - limit // 2)
            else:
                first = None
            out = []
            for w, i in zip(owner[offset:offset + limit].tolist(), idx[offset:offset + limit].tolist()):
                (d, r), c = keys[w], self.rows[keys[w]].c
                out.append([int(c[0][i]), int(c[1][i]), d, r, int(c[2][i]), self.texts[c[3][i]][0]])
            return {"total": len(idx), "offset": offset, "items": out, "at": first}

    def sequence(self, rows: list[tuple[int, int]] | None, limit: int, skip: frozenset = frozenset()) -> tuple[list[tuple], bool]:
        """What was decoded in those rows, in order of time: [(start, end, row, text)...], and whether there was more."""
        with self.lock:
            keys = [k for k in sorted(self.rows) if rows is None or k in rows]
            if not keys:
                return [], False
            part = [self._pick(k, "", None, skip) for k in keys]
            owner = np.concatenate([np.full(len(p), i, np.int32) for i, p in enumerate(part)])
            ss, es, txt = (np.concatenate([self.rows[k].c[c][p] for k, p in zip(keys, part)]) for c in (0, 1, 3))
            o = np.lexsort((owner, ss))
            more = len(o) > limit
            o = o[:limit]
            return [(a, b, keys[w], self.texts[t][0]) for a, b, w, t in zip(ss[o].tolist(), es[o].tolist(), owner[o].tolist(), txt[o].tolist())], more

    def _pick(self, key, text: str, span, skip=frozenset()) -> np.ndarray:
        """skip: kinds of annotation that are not wanted, as (decoder, class)."""
        row = self.rows[key]
        ok = np.ones(row.n, bool)
        for d, c in skip:
            if d == key[0]:
                ok &= row.c[2][:row.n] != c
        if text:
            t = text.lower()
            hit = np.fromiter((any(t in x.lower() for x in v[:1]) for v in self.texts), bool, len(self.texts))
            ok &= hit[row.c[3][:row.n]]
        if span:
            ok &= (row.c[1][:row.n] >= span[0]) & (row.c[0][:row.n] < span[1])
        return np.flatnonzero(ok)

    def position_of_byte(self, key, offset: int) -> int | None:
        with self.lock:
            b = self.bins.get(key)
            i = bisect.bisect_right(b[1], offset) - 1 if b else -1
            return b[2][i] if i >= 0 else None


def short(texts: list[str]) -> list[str]:
    return texts if all(len(t) <= MAX_WIDTH for t in texts) else [t if len(t) <= MAX_WIDTH else t[:MAX_WIDTH - 1] + "…" for t in texts]
