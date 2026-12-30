"""A pretend analyzer with real protocols on its inputs, to try everything without hardware."""
from __future__ import annotations

import time

import numpy as np

RATES = [100_000, 200_000, 500_000, 1_000_000, 2_000_000, 4_000_000, 8_000_000, 12_000_000, 16_000_000, 24_000_000]
NAMES = ["TX", "SCL", "SDA", "CS", "CLK", "MOSI", "MISO", "PWM"]
PERIOD = 0.2


class _Line:
    def __init__(self, level: int) -> None:
        self.level, self.edges = level, []

    def to(self, t: float, v: int) -> None:
        if v != self.level:
            self.edges.append(t)
            self.level = v


def _uart(line: _Line, t: float, data: bytes, baud: int) -> float:
    for b in data:
        for bit in [0, *[b >> i & 1 for i in range(8)], 1]:
            line.to(t, bit)
            t += 1 / baud
    return t


def _i2c(scl: _Line, sda: _Line, t: float, parts: list[tuple[int, bool, bytes]], f: int = 100_000) -> float:
    q = 0.25 / f
    for addr, read, data in parts:
        sda.to(t, 1); scl.to(t + q, 1); sda.to(t + 2 * q, 0); scl.to(t + 3 * q, 0)
        t += 4 * q
        for i, b in enumerate([addr << 1 | read, *data]):
            ack = 1 if read and i == len(data) else 0
            for bit in [*[b >> k & 1 for k in range(7, -1, -1)], ack]:
                sda.to(t, bit); scl.to(t + q, 1); scl.to(t + 3 * q, 0)
                t += 4 * q
    sda.to(t, 0); scl.to(t + q, 1); sda.to(t + 2 * q, 1)
    return t + 8 * q


def _spi(cs, clk, mosi, miso, t: float, out: bytes, back: bytes, f: int = 1_000_000) -> float:
    cs.to(t, 0)
    t += 2 / f
    for a, b in zip(out, back):
        for k in range(7, -1, -1):
            mosi.to(t, a >> k & 1); miso.to(t, b >> k & 1)
            clk.to(t + 0.5 / f, 1); clk.to(t + 1 / f, 0)
            t += 1 / f
        t += 0.5 / f
    cs.to(t + 1 / f, 1)
    return t + 4 / f


def pattern(rate: int) -> np.ndarray:
    lines = [_Line(v) for v in (1, 1, 1, 1, 0, 0, 0, 0)]
    tx, scl, sda, cs, clk, mosi, miso, pwm = lines
    for i in range(4):
        base = 0.004 + i * 0.049
        _uart(tx, base, f"temp={21.5 + i * 0.25:.2f}C ok\r\n".encode(), 115200)
        raw = int((21.5 + i * 0.25) * 2) << 7
        _i2c(scl, sda, base + 0.004, [(0x48, True, raw.to_bytes(2, "big"))])
        t = _spi(cs, clk, mosi, miso, base + 0.008, b"\x9f\0\0\0", b"\0\xc2\x20\x15")
        text = b"Lizard Logic demo page %d" % i
        _spi(cs, clk, mosi, miso, t + 20e-6, bytes([3, 0, i, 0]) + bytes(len(text)), bytes(4) + text)
    n = round(PERIOD * 1000)
    for i in range(n):
        duty = 0.5 + 0.4 * np.sin(2 * np.pi * i / n)
        pwm.to(i * 1e-3 + 1e-5, 1); pwm.to((i + duty) * 1e-3, 0)
    total = round(PERIOD * rate)
    a = np.zeros(total, np.uint8)
    for ch, (line, start) in enumerate(zip(lines, (1, 1, 1, 1, 0, 0, 0, 0))):
        at = np.minimum(np.ceil(np.array(line.edges) * rate).astype(np.int64), total - 1)
        flips = np.bincount(at, minlength=total) & 1
        a |= ((np.cumsum(flips) + start & 1) << ch).astype(np.uint8)
    return a


def scan() -> list[dict]:
    return [{"id": "demo", "name": "Demo signals", "channels": 8, "rates": RATES, "problem": "", "names": NAMES}]


def run(rate: int, rec) -> None:
    p = pattern(rate)
    step = max(1, rate // 50)
    i, t0 = 0, time.monotonic()
    while True:
        idx = i % len(p)
        chunk = np.concatenate([p[idx:], p])[:step] if idx + step > len(p) else p[idx:idx + step]
        if not rec.feed(chunk.copy()):
            return
        i += step
        time.sleep(max(0.0, t0 + i / rate - time.monotonic()))
