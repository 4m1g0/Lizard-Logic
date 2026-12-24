"""Triggers that understand what the lines say: the width of a pulse, or something in a UART, I²C or SPI transfer.

They work like ``trigger.Trigger``: ``find(block)`` receives the samples one block after another and returns where in this block the condition
is met, or None.  The moment is always the one when it is known: the end of the pulse, the middle of the stop bit, the last clock of the byte."""
from __future__ import annotations

import re
from bisect import bisect_left

import numpy as np

HEX = re.compile(r"[0-9a-fA-F]{2}|\?\?|[xX]{2}")
ESC = {"r": 13, "n": 10, "t": 9, "0": 0, "\\": 92, '"': 34}


def parse_pattern(text: str) -> list[int | None]:
    """``9F ?? 20`` (hexadecimal, ?? is any byte) or ``"OK\\r\\n"`` (text between quotes) → values, None where any byte is good."""
    t = str(text).strip()
    if t[:1] in "\"'" and t:
        if len(t) < 3 or t[-1] != t[0]:
            raise ValueError('Close the quotes: "text".')
        out, i, t = [], 0, t[1:-1]
        while i < len(t):
            if t[i] == "\\" and i + 1 < len(t):
                if t[i + 1] == "x" and re.fullmatch(r"[0-9a-fA-F]{2}", t[i + 2:i + 4]):
                    out.append(int(t[i + 2:i + 4], 16))
                    i += 4
                    continue
                if t[i + 1] in ESC:
                    out.append(ESC[t[i + 1]])
                    i += 2
                    continue
            out += t[i].encode()
            i += 1
    else:
        t = re.sub(r"0[xX](?=[0-9a-fA-F]{2})|[\s,:]", "", t)
        out = [None if x[0] in "?xX" else int(x, 16) for x in HEX.findall(t)]
        if 2 * len(out) != len(t) or not out:
            raise ValueError('Write the bytes in hexadecimal (9F ?? 20, where ?? is any byte) or a text between quotes ("OK").')
    if len(out) > 64:
        raise ValueError("The pattern can have 64 bytes at most.")
    return out


def _regex(pat: list[int | None]) -> re.Pattern:
    return re.compile(b"".join(b"." if v is None else re.escape(bytes([v])) for v in pat), re.S)


class _Lines:
    """What all of them need: the samples before each block."""

    def __init__(self) -> None:
        self.last: int | None = None
        self.n = 0                                                  # samples in the blocks before this one

    def find(self, a: np.ndarray) -> int | None:
        if not len(a):
            return None
        prev = np.empty_like(a)
        prev[1:], prev[0] = a[:-1], a[0] if self.last is None else self.last
        r = self.look(a, prev)
        self.last = int(a[-1])
        self.n += len(a)
        return r


class Pulse(_Lines):
    def __init__(self, s: dict, rate: int) -> None:
        super().__init__()
        self.bit, self.level = 1 << s["ch"], s["level"]
        self.lo = s["min"] * rate if s["op"] in ("longer", "between", "outside") else None
        self.hi = s["max"] * rate if s["op"] in ("shorter", "between", "outside") else None
        self.op = s["op"]
        if self.op == "outside":                                    # shorter than min or longer than max
            self.lo, self.hi = self.hi, self.lo
        self.start, self.whole = 0, False                           # where the present level began, and whether that was seen

    def look(self, a, prev):
        t = a.dtype.type(self.bit)
        e = np.flatnonzero((a ^ prev) & t)
        ends = e + self.n
        starts = np.concatenate([[self.start], ends])
        first = bool((self.last if self.last is not None else int(a[0])) & self.bit)
        level = (np.arange(len(starts)) & 1).astype(bool) ^ first
        mine = np.ones(len(starts), bool) if self.level == "e" else level == (self.level == "1")
        ends = np.append(ends, self.n + len(a))                     # the last one has not ended yet
        width, hits = ends - starts, []
        closed = mine.copy()
        closed[-1] = False
        if not self.whole:
            closed[0] = False
        if self.op in ("shorter", "outside"):
            hits += [ends[closed & (width < self.hi)]]
        if self.op == "between":
            hits += [ends[closed & (width >= self.lo - 1e-6) & (width <= self.hi + 1e-6)]]
        if self.op in ("longer", "outside"):                        # no need to wait for the end, which perhaps never comes
            at = starts + int(np.floor(self.lo + 1e-6))
            hits += [at[mine & (at < ends) & (at >= self.n)]]
        if len(e):
            self.start, self.whole = int(starts[-1]), True
        h = min((int(x[0]) for x in hits if len(x)), default=None)
        return None if h is None else h - self.n


class Uart(_Lines):
    def __init__(self, s: dict, rate: int) -> None:
        super().__init__()
        self.ch, self.inv, self.match = s["ch"], s["invert"], s["match"]
        self.bits, self.parity = s["bits"], s["parity"]
        w = rate / s["baud"]
        n = 1 + self.bits + (self.parity != "none") + 1
        self.off = np.round((np.arange(n) + 0.5) * w - 0.5).astype(np.int64)
        self.pat = parse_pattern(s["data"]) if self.match == "data" else []
        self.re = _regex(self.pat) if self.pat else None
        self.tail = np.ones(1, np.uint8)                            # the level before the first sample is not known: no start bit there
        self.idle = False
        self.vals = b""

    def look(self, a, prev):
        b = (a >> a.dtype.type(self.ch) & a.dtype.type(1)).astype(np.uint8)
        if self.inv:
            b ^= 1
        if self.last is None:
            self.tail = b[:1]
        x = np.concatenate([self.tail, b])
        off, last = self.off, int(self.off[-1])
        falls = (np.flatnonzero((x[1:] == 0) & (x[:-1] == 1)) + 1).tolist()
        starts, i, t, keep = [], 0, 0, len(x) - 1
        half, quick = int(off[0]), x.tobytes()
        while i < len(falls):
            f = falls[i]
            if f + last >= len(x):
                keep = f - 1                                        # it goes on in the next block
                break
            if quick[f + half]:                                     # a glitch
                i += 1
                continue
            starts.append(f)
            i = bisect_left(falls, f + last + 1, i + 1)
            keep = max(f + last, 0)
        else:
            keep = len(x) - 1
        shift = len(self.tail)
        self.tail = x[keep:]
        if not starts:
            return None
        st = np.array(starts)
        m = x[st[:, None] + off[None, :]]
        val = (m[:, 1:1 + self.bits] << np.arange(self.bits)).sum(axis=1).astype(np.uint8)
        end = st + last - shift
        bad = m[:, -1] == 0
        if self.parity != "none":
            bad |= (m[:, 1:2 + self.bits].sum(axis=1) & 1) != (self.parity == "odd")
        if self.match == "any":
            return int(end[0])
        if self.match == "error":
            i = np.flatnonzero(bad)
            return int(end[i[0]]) if len(i) else None
        s = self.vals + val.tobytes()
        h = self.re.search(s)
        k = len(self.pat) - 1
        r = int(end[h.end() - 1 - len(self.vals)]) if h else None
        self.vals = s[-k:] if k else b""
        return r


class I2c(_Lines):
    def __init__(self, s: dict, rate: int) -> None:
        super().__init__()
        self.scl, self.sda, self.match = 1 << s["scl"], 1 << s["sda"], s["match"]
        self.addr, self.rw, self.anywhere = s["addr"], s["rw"], s["where"] == "any"
        self.pat = parse_pattern(s["data"]) if self.match == "data" else []
        self.re = _regex(self.pat) if self.pat else None
        self.on = False
        self.nbit = self.val = 0
        self.head: int | None = None                                # address byte of this transfer
        self.data = bytearray()

    def look(self, a, prev):
        c, d = a.dtype.type(self.scl), a.dtype.type(self.sda)
        i = np.flatnonzero((a ^ prev) & (c | d))
        x, p = a[i], prev[i]
        high, was = (x & c) != 0, (p & c) != 0
        up = (x & d) != 0
        kind = np.where(high & was, np.where(up, 3, 2), np.where(high & ~was, np.where(up, 1, 0), 4))       # 0 and 1: a bit; 2 start; 3 stop
        k = kind < 4
        for at, e in zip(i[k].tolist(), kind[k].tolist()):
            if self._event(e):
                return at
        return None

    def _event(self, e: int) -> bool:
        if e == 2:
            self.on, self.nbit, self.val, self.head = True, 0, 0, None
            self.data.clear()
            return self.match == "start"
        if e == 3:
            was, self.on = self.on, False
            return was and self.match == "stop"
        if not self.on:
            return False
        self.nbit += 1
        if self.nbit <= 8:
            self.val = self.val << 1 | e
            return False
        v, first = self.val, self.head is None
        self.nbit = self.val = 0
        if first:
            self.head = v
        else:
            self.data.append(v)
        if self.addr is not None and self.head >> 1 != self.addr or self.rw != "any" and (self.head & 1) != (self.rw == "r"):
            return False
        if self.match == "address":
            return first
        if self.match == "nack":                                    # the last byte of a read always ends in NACK: it is not a failure
            return bool(e) and (first or not self.head & 1)
        if self.match != "data" or first or len(self.data) < len(self.pat):
            return False
        if self.anywhere:
            return bool(self.re.fullmatch(bytes(self.data[-len(self.pat):])))
        return len(self.data) == len(self.pat) and bool(self.re.fullmatch(bytes(self.data)))


class Spi(_Lines):
    """With chip select, the bytes are counted from its beginning.  Without it nobody says where they begin: the pattern is good at any bit."""

    def __init__(self, s: dict, rate: int) -> None:
        super().__init__()
        self.clk, self.ch, self.cs = 1 << s["clk"], s["data_ch"], None if s["cs"] is None else 1 << s["cs"]
        self.active = 1 if s["cs_high"] else 0
        self.rising = s["mode"] in (0, 3)
        pat = parse_pattern(s["data"])
        if s["lsb"]:
            pat = [None if v is None else int(f"{v:08b}"[::-1], 2) for v in pat]
        self.len, self.re, self.anywhere = 8 * len(pat), _regex(pat), s["where"] == "any" or self.cs is None
        self.bits = np.empty(0, np.uint8)                           # of this transfer; only the last ones when it can be anywhere
        self.on = self.cs is None
        self.over = False

    def look(self, a, prev):
        k = a.dtype.type(self.clk)
        e = (a & ~prev if self.rising else prev & ~a) & k
        p = np.flatnonzero(e)
        if self.cs is None:
            return self._more(p, a)
        s = a.dtype.type(self.cs)
        cuts = np.flatnonzero((a ^ prev) & s)
        i = 0
        for c in cuts.tolist():
            j = int(np.searchsorted(p, c))
            if self.on and (r := self._more(p[i:j], a)) is not None:
                return r
            self.on = bool(int(a[c]) & self.cs) == bool(self.active)
            self.bits, self.over, i = self.bits[:0], False, j
        return self._more(p[i:], a) if self.on else None

    def _more(self, p, a):
        if self.over or not len(p):
            return None
        new = (a[p if self.anywhere else p[:self.len]] >> a.dtype.type(self.ch) & a.dtype.type(1)).astype(np.uint8)
        old = len(self.bits)
        b = np.concatenate([self.bits, new])
        if not self.anywhere:
            self.bits = b
            if len(b) < self.len:
                return None
            self.over = True
            return int(p[self.len - 1 - old]) if self.re.fullmatch(np.packbits(b[:self.len]).tobytes()) else None
        best = None
        for o in range(8 if self.cs is None else 1):
            n = (len(b) - o) // 8 * 8
            at = 0
            y = np.packbits(b[o:o + n]).tobytes() if n > 0 else b""
            while h := self.re.search(y, at):
                end = o + 8 * h.end() - 1
                if end >= old:                                      # the others were seen before
                    best = end if best is None else min(best, end)
                    break
                at = h.start() + 1
        keep = self.len + 7
        drop = max(0, len(b) - keep)
        if self.cs is not None:
            drop = drop // 8 * 8
        self.bits = b[drop:]
        return None if best is None else int(p[best - old])


KINDS = {"pulse": Pulse, "uart": Uart, "i2c": I2c, "spi": Spi}
OPS = {"shorter": "shorter than", "longer": "longer than", "between": "between", "outside": "outside"}


def make(spec: dict, rate: int):
    return KINDS[spec["type"]](spec, rate)


def clean(s: dict, nch: int) -> dict:
    """The settings as they came from outside, with everything checked; ValueError says what is wrong."""
    t = s.get("type")

    def ch(k: str, what: str, need: bool = True):
        v = s.get(k)
        if v is None or v == "":
            if need:
                raise ValueError(f"Choose the channel for {what}.")
            return None
        if not 0 <= int(v) < nch:
            raise ValueError(f"There is no channel {v}.")
        return int(v)

    def one(k: str, options, default):
        v = s.get(k)
        v = default if v is None else v
        if v not in options:
            raise ValueError(f"{k} must be one of: {', '.join(map(str, options))}.")
        return v

    def data() -> str:
        parse_pattern(s.get("data") or "")
        return str(s["data"]).strip()

    def different(o: dict, *keys) -> None:
        used = [o[k] for k in keys if o[k] is not None]
        if len(set(used)) < len(used):
            raise ValueError("Each line needs a different channel.")
    if t == "pulse":
        o = {"type": t, "ch": ch("ch", "the pulse"), "level": one("level", ("1", "0", "e"), "1"), "op": one("op", OPS, "shorter"),
             "min": float(s.get("min") or 0), "max": float(s.get("max") or 0)}
        for k in ("min", "max"):
            if not 0 <= o[k] < 1e5:
                raise ValueError("That width is not valid.")
        if o["op"] != "shorter" and not o["min"] or o["op"] != "longer" and not o["max"]:
            raise ValueError("Write the width of the pulse (500 ns, 20 us, 3 ms).")
        if o["op"] in ("between", "outside") and o["min"] > o["max"]:
            raise ValueError("The first width must be the shorter one.")
        return o
    if t == "uart":
        o = {"type": t, "ch": ch("ch", "the UART line"), "baud": int(s.get("baud") or 115200), "bits": one("bits", (5, 6, 7, 8), 8),
             "parity": one("parity", ("none", "even", "odd"), "none"), "invert": bool(s.get("invert")), "match": one("match", ("data", "any", "error"), "data"), "data": ""}
        if not 10 <= o["baud"] <= 12_000_000:
            raise ValueError("That baud rate is not valid.")
        if o["match"] == "data":
            o["data"] = data()
        return o
    if t == "i2c":
        a = s.get("addr")
        if isinstance(a, str):
            a = int(a, 16) if a.strip() else None
        o = {"type": t, "scl": ch("scl", "SCL"), "sda": ch("sda", "SDA"), "match": one("match", ("nack", "address", "data", "start", "stop"), "nack"),
             "addr": a, "rw": one("rw", ("any", "r", "w"), "any"), "where": one("where", ("start", "any"), "start"), "data": ""}
        different(o, "scl", "sda")
        if a is not None and not 0 <= a <= 127:
            raise ValueError("The address has 7 bits: from 00 to 7F, without the read/write bit.")
        if o["match"] == "data":
            o["data"] = data()
        return o
    if t == "spi":
        o = {"type": t, "clk": ch("clk", "the clock"), "data_ch": ch("data_ch", "the data (MOSI or MISO)"), "cs": ch("cs", "chip select", False), "cs_high": bool(s.get("cs_high")),
             "mode": one("mode", (0, 1, 2, 3), 0), "lsb": bool(s.get("lsb")), "where": one("where", ("start", "any"), "start"), "data": data()}
        different(o, "clk", "data_ch", "cs")
        return o
    raise ValueError("Unknown trigger.")


def check_rate(s: dict, rate: int) -> str:
    """Why this sample rate is too low for the trigger, or nothing."""
    if s["type"] == "uart" and rate < 3 * s["baud"]:
        return f"To find {s['baud']} baud the sample rate must be at least {3 * s['baud'] / 1e6:g} MS/s."
    if s["type"] == "pulse":
        w = min(x for x in (s["min"] if s["op"] != "shorter" else 0, s["max"] if s["op"] != "longer" else 0) if x)
        if w * rate < 1:
            return "At this sample rate a sample is longer than that pulse. Choose a higher rate."
    return ""


def _time(t: float) -> str:
    for u, n in ((1, "s"), (1e-3, "ms"), (1e-6, "µs"), (1e-9, "ns")):
        if t >= u * 0.9999999:
            break
    return f"{t / u:.6g} {n}"


def describe(s: dict, names: list[str]) -> str:
    n = lambda k: names[s[k]] if s[k] < len(names) else f"D{s[k]}"
    if s["type"] == "pulse":
        w = {"shorter": _time(s["max"]), "longer": _time(s["min"])}.get(s["op"], f"{_time(s['min'])} and {_time(s['max'])}")
        return f"{n('ch')}: {({'1': 'high pulse', '0': 'low pulse', 'e': 'pulse'})[s['level']]} {OPS[s['op']]} {w}"
    if s["type"] == "uart":
        return f"UART {n('ch')} at {s['baud']}: " + {"any": "any byte", "error": "framing or parity error", "data": s["data"]}[s["match"]]
    if s["type"] == "i2c":
        who = (f" 0x{s['addr']:02X}" if s["addr"] is not None else "") + {"any": "", "r": " read", "w": " write"}[s["rw"]]
        return "I²C: " + {"nack": "NACK" + (" from" + who if who else ""), "address": "address" + (who or " (any)"), "data": f"{s['data']}" + (" in" + who if who else ""),
                          "start": "start", "stop": "stop"}[s["match"]]
    return f"SPI {n('data_ch')}: {s['data']}" + (" at the start of the transfer" if s["cs"] is not None and s["where"] == "start" else "")
