"""Guesses which protocols there are in a capture, with their settings.

It works on the edges, not on the samples.  Each protocol has something that is hard to find by chance: in I²C there are 9 clocks between a start
and a stop, in CAN the checksum is right, in SPI there are whole bytes while chip select is active...  What explains several channels is looked for first,
and the channels that it explains are not looked at again."""
from __future__ import annotations

import itertools
import re
from math import gcd

import numpy as np

QUOTA = 60_000                          # edges of each channel that are enough
MAX_SAMPLES = 400_000_000
BAUDS = [300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 28800, 31250, 38400, 57600, 76800, 115200, 230400, 250000, 256000, 460800, 500000, 921600, 1000000, 1500000, 2000000, 3000000]
CAN_RATES = [10_000, 20_000, 33_333, 50_000, 83_333, 100_000, 125_000, 250_000, 500_000, 800_000, 1_000_000]


class Line:
    """The edges of a channel: positions, level before the first one, and the sample until which they are known."""

    def __init__(self, ch: int, name: str, e: np.ndarray, first: int, start: int, end: int) -> None:
        self.ch, self.name, self.e, self.first, self.start, self.end = ch, name, e, first, start, end

    def at(self, t):
        return self.first ^ (np.searchsorted(self.e, t, "right") & 1)

    def edges(self, rising: bool) -> np.ndarray:
        return self.e[(1 if self.first == rising else 0)::2]

    rise = property(lambda s: s.edges(True))
    fall = property(lambda s: s.edges(False))

    def until(self, end: int) -> "Line":
        return self if end >= self.end else Line(self.ch, self.name, self.e[:np.searchsorted(self.e, end)], self.first, self.start, end)

    def pulses(self, level: int) -> tuple[np.ndarray, np.ndarray]:
        """Start and width of the whole pulses with that level."""
        i = 0 if self.first != level else 1
        s, x = self.e[i::2], self.e[i + 1::2]
        return s[:len(x)], x - s[:len(x)]

    @property
    def idle(self) -> int:
        w = np.diff(np.concatenate([[self.start], self.e, [self.end]]))
        return self.first ^ int(w.argmax() & 1)


def lines(cap, names: list[str], chans: list[int], a: int = 0, b: int | None = None, quota: int = QUOTA) -> list[Line]:
    s = cap.reader.samples
    b = min(cap.count if b is None else b, cap.count, a + MAX_SAMPLES)
    parts: dict[int, list] = {c: [] for c in chans}
    count, end = dict.fromkeys(chans, 0), dict.fromkeys(chans, b)
    live = list(chans)
    if b <= a:
        return []
    for i in range(a, b, 1 << 21):
        x = np.asarray(s[i:min(b, i + (1 << 21))])
        p = np.asarray(s[max(a, i - 1):i + len(x) - 1])
        d = (x[1:] if i == a else x) ^ p
        mask = d.dtype.type(sum(1 << c for c in live))
        at = np.flatnonzero(d & mask)
        if len(at):
            v = d[at]
            at = at + i + (i == a)
            for c in list(live):
                e = at[(v >> v.dtype.type(c) & v.dtype.type(1)) != 0]
                parts[c].append(e)
                count[c] += len(e)
                if count[c] >= quota:
                    live.remove(c)
                    end[c] = i + len(x)
        if not live:
            break
    out = []
    for c in chans:
        e = np.concatenate(parts[c]) if parts[c] else np.empty(0, np.int64)
        if len(e) > quota:
            end[c], e = int(e[quota]), e[:quota]
        out.append(Line(c, names[c], e.astype(np.int64), int(s[a]) >> c & 1, a, end[c]))
    return out


def known(name: str) -> str:
    return re.sub(r"[^a-z]", "", name.lower())


def result(name, conf, chans, stack, why, preview="", **kw) -> dict:
    return {"name": name, "conf": round(float(min(conf, 0.99)), 2), "channels": {k: v.ch for k, v in chans.items()}, "stack": stack, "why": why, "preview": preview, **kw}


def hz(f: float) -> str:
    return f"{f / 1e6:.4g} MHz" if f >= 1e6 else f"{f / 1e3:.4g} kHz" if f >= 1e3 else f"{f:.4g} Hz"


def show(b: bytes) -> str:
    text = sum(32 <= x < 127 or x in b"\r\n\t" for x in b)
    return '"' + b.decode("latin1").replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t") + '"' if b and text >= 0.9 * len(b) else b.hex(" ").upper()


# ---------------------------------------------------------------- two lines and more
def i2c(c: Line, d: Line, rate: int):
    end = min(c.end, d.end)
    c, d = c.until(end), d.until(end)
    up = c.rise
    if len(up) < 10 or len(d.e) < 3:
        return None
    high = (c.at(d.e) == 1) & (c.at(d.e - 1) == 1)
    falls = d.at(d.e) == 0
    starts, stops = d.e[high & falls], d.e[high & ~falls]
    if not len(starts) or len(stops) < 1 and len(starts) < 2:
        return None
    marks = np.sort(np.concatenate([starts, stops, [end]]))
    k = np.searchsorted(marks, starts)
    ok = k + 1 < len(marks)
    s, e = starts[ok], marks[k[ok] + 1]
    if not len(s):
        return None
    i, n = np.searchsorted(up, s), np.searchsorted(up, e) - np.searchsorted(up, s)
    good = (n % 9 == 1) & (n > 9) | (e == end) & (n > 90)          # a very long one may not have ended yet
    seen = (e < end) | good
    s, i, n, good = s[seen], i[seen], n[seen], good[seen]
    if not len(s):
        return None
    if good.mean() < 0.85:
        return None
    first = up[i[good][:, None] + np.arange(9)]
    step = np.diff(first, axis=1)
    if n[good].sum() < 0.5 * len(up) or np.mean(step.max(axis=1) < 5 * np.median(step, axis=1)) < 0.5:      # the clock is only for this, and it is regular
        return None
    v = d.at(first)
    head, ack = (v[:, :8] << np.arange(7, -1, -1)).sum(axis=1), v[:, 8] == 0
    if good.sum() < 3 and (not ack.any() or n.max() < 19):
        return None
    who = sorted(set((head[ack] >> 1).tolist()))
    f = rate / np.median(np.diff(first, axis=1))
    lost = sorted(set((head[~ack] >> 1).tolist()) - set(who))
    text = "devices " + ", ".join(f"0x{x:02X}" for x in who[:12]) if who else "nobody answers"
    if lost:
        text += f"; no answer from {len(lost)} addresses" if len(lost) > 4 else "; no answer from " + ", ".join(f"0x{x:02X}" for x in lost)
    conf = good.mean() * (1 - 0.25 ** good.sum()) * (1 if ack.any() else 0.7)
    return result("I²C", conf, {"scl": c, "sda": d}, [{"id": "i2c", "channels": {"scl": c.ch, "sda": d.ch}}],
                  f"9 clocks per byte in {good.sum()} of {len(good)} transfers, at {hz(f)}", text)


def spi_role(name: str) -> str | None:
    k = known(name)
    return "miso" if re.search("miso|^do$|cipo", k) else "mosi" if re.search("mosi|sdo$|^di$|^sdi$|copi", k) else None


def other_job(name: str) -> bool:
    """The name says that this line is not an asynchronous one."""
    return bool(spi_role(name) or re.search("clk|sck|scl|sda|^n?cs$|^n?ss$|rts|cts", known(name)))


def _phase(c: Line, d: Line, ranges, half: float) -> tuple[float, int] | None:
    """Of the changes of a data line inside the transfers, the part that comes after a rising edge of the clock; None if it changes at any moment."""
    s, e = ranges
    if not len(d.e):
        return None
    k = np.searchsorted(s, d.e + 2 * half, "right") - 1
    inside = (k >= 0) & (d.e <= e[np.maximum(k, 0)] + 2 * half)
    if inside.mean() < (0.4 if spi_role(d.name) else 0.9):          # MISO often floats when its device is not selected
        return None
    i = np.searchsorted(c.e, d.e + 1, "right") - 1
    first = np.searchsorted(c.e, s)[np.maximum(k, 0)]
    use = inside & (i >= first) & (i >= 0)
    if not use.any():
        return 0.5, 0
    return float(c.at(c.e[i[use]]).mean()), int(use.sum())


def _spi(c: Line, others: list[Line], s: np.ndarray, e: np.ndarray, spans, cs: Line | None, high: bool, rate: int, conf: float, n: np.ndarray):
    half = float(np.median(np.diff(c.e)))
    idle = c.at(s) if cs is None else c.at(s)
    cpol = int(round(float(np.median(idle))))
    data = []
    for d in others:
        p = _phase(c, d, spans, half)
        if p and (p[1] == 0 or p[0] < 0.2 or p[0] > 0.8):
            data.append((d, *p))
    use = [x for x in data if x[2]]
    if sum(x[2] for x in use) < 3:
        return None
    after_rise = sum(x[1] * x[2] for x in use) / sum(x[2] for x in use)
    data = [x for x in data if x[2] < 3 or (x[1] > 0.5) == (after_rise > 0.5)]
    rising = after_rise < 0.5                                       # it changes after the falling edge: it is read at the rising one
    cpha = int(rising == bool(cpol))
    clocks = c.rise if rising else c.fall
    i = np.searchsorted(clocks, s)
    word = n // 2
    g = 0
    for x in np.unique(word).tolist():
        g = gcd(g, x)
    size = 8 if g % 8 == 0 else g
    if size < 4:
        return None
    ok = i + size <= len(clocks)
    if not ok.any():
        return None
    start = clocks[i[ok][:, None] + np.arange(size)]
    busy = lambda d: float(np.mean(np.ptp(d.at(start), axis=1) > 0))
    out, sure = {}, True
    for x in data:
        role = spi_role(x[0].name)
        if role and role not in out:
            out[role] = x[0]
    left = sorted((x[0] for x in data if x[0] not in out.values()), key=lambda d: (-busy(d), -len(d.e)))
    for role in ("mosi", "miso"):
        if role not in out and left:
            out[role] = left.pop(0)
            sure = False
    chans = {"clk": c, **({"cs": cs} if cs else {}), **out}
    opts = {k: v for k, v in (("cpol", cpol), ("cpha", cpha), ("wordsize", size), ("cs_polarity", "active-high" if high else "active-low"))
            if v != {"cpol": 0, "cpha": 0, "wordsize": 8, "cs_polarity": "active-low"}[k]}
    said = []
    for role in ("mosi", "miso"):
        if role in out and size == 8:
            j = int(i[0])
            m = min(int(word[0]) // 8, 12)
            if j + 8 * m <= len(clocks) and m:
                said.append(f"{role.upper()} " + show(np.packbits(out[role].at(clocks[j:j + 8 * m]).astype(np.uint8)).tobytes()))
    note = "" if sure or len(out) < 2 else "MOSI and MISO may be the other way round"
    f = rate / (2 * np.median(np.diff(c.e)))
    return result("SPI", conf * (1 if size == 8 else 0.8), chans, [{"id": "spi", "channels": {k: v.ch for k, v in chans.items()}, "options": opts}],
                  f"mode {2 * cpol + cpha}, {hz(f)}, whole {'bytes' if size == 8 else f'words of {size} bits'} in {len(s)} transfers" + ("" if cs else ", without chip select"), " · ".join(said), note=note)


def spi_cs(ls: list[Line], rate: int) -> list[dict]:
    out = []
    for c, s in itertools.permutations(ls, 2):
        end = min(c.end, s.end)
        c1, s1 = c.until(end), s.until(end)
        if len(c1.e) < 16 or not 1 <= len(s1.e) <= len(c1.e) / 7:
            continue
        lv = s1.at(c1.e)
        for active in (0, 1):
            share = float((lv == active).mean())
            if share < 0.1:
                continue
            a, w = s1.pulses(active)
            b = a + w
            ends = [[s1.start], s1.e[:1]] if s1.first == active and len(s1.e) else None, [s1.e[-1:], [end]] if len(s1.e) and s1.at(end) == active else None
            w = [(s1.start, s1.e[:1][0])] if ends[0] else []
            w += [*zip(a.tolist(), b.tolist())] + ([(s1.e[-1], end)] if ends[1] else [])
            spans = np.array([x[0] for x in w]), np.array([x[1] for x in w])
            for x in ends:                                         # the transfers that the capture cuts are good if they are whole anyway
                if x and (k := int(np.diff(np.searchsorted(c1.e, [x[0][0], x[1][0]]))[0])) and k % 16 == 0:
                    a, b = np.append(a, x[0]), np.append(b, x[1])
            order = np.argsort(a)
            a, b = a[order], b[order]
            n = np.searchsorted(c1.e, b) - np.searchsorted(c1.e, a)
            n += (n % 16 == 15) & (np.searchsorted(c1.e, b, "right") > np.searchsorted(c1.e, b))         # the last clock and chip select in the same sample
            full = n > 0
            if not full.any():
                continue
            a, b, n = a[full], b[full], n[full]
            even = n % 2 == 0
            good = float((n % 16 == 0).mean())
            if good < 0.9 and not (even.all() and (n >= 8).all() and len(set(n.tolist())) == 1):
                continue
            if share < 0.95 and (len(a) < 3 or good < 0.97):       # the clock may be shared with other devices
                continue
            if share < 0.95 and periodic(c1):
                continue
            step = np.diff(c1.rise)
            if np.mean(step < 0.4 * np.median(step)) > 0.05:       # a clock is regular
                continue
            conf = 0.97 * max(good, 0.8) * (1 if active == 0 else 0.85) * (1 if share > 0.95 else 0.8) * (1 - 0.5 ** (len(a) + n.sum() / 16)) * (0.75 + 0.25 * float(full.mean()))
            r = _spi(c1, [x.until(end) for x in ls if x is not c and x is not s], a, b, spans, s1, active == 1, rate, conf, n)
            if r:
                out.append(r)
    return out


def spi_bare(ls: list[Line], rate: int) -> list[dict]:
    out = []
    for c in ls:
        if len(c.e) < 64:
            continue
        step = np.diff(c.e)
        m = float(np.median(step))
        cut = np.flatnonzero(step > 6 * m)
        up = np.diff(c.rise)
        if len(cut) < 3 or np.mean(up < 0.4 * np.median(up)) > 0.05:
            continue
        lo, hi = np.concatenate([[0], cut + 1]), np.concatenate([cut, [len(c.e) - 1]])
        lo, hi = lo[1:-1], hi[1:-1]                                 # the first and the last may be cut
        n = hi - lo + 1
        if len(n) < 2 or np.mean(n % 16 == 0) < 0.95:
            continue
        r = _spi(c, [x.until(c.end) for x in ls if x is not c], c.e[lo] - 1, c.e[hi], (c.e[:1] - 1, c.e[-1:]), None, False, rate, 0.75, n)
        if r:
            out.append(r)
    return out


def i2s(ls: list[Line], rate: int) -> list[dict]:
    out = []
    for c, w in itertools.permutations(ls, 2):
        end = min(c.end, w.end)
        c1, w1 = c.until(end), w.until(end)
        if len(c1.e) < 200 or len(w1.e) < 6 or len(w1.e) * 10 > len(c1.e):
            continue
        n = np.diff(np.searchsorted(c1.e, w1.e + 1, "right"))
        step = np.diff(c1.e)
        m = int(np.median(n))
        if m % 2 or not 16 <= m <= 128 or np.mean(np.abs(n - m) <= 1) < 0.95 or np.mean(step > 4 * np.median(step)) > 0.01:
            continue
        for d in ls:
            if d is c or d is w or len(d.e) < 8:
                continue
            p = _phase(c1, d.until(end), (c1.e[:1], c1.e[-1:]), 0)
            if p and p[0] < 0.1:
                f = rate * (len(w1.e) - 1) / 2 / (w1.e[-1] - w1.e[0])
                ch = {"sck": c, "ws": w, "sd": d}
                out.append(result("I²S", 0.9, ch, [{"id": "i2s", "channels": {k: v.ch for k, v in ch.items()}}], f"{m // 2} clocks per channel, {hz(f)} sample rate"))
    return out


def swd(c: Line, d: Line, rate: int):
    end = min(c.end, d.end)
    c, d = c.until(end), d.until(end)
    up = c.rise[:20000]
    if len(up) < 60 or periodic(d) or np.mean(np.diff(up) < 0.4 * np.median(np.diff(up))) > 0.05:
        return None
    b = d.at(up - 1).astype(np.uint8).tobytes()                     # the device changes its bits at the rising edge itself
    i = n = bad = 0
    ids = []
    while i + 46 < len(b):
        if b[i] == 0:
            i += 1
            continue
        if b[i:i + 40] == b"\1" * 40:                               # line reset
            while i < len(b) and b[i]:
                i += 1
            continue
        ap, rw, a2, a3, par, stop, park = b[i + 1:i + 8]
        if (ap ^ rw ^ a2 ^ a3) == par and not stop and park and b[i + 9:i + 12] in (b"\1\0\0", b"\0\1\0"):
            n += 1
            if rw and not ap | a2 | a3 and b[i + 9]:
                ids.append(sum(x << k for k, x in enumerate(b[i + 12:i + 44])))
            i += 45 if b[i + 9] else 13
        else:
            bad += 1
            i += 1
    if n < 4 or n < 4 * bad / 3 or 45 * n < 0.3 * len(up):
        return None
    ch = {"swclk": c, "swdio": d}
    return result("SWD", 0.95 * n / (n + bad / 4), ch, [{"id": "swd", "channels": {k: v.ch for k, v in ch.items()}}], f"{n} requests with the right parity and acknowledge, at {hz(rate / np.median(np.diff(up)))}",
                  f"IDCODE 0x{ids[0]:08X}" if ids else "")


# ---------------------------------------------------------------- one line
def periodic(x: Line):
    up = x.rise
    if len(up) < 6:
        return None
    p = np.diff(up)
    m = float(np.median(p))
    return m if np.mean(np.abs(p - m) <= max(1.01, 0.02 * m)) > 0.97 and up[-1] - up[0] < 1.2 * m * len(p) else None      # without pauses


def can(x: Line, rate: int):
    if len(x.e) < 20 or x.idle != 1:
        return None
    w = np.diff(x.e)
    best = None
    for f in CAN_RATES:
        t = rate / f
        r = w[w < 6.6 * t] / t
        if t < 1.9 or len(r) < 15 or t > 3 and np.mean(np.abs(r - np.round(r)) < 0.3) < 0.9 or np.mean(r < 0.45) > 0.03:
            continue
        good = bad = fd = 0
        ids: list[str] = []
        i = 0 if x.first else 1
        while i < len(x.e) - 10 and good + bad + fd < 60:
            j, bits, run, lvl = i, [], 0, 0
            while j < len(w):
                k = round(w[j] / t)
                bits += [lvl] * min(k, 12)
                lvl ^= 1
                j += 1
                if k > 6:
                    break
            i = j if (j - i) % 2 == 0 else j + 1
            v = _can_frame(bits)
            if v is None:
                bad += 1
            elif v == "fd":
                fd += 1
            else:
                good += 1
                ids.append(v)
        if good and good >= bad or fd > 2 * bad and fd > 1 and t > 3:
            conf = 0.98 * (good + 1) / (good + 1 + bad / 2) if good else 0.6
            if not best or conf > best["conf"]:
                best = result("CAN" if good else "CAN FD", conf, {"can_rx": x}, [{"id": "can", "channels": {"can_rx": x.ch}, "options": {"nominal_bitrate": f}}],
                              f"{f / 1000:g} kbit/s, " + (f"{good} frames with the right checksum" if good else f"{fd} frames"), "identifiers " + ", ".join(sorted(set(ids))[:10]) if ids else "")
    return best


def _can_frame(raw: list[int]):
    bits, run, last, skip = [], 0, None, False
    for b in raw:
        if skip:                                                    # a stuffed bit
            skip = False
            if b == last:
                break
            run, last = 1, b
            continue
        run = run + 1 if b == last else 1
        last = b
        bits.append(b)
        skip = run == 5
    num = lambda a, n: int("".join(map(str, bits[a:a + n])), 2)
    if len(bits) < 34 or bits[0]:
        return None
    if not bits[13]:
        name, rtr, fd, p = f"{num(1, 11):03X}", bits[12], bits[14], 15
    else:
        if len(bits) < 54:
            return None
        name, rtr, fd, p = f"{num(1, 11) << 18 | num(14, 18):08X}", bits[32], bits[33], 35
    if fd:
        return "fd"
    n = p + 4 + (0 if rtr else 8 * min(num(p, 4), 8))
    if len(bits) < n + 15:
        return None
    crc = 0
    for b in bits[:n]:
        top = b ^ crc >> 14 & 1
        crc = crc << 1 & 0x7fff
        if top:
            crc ^= 0x4599
    return name if crc == num(n, 15) else None


def onewire(x: Line, rate: int):
    s, w = x.pulses(0)
    us = w * 1e6 / rate
    if rate < 100_000 or len(s) < 9 or x.idle != 1:
        return None
    r = np.flatnonzero((us > 400) & (us < 1100))
    r = r[r + 1 < len(s)]
    if not len(r):
        return None
    gap = (s[r + 1] - s[r] - w[r]) * 1e6 / rate
    seen = (gap < 80) & (us[r + 1] > 50) & (us[r + 1] < 320)
    rest = np.delete(us, np.unique(np.concatenate([r, r[seen] + 1])))
    if seen.mean() < 0.3 or len(rest) < 8 or np.mean(rest < 125) < 0.97:
        return None
    cuts = np.append(r, len(s))
    n = np.diff(cuts) - 1 - seen
    n = n[n > 0]
    if len(n) > 1 and np.mean(n[:-1] % 8 == 0) < 0.4 and np.mean(n[:-1] % 8 < 3) < 0.5:
        return None
    return result("1-Wire", 0.95 * (0.7 + 0.3 * seen.mean()), {"owr": x}, [{"id": "onewire_link", "channels": {"owr": x.ch}}, {"id": "onewire_network"}],
                  f"{len(r)} resets of about {np.median(us[r]):.0f} µs, {int(seen.sum())} answered")


def ws281x(x: Line, rate: int):
    s, w = x.pulses(1)
    if rate < 4_000_000 or len(s) < 24:
        return None
    ns, p = w * 1e9 / rate, np.diff(s) * 1e9 / rate
    near = p < 3000
    if np.mean((ns > 100) & (ns < 1100)) < 0.99 or near.sum() < 20 or np.mean((p[near] > 900) & (p[near] < 1900)) < 0.97 or np.any(p[~near] < 9000):
        return None
    cuts = np.concatenate([[0], np.flatnonzero(~near) + 1, [len(s)]])
    n = np.diff(cuts)
    n = n[1:-1] if len(n) > 2 else n
    if np.mean(n % 24 == 0) < 0.9 and np.mean(n % 32 == 0) < 0.9:
        return None
    return result("WS281x LEDs", 0.92, {"din": x}, [{"id": "rgb_led_ws281x", "channels": {"din": x.ch}}], f"bits of {np.median(p[near]) / 1000:.2f} µs, whole colours")


def nec(x: Line, rate: int):
    for mark in (0, 1):
        s, w = x.pulses(mark)
        ms = w * 1e3 / rate
        lead = np.flatnonzero((ms > 7.5) & (ms < 10.5))
        lead = lead[lead + 1 < len(s)]
        if not len(lead):
            continue
        space = (s[lead + 1] - s[lead] - w[lead]) * 1e3 / rate
        full = lead[(space > 3.8) & (space < 5)]
        good = sum(bool(np.all(np.abs(ms[k + 1:k + 34] - 0.56) < 0.2)) and len(ms[k + 1:k + 34]) == 33 for k in full)
        if good:
            return result("Infrared, NEC", 0.95, {"ir": x}, [{"id": "ir_nec", "channels": {"ir": x.ch}, "options": {} if mark == 0 else {"polarity": "active-high"}}], f"{good} commands of 32 bits after 9 + 4.5 ms")
    return None


def _uart_frames(x: Line, t: float, nbits: int, inv: int, limit: int = 600) -> np.ndarray:
    """Bits of each frame: start, nbits, stop.  Breaks are left out."""
    off = (np.arange(nbits + 2) + 0.5) * t
    fl = x.edges(bool(inv))
    if not len(fl):
        return np.empty((0, nbits + 2), np.uint8)
    e = np.concatenate([[x.start], x.e])
    rest = np.flatnonzero(np.diff(e) >= (nbits + 1) * t)            # after a pause it is sure where a byte begins
    rest = rest[(rest & 1) == (x.first ^ (1 - inv))]
    ways = [int(np.searchsorted(fl, e[rest[0] + 1]))] if len(rest) and rest[0] < 0.7 * len(e) else range(min(10, len(fl)))
    best = np.empty((0, nbits + 2), np.uint8)
    for w in ways:
        out, seen, end = [], -1.0, x.end - off[-1]
        for f in fl[w:w + limit * 6].tolist():
            if f < seen or f > end:
                continue
            out.append(f)
            seen = f + off[-1]
            if len(out) >= limit:
                break
        if not out:
            continue
        m = (x.at(np.floor(np.array(out)[:, None] + off[None, :])) ^ inv).astype(np.uint8)
        m = m[m.any(axis=1)]
        if not len(best) or len(m) and m[:, -1].mean() > best[:, -1].mean():
            best = m
    return best


def follows(x: Line, others: list[Line]) -> bool:
    """The changes come always at the same distance from those of another line that changes more: it is data with a clock."""
    for y in others:
        if y is x or len(y.e) < 1.5 * len(x.e) or len(x.e) < 8:
            continue
        i = np.searchsorted(y.e, x.e + 1, "right") - 1
        d = (x.e - y.e[np.maximum(i, 0)])[i >= 0]
        if len(d) < 8:
            continue
        half = float(np.median(np.diff(y.e)))
        near = float(np.mean(np.abs(d - np.median(d)) <= 1))
        if near > 0.85 and half >= 4 or near > 0.97 and half >= 2 and np.median(d) <= 1 and len(d) > 50:
            return True
    return False


def uart(x: Line, rate: int, others: list[Line] = []):
    if len(x.e) < 4 or periodic(x) or other_job(x.name) or follows(x, others):
        return None
    best = None
    for inv in (0, 1):
        r = _uart(x, rate, inv)
        if r and inv != 1 - x.idle:                                 # the longest silence has the other level
            r = (r[0] * 0.9, *r[1:])
        if r and (best is None or r[0] > best[0] + 0.03):
            best = (*r, inv)
    if not best or best[0] < 0.4:
        return None
    score, f, bits, par, v, share, n, inv = best
    text = np.mean([(32 <= q < 127) or q in (9, 10, 13) for q in v.tolist()]) > 0.9
    if inv and not text:
        score *= 0.75                                               # other signals look like this
    o = {"baudrate": f, "data_bits": bits, "parity": par, "format": "ascii" if text else "hex", "invert_rx": "yes" if inv else "no"}
    base = {"baudrate": 115200, "data_bits": 8, "parity": "none", "format": "hex", "invert_rx": "no"}
    low, w = x.pulses(inv)
    after = np.searchsorted(x.e, low + w)                           # LIN: a long low pulse and then 0x55
    t, lin = rate / f, 0
    for i in after[(w > 11 * t) & (w < 30 * t)].tolist():
        q = np.diff(x.e[i + 1:i + 11]) / t
        lin += len(q) == 9 and bool(np.all(np.abs(q - 1) < 0.3))
    stack = [{"id": "uart", "channels": {"rx": x.ch}, "options": {k: q for k, q in o.items() if q != base[k]}}]
    if lin:
        stack.append({"id": "lin"})
    return result("LIN" if lin else "UART", score, {"rx": x}, stack,
                  f"{f} baud, {bits}{par[0].upper()}1" + (", inverted" if inv else "") + f": {round(share * n)} of {n} bytes well formed" + (f", {lin} frames that begin with break and 0x55" if lin else ""),
                  show(v[:40].tobytes()))


def _uart(x: Line, rate: int, inv: int):
    w = np.diff(x.e).astype(float)
    best = None
    for f in [*BAUDS, None]:
        if f is None:                                               # an odd rate: the shortest pulse is a bit
            if best and best[0] > 0.6 or len(w) < 60:
                continue
            t = float(np.percentile(w, 3))
        else:
            t = rate / f
        if t < 2.4:
            continue
        near = w[w < 10.6 * t]
        k = np.maximum(1, np.round(near / t))
        slack = (0.22 if f else 0.12) + 1.1 / t                    # optocouplers and slow edges make some pulses longer
        if len(near) < 3 or np.mean(near < (1 - slack - 0.05) * t) > 0.02 or np.mean(k == 1) < 0.04 or len(near) > 30 and np.mean(k == 1) > 0.85:
            continue
        real = float((near * k).sum() / (k * k).sum())
        if f is not None and abs(real / t - 1) > 0.025 + 0.4 / t:
            continue
        if np.mean(np.abs(near / real - k) < slack + 0.02 * k) < (0.8 if f else 0.95):
            continue
        for bits, par in ((8, "none"), (8, "even"), (8, "odd"), (7, "none")):
            m = _uart_frames(x, real if f is None else t, bits + (par != "none"), inv)
            if len(m) < (30 if not f else 1 if re.search("^[rt]xd?|uart|serial", known(x.name)) else 3):
                continue
            ok = m[:, -1] == 1
            if par != "none":
                ok &= (m[:, 1:-1].sum(axis=1) & 1) == (par == "odd")
            share = float(ok.mean())
            v = (m[:, 1:1 + bits] << np.arange(bits)).sum(axis=1).astype(np.uint8)
            if inv and len(m) < 10 and not re.search("^[rt]xd?|uart|serial", known(x.name)) or not f and (inv or share < 0.995 or len(m) < 60):
                continue
            if share < 0.93 and not (4 < len(m) < 15 and (~ok).sum() <= 1) or len(m) > 2 and len(set(v.tolist())) < (2 if f else 6):
                continue
            real_bits, real_par = bits, par
            if (bits, par) == (8, "none") and len(set(v.tolist())) >= 6 and len(v) >= 12:         # 7 bits and parity look like 8 bits
                ones = np.unpackbits(v[:, None], axis=1).sum(axis=1) & 1
                if ones.max() == ones.min() and (v & 127 >= 9).all():
                    real_bits, real_par, v = 7, "odd" if ones[0] else "even", v & 127
            fit = float(np.mean(np.abs(near / t - k))) if f else 0.1
            chance = 0.6 ** len(m)
            score = share * (1 - chance) * (1 - min(0.3, fit)) * (0.95 if par != "none" else 1) * (0.85 if bits == 7 else 1) * (1 if f else 0.7)
            if best is None or score > best[0] + 0.01:
                best = (score, f or round(rate / real), real_bits, real_par, v, share, len(m))
    return best


def pwm(x: Line, rate: int):
    m = periodic(x)
    if not m:
        return None
    s, w = x.pulses(1)
    d = w / m
    lo, hi = float(np.percentile(d, 2)), float(np.percentile(d, 98))
    fixed = hi - lo <= 0.02 + 2 / m
    return result("Clock" if fixed and abs(d.mean() - 0.5) < 0.03 + 1 / m else "PWM", 0.9, {"data": x}, [{"id": "pwm", "channels": {"data": x.ch}}],
                  f"{hz(rate / m)}, duty cycle {100 * d.mean():.1f} %" if fixed else f"{hz(rate / m)}, duty cycle from {100 * lo:.0f} to {100 * hi:.0f} %")


# ---------------------------------------------------------------- everything
def detect(cap, names: list[str], chans: list[int], a: int = 0, b: int | None = None) -> dict:
    rate = cap.rate
    if not rate:
        return {"found": [], "unknown": [], "quiet": [], "notes": ["The sample rate of this capture is not known."]}
    all_lines = lines(cap, names, chans, a, b)
    left = [x for x in all_lines if len(x.e) >= 2]
    found: list[dict] = []

    def take(results, least: float = 0.5) -> None:
        for r in sorted((r for r in results if r), key=lambda r: (-r["conf"], -len(r["channels"]))):
            used = set(r["channels"].values())
            if r["conf"] >= least and used <= {x.ch for x in left}:
                found.append(r)
                left[:] = [x for x in left if x.ch not in used]
    take(i2c(c, d, rate) for c, d in itertools.permutations(left, 2))
    take(spi_cs(left, rate))
    take(i2s(left, rate))
    take(swd(c, d, rate) for c, d in itertools.permutations(left, 2))
    for f in (can, onewire, nec, ws281x):
        take((f(x, rate) for x in left), 0.7)
    take(spi_bare(left, rate))
    take(uart(x, rate, all_lines) for x in left)
    take(can(x, rate) for x in left if not follows(x, all_lines))   # CAN FD, whose checksum is not verified, only if it is nothing else
    take(pwm(x, rate) for x in left)
    unknown = []
    for x in left:
        w = np.diff(x.e)
        unknown.append({"ch": x.ch, "edges": len(x.e), "more": x.end < all_lines[0].end, "shortest": int(w.min()) if len(w) else None})
    notes = []
    fast = [x for x in all_lines if len(x.e) > 8 and np.percentile(np.diff(x.e), 5) < 3]
    if fast:
        notes.append(f"{', '.join(x.name for x in fast)}: the pulses have fewer than 3 samples. A higher sample rate would give surer results.")
    return {"found": sorted(found, key=lambda r: min(r["channels"].values())), "unknown": unknown, "quiet": [x.ch for x in all_lines if len(x.e) < 2], "notes": notes}
