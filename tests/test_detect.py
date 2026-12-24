"""With real captures of sigrok this was measured apart (docs/detection.md); here, what must never break."""
import numpy as np
import pytest

from weblogic import demo
from weblogic.detect import detect
from test_core import make
from test_triggers import RATE, i2c, wave


def named(r):
    return {x["name"]: x for x in r["found"]}


@pytest.mark.parametrize("rate", [4_000_000, 24_000_000])
def test_demo(tmp_path, rate):
    c = make(tmp_path, demo.pattern(rate), rate)
    r = detect(c, [f"D{i}" for i in range(8)], list(range(8)))
    f = named(r)
    assert set(f) == {"UART", "I²C", "SPI", "PWM"} and not r["unknown"] and all(x["conf"] >= 0.85 for x in f.values())
    assert f["UART"]["channels"] == {"rx": 0} and "115200 baud, 8N1" in f["UART"]["why"] and "temp=21.50C" in f["UART"]["preview"]
    assert f["I²C"]["channels"] == {"scl": 1, "sda": 2} and "0x48" in f["I²C"]["preview"]
    assert f["SPI"]["channels"] == {"clk": 4, "cs": 3, "mosi": 5, "miso": 6} and "mode 0" in f["SPI"]["why"] and "9F 00 00 00" in f["SPI"]["preview"]


@pytest.mark.parametrize("mode", range(4))
def test_spi_modes(tmp_path, mode):
    cs, clk, mosi, miso = demo._Line(1), demo._Line(0), demo._Line(0), demo._Line(0)
    t = 0.001
    for i in range(5):
        t = demo._spi(cs, clk, mosi, miso, t, bytes([3, i, 0xa5, 0x5a]), b"\0\0\x12\x34", 500_000)
    a = wave([(cs, 1), (clk, 0), (mosi, 0), (miso, 0)], t + 0.001)
    # demo gives mode 0; the others are the same bits with the clock inverted or half a period later
    if mode in (1, 3):
        k = a >> 1 & 1
        half = round(RATE / 500_000 / 2)
        a = a & ~np.uint8(2) | np.roll(k, half) << 1 & 2
    if mode in (2, 3):
        a ^= 2
    f = named(detect(make(tmp_path, a, RATE), ["a", "b", "c", "d"] + ["-"] * 4, list(range(8))))
    if mode in (1, 3):
        assert "SPI" in f
    else:
        assert f"mode {mode}" in f["SPI"]["why"] and "03 00 A5 5A" in f["SPI"]["preview"]


@pytest.mark.parametrize("baud, inv", [(9600, False), (921600, False), (57600, True)])
def test_uart(tmp_path, baud, inv):
    line = demo._Line(1)
    t = demo._uart(line, 0.002, b"Hello, this is a text.\r\n" * 3, baud)
    a = wave([(line, 1)], t + 0.002, 8_000_000) ^ inv
    r = detect(make(tmp_path, a, 8_000_000), [f"D{i}" for i in range(8)], list(range(8)))
    o = r["found"][0]["stack"][0]["options"]
    assert len(r["found"]) == 1 and o.get("baudrate", 115200) == baud and o.get("invert_rx", "no") == ("yes" if inv else "no") and o["format"] == "ascii"


def test_nothing_to_find(tmp_path):
    r = np.random.default_rng(3)
    noise = np.repeat(r.integers(0, 256, 40_000, dtype=np.uint8), r.integers(1, 40, 40_000))
    d = detect(make(tmp_path, noise, 4_000_000), [f"D{i}" for i in range(8)], list(range(8)))
    assert d["found"] == [] and len(d["unknown"]) == 8
    d = detect(make(tmp_path, np.zeros(1000, np.uint8), 4_000_000, "z"), [f"D{i}" for i in range(8)], list(range(8)))
    assert d["found"] == [] and len(d["quiet"]) == 8
