"""How often detection is right with the real captures of sigrok: python tests/detection.py <folder with sigrok-dumps>  (about 15 s)

The names of the channels are not given to it."""
import collections
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from weblogic import files
from weblogic.capture import Capture
from weblogic.detect import detect

KNOWN = {"uart": ("UART", "LIN"), "i2c": ("I²C",), "spi": ("SPI",), "can": ("CAN", "CAN FD"), "onewire": ("1-Wire",), "swd": ("SWD",), "i2s": ("I²S",), "led/ws281x": ("WS281x LEDs",), "led/ws2812b_neopixel24": ("WS281x LEDs",)}
UNKNOWN = ["usb", "jtag", "ps2", "lpc", "sdcard", "spdif", "stepper_motor", "graycode", "am230x", "dcf77", "mdio", "ir/rc-5", "ir/rc-6", "ir/sirc"]


def one(p: Path):
    with tempfile.TemporaryDirectory() as t:
        c = Capture.create(Path(t) / "c")
        try:
            n = len(files.load(p, p.name, c.folder)["names"])
        except files.FileError:
            return None
        return [(f["name"], f["conf"]) for f in detect(c, [f"D{i}" for i in range(n)], list(range(n)))["found"]] if c.rate else None


if __name__ == "__main__":
    root = Path(sys.argv[1]) / "sigrok-dumps"
    with ProcessPoolExecutor(6) as ex:
        for kind in [*KNOWN, *UNKNOWN]:
            files_ = [p for p in sorted((root / kind).rglob("*.sr")) if p.stat().st_size < 6e6]
            r = [(p, x) for p, x in zip(files_, ex.map(one, files_)) if x is not None]
            want = KNOWN.get(kind, ())
            other = collections.Counter(n for _, x in r for n, c in x if n not in (*want, "PWM", "Clock") and c >= 0.7)
            print(f"{kind:24} " + (f"{sum(any(n in want for n, _ in x) for _, x in r)} of {len(r)}" if want else f"{sum(any(n not in ('PWM', 'Clock') and c >= 0.7 for n, c in x) for _, x in r)} wrong of {len(r)}"), " others:", dict(other) or "-", flush=True)
