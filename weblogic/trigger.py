"""Trigger found by software in the stream of samples, with the samples that came before it.  (The FX2 has no trigger of its own.)"""
from __future__ import annotations

import collections
import os
import shutil
from pathlib import Path

import numpy as np

from .capture import DTYPES, WAITING, Header, Writer

KINDS = {"0", "1", "r", "f", "e"}


class Trigger:
    """All the conditions at the same sample: {channel: "0" low, "1" high, "r" rising, "f" falling, "e" any edge}."""

    def __init__(self, conds: dict[int, str]) -> None:
        self.mask = self.val = self.rise = self.fall = self.any = 0
        self.edge_list = []
        for ch, k in conds.items():
            bit = 1 << int(ch)
            if k in "01":
                self.mask |= bit
                self.val |= bit if k == "1" else 0
            else:
                self.edge_list.append((bit, k))
        self.last: int | None = None

    def find(self, a: np.ndarray) -> int | None:
        t = a.dtype.type
        ok = (a & t(self.mask)) == t(self.val)
        if self.edge_list:
            prev = np.empty_like(a)
            prev[1:], prev[0] = a[:-1], a[0] if self.last is None else self.last
            for bit, k in self.edge_list:
                x = a & ~prev if k == "r" else prev & ~a if k == "f" else a ^ prev
                ok &= (x & t(bit)) != 0
        self.last = int(a[-1])
        i = int(ok.argmax())
        return i if ok[i] else None


class Recorder:
    """Where a device leaves its samples."""

    def __init__(self, folder: Path | str, unitsize: int, rate: int, limit: int, trigger=None, pre: float = 0.0) -> None:
        self.folder, self.unit, self.rate = Path(folder), unitsize, rate
        self.head = Header(self.folder / "head.bin")
        room = max(1 << 20, int(shutil.disk_usage(self.folder).free * 0.8)) // unitsize
        self.limit = min(limit or room, room)
        self.cut = bool(limit) and limit > room or not limit
        self.trig = Trigger(trigger) if trigger and isinstance(trigger, dict) else trigger or None        # or one of triggers.py
        self.pre = int(self.limit * min(max(pre, 0), 1)) if limit else int(rate * 0.1)        # without a length: 100 ms before
        self.held: collections.deque = collections.deque()
        self.nheld = self.seen = 0
        self.out: Writer | None = None
        self.head.unitsize, self.head.rate = unitsize, rate
        if self.trig:
            self.head.state = WAITING
        else:
            self.out = Writer(self.folder, unitsize, rate, self.limit)

    @property
    def stopped(self) -> bool:
        return self.head.stop

    def feed(self, data: bytes | np.ndarray) -> bool:
        """False when no more samples are wanted."""
        if self.out:
            return self.out.write(data) and not self.head.stop
        a = np.frombuffer(data, DTYPES[self.unit]) if not isinstance(data, np.ndarray) else data
        if not len(a):
            return not self.head.stop
        i = self.trig.find(a)
        self.seen += len(a)
        self.head.seen = self.seen
        if i is None:
            self.held.append(a)
            self.nheld += len(a)
            while self.held and self.nheld - len(self.held[0]) >= self.pre:
                self.nheld -= len(self.held.popleft())
            return not self.head.stop
        before = np.concatenate([*self.held, a[:i]])[-self.pre:] if self.pre else a[:0]
        self.held.clear()
        self.head.trigger = len(before)
        self.out = Writer(self.folder, self.unit, self.rate, self.limit)
        return self.out.write(before) and self.out.write(a[i:])

    def close(self, error: str = "") -> None:
        if not self.out:                                          # stopped before the trigger: an empty capture
            self.out = Writer(self.folder, self.unit, self.rate, 0)
        if not error and self.cut and self.out.count >= self.limit:
            error = "The disk is nearly full: the capture ended here."
        self.out.close(error)


def simple_name(p: str) -> str:
    return os.path.splitext(os.path.basename(p))[0]
