import random

import numpy as np
import pytest

from weblogic import demo, triggers
from weblogic.capture import Capture
from weblogic.trigger import Recorder

RATE = 4_000_000


def wave(lines, seconds, rate=RATE):
    """demo lines → samples; also the function from a time to its sample."""
    n = round(seconds * rate)
    a = np.zeros(n, np.uint8)
    for ch, (line, start) in enumerate(lines):
        at = np.minimum(np.ceil(np.array(line.edges) * rate - 1e-6).astype(np.int64), n - 1)
        flips = np.bincount(at, minlength=n) & 1
        a |= ((np.cumsum(flips) + start & 1) << ch).astype(np.uint8)
    return a


def found(spec, a, rate=RATE, cuts=None, dtype=np.uint8):
    t, i = triggers.make(triggers.clean(spec, 8), rate), 0
    for part in np.split(a.astype(dtype), cuts or []):
        r = t.find(part)
        if r is not None:
            assert 0 <= r < len(part)
            return i + r
        i += len(part)
    return None


def everywhere(spec, a, rate=RATE):
    """The same answer however the samples are divided."""
    r = found(spec, a, rate)
    rnd = random.Random(5)
    for n in (1, 3, 40, 400):
        assert found(spec, a, rate, sorted(rnd.sample(range(1, len(a)), n))) == r, n
    for size in (240, 1000, 7):
        assert found(spec, a[:60_000] if size == 7 else a, rate, list(range(size, 60_000 if size == 7 else len(a), size))) == (r if size > 7 or r is not None and r < 60_000 else None)
    assert found(spec, a, rate, dtype=np.uint16) == r
    return r


def test_pulse_matches_brute_force():
    rnd = random.Random(1)
    for _ in range(300):
        a, v = [], rnd.randint(0, 1)
        for _ in range(rnd.randint(1, 25)):
            a += [v] * rnd.randint(1, 12)
            v ^= 1
        b = np.array(a, np.uint8) << 2
        level, op = rnd.choice("01e"), rnd.choice(list(triggers.OPS))
        lo, hi = sorted((rnd.randint(1, 10), rnd.randint(1, 12)))
        cuts = [0, *(np.flatnonzero(np.diff(a)) + 1).tolist(), len(a)]
        best = []
        for k, (s, e) in enumerate(zip(cuts, cuts[1:])):
            if level != "e" and a[s] != int(level):
                continue
            w, whole = e - s, k > 0 and e < len(a)
            short, long = {"shorter": hi, "outside": lo}.get(op), {"longer": lo, "outside": hi}.get(op)
            if short and whole and w < short or op == "between" and whole and lo <= w <= hi:
                best.append(e)
            if long and w > long:
                best.append(s + long)
        spec = {"type": "pulse", "ch": 2, "level": level, "op": op, "min": lo * 1e-6, "max": hi * 1e-6}
        for c in ([], sorted(rnd.sample(range(1, len(a)), min(3, len(a) - 1)))):
            assert found(spec, b, 1_000_000, c) == min(best, default=None), (spec, a, c)


def test_uart():
    line = demo._Line(1)
    t = demo._uart(line, 0.001, b"hello\r\nworld", 115200)
    a = wave([(line, 1)], t + 0.001)
    bit = RATE / 115200
    end = lambda i: 0.001 * RATE + (10 * i + 9.5) * bit                  # the middle of the stop bit of byte i
    u = {"type": "uart", "ch": 0, "baud": 115200}
    assert everywhere({**u, "match": "any"}, a) == pytest.approx(end(0), abs=2)
    assert everywhere({**u, "data": '"world"'}, a) == pytest.approx(end(11), abs=2)
    assert everywhere({**u, "data": "0D 0A ?? 6f"}, a) == pytest.approx(end(8), abs=2)
    assert everywhere({**u, "data": "0D 0B"}, a) is None
    assert everywhere({**u, "match": "error"}, a) is None
    assert everywhere({**u, "match": "error", "parity": "even"}, a) is not None
    assert everywhere({**u, "data": '"wor"', "invert": True}, a ^ 1) == pytest.approx(end(9), abs=2)
    b = a.copy()
    b[int(end(3) - 0.5 * bit):int(end(3) + 0.45 * bit)] = 0             # the stop bit of the fourth byte is broken
    assert everywhere({**u, "match": "error"}, b) == pytest.approx(end(3), abs=2)


def i2c(parts):
    scl, sda = demo._Line(1), demo._Line(1)
    demo._i2c(scl, sda, 0.001, parts)
    return wave([(scl, 1), (sda, 1)], 0.005)


def test_i2c():
    a = i2c([(0x48, False, b"\x01\x02\x03"), (0x48, True, b"\xaa\xbb")])
    q = RATE / 400_000                                                   # a quarter of a bit
    bit = lambda n: 0.001 * RATE + q * (4 + 4 * n + 1)                   # rising edge of clock n
    s = {"type": "i2c", "scl": 0, "sda": 1}
    assert everywhere({**s, "match": "start"}, a) == pytest.approx(0.001 * RATE + 2 * q, abs=2)
    assert everywhere({**s, "match": "address", "addr": "48", "rw": "w"}, a) == pytest.approx(bit(8), abs=2)
    r = everywhere({**s, "match": "address", "addr": 0x48, "rw": "r"}, a)
    assert r == pytest.approx(bit(8 + 27 + 9) + 4 * q, abs=2)
    assert everywhere({**s, "match": "data", "data": "01 02"}, a) == pytest.approx(bit(26), abs=2)
    assert everywhere({**s, "match": "data", "data": "02 03"}, a) is None
    assert everywhere({**s, "match": "data", "data": "02 03", "where": "any"}, a) == pytest.approx(bit(35), abs=2)
    assert everywhere({**s, "match": "data", "data": "aa ??", "addr": 0x48, "rw": "r"}, a) > r
    assert everywhere({**s, "match": "nack"}, a) is None                 # the one that ends the read does not count
    b = a.copy()
    b[int(bit(17) - 2):int(bit(17) + 2 * q + 2)] |= 2                    # nobody accepts the first byte that is written
    assert everywhere({**s, "match": "nack"}, b) == pytest.approx(bit(17), abs=2)
    assert everywhere({**s, "match": "nack", "addr": 0x20}, b) is None


@pytest.mark.parametrize("mode", range(4))
def test_spi(mode):
    cs, clk, mosi, miso = demo._Line(1), demo._Line(0), demo._Line(0), demo._Line(0)
    t = demo._spi(cs, clk, mosi, miso, 0.001, b"\x01\x9f\x02", b"\0\0\0", 500_000)
    t2 = demo._spi(cs, clk, mosi, miso, t, b"\x9f\x11\x22", b"\0\x55\x66", 500_000)
    a = wave([(cs, 1), (clk, 0), (mosi, 0), (miso, 0)], t2 + 0.0005)
    if mode in (1, 2):
        a ^= 2                                                           # data valid at the falling edge
    bit = RATE / 500_000
    last = lambda t0, i: t0 * RATE + 2 * bit + (i * 8.5 + 7.5) * bit     # the last clock of byte i
    s = {"type": "spi", "clk": 1, "data_ch": 2, "cs": 0, "mode": mode}
    assert everywhere({**s, "data": "9f"}, a) == pytest.approx(last(t, 0), abs=2)
    assert everywhere({**s, "data": "9f", "where": "any"}, a) == pytest.approx(last(0.001, 1), abs=2)
    assert everywhere({**s, "data": "9f ?? 22"}, a) == pytest.approx(last(t, 2), abs=2)
    assert everywhere({**s, "data": "f9 88", "lsb": True}, a) == pytest.approx(last(t, 1), abs=2)
    assert everywhere({**s, "data": "55 66", "data_ch": 3, "where": "any"}, a) == pytest.approx(last(t, 2), abs=2)
    assert everywhere({**s, "data": "9f 11 22", "cs": None}, a) == pytest.approx(last(t, 2), abs=2)
    assert everywhere({**s, "data": "77 77"}, a) is None


def test_patterns():
    assert triggers.parse_pattern("9F ?? 0x20,aB") == [0x9f, None, 0x20, 0xab]
    assert triggers.parse_pattern(r'"OK\r\n\x00"') == [79, 75, 13, 10, 0]
    for bad in ("", "9", "zz", '"abc', "9f 2"):
        with pytest.raises(ValueError):
            triggers.parse_pattern(bad)


@pytest.mark.parametrize("spec, text", [
    ({"type": "pulse", "ch": 1}, "width"), ({"type": "pulse", "ch": 9, "max": 1}, "no channel"), ({"type": "uart", "ch": 1, "data": "9"}, "hexadecimal"),
    ({"type": "i2c", "scl": 1, "sda": 1}, "different"), ({"type": "i2c", "scl": 1, "sda": 2, "addr": 200}, "7 bits"), ({"type": "spi", "clk": 1, "data": "00"}, "MOSI"), ({"type": "x"}, "Unknown")])
def test_bad_settings_are_explained(spec, text):
    with pytest.raises(ValueError, match=text):
        triggers.clean(spec, 8)


def test_recorder_uses_them(tmp_path):
    a = demo.pattern(RATE)
    spec = triggers.clean({"type": "spi", "clk": 4, "data_ch": 5, "cs": 3, "data": "03 00 02"}, 8)
    c = Capture.create(tmp_path / "c")
    rec = Recorder(c.folder, 1, RATE, 20_000, triggers.make(spec, RATE), 0.5)
    for i in range(0, len(a), 40_000):
        if not rec.feed(a[i:i + 40_000]):
            break
    rec.close()
    w = found(spec, a)
    assert c.head.trigger == 10_000 and c.count == 20_000
    assert (c.reader.samples[:] == a[w - 10_000:w + 10_000]).all()


@pytest.mark.parametrize("spec", [{"type": "pulse", "ch": 7, "op": "longer", "min": 1}, {"type": "uart", "ch": 0, "baud": 1_000_000, "data": '"zzz"'}, {"type": "i2c", "scl": 1, "sda": 2, "match": "nack"},
                                  {"type": "spi", "clk": 4, "cs": 3, "data_ch": 5, "data": "ff ff ff", "where": "any"}, {"type": "spi", "clk": 4, "data_ch": 5, "data": "ff ff ff"}])
def test_fast_enough_for_the_analyzer(spec):
    """At 24 MS/s, with lines as busy as they can be for each protocol, there must be time to spare."""
    import time
    rate, n = 24_000_000, 4_800_000
    t = np.arange(n)
    a = (t // 24 & 1).astype(np.uint8) | ((t // 12 & 1) << 1 | (t // 24 // 3 & 1) << 2 | (t % 5000 > 4900) * 8 | (t // 2 & 1) << 4 | (t // 40 & 1) << 5 | (t // 100 & 1) << 7).astype(np.uint8)
    x = triggers.make(triggers.clean(spec, 8), rate)
    t0 = time.perf_counter()
    for i in range(0, n, 240_000):
        assert x.find(a[i:i + 240_000]) is None
    used = (time.perf_counter() - t0) / (n / rate)
    print(spec["type"], f"{used:.2f} of real time")
    assert used < 0.8
