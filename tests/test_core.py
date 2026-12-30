import json
import random
import time
import zipfile

import numpy as np
import pytest

from weblogic import demo, files, fx2, srd
from weblogic.capture import DONE, FAILED, TILE, WAITING, Capture, Writer
from weblogic.trigger import Recorder, Trigger


def make(tmp_path, a, rate=1_000_000, name="cap"):
    c = Capture.create(tmp_path / name)
    w = Writer(c.folder, a.dtype.itemsize, rate, max(1, len(a)))
    w.write(a)
    w.close()
    c.update()
    return c


def sparse(n, density, dtype=np.uint8, seed=1):
    r = np.random.default_rng(seed)
    flips = (r.random(n) < density) * r.integers(0, np.iinfo(dtype).max, n, dtype=dtype, endpoint=True)
    return np.bitwise_xor.accumulate(flips.astype(dtype))


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16, np.uint32])
@pytest.mark.parametrize("n", [1, 63, 64, 5000, 300_001])
def test_columns_never_lose_a_pulse(tmp_path, dtype, n):
    a = sparse(n, 0.001, dtype)
    c = make(tmp_path, a)
    for k in (0, 1, 5, 6, 7, 11, 12, 13, 18, 19):
        x, y = c.columns(k, 0, TILE)
        for i in {0, len(x) // 2, len(x) - 1}:
            part = a[i << k:(i + 1) << k]
            assert (x[i], y[i]) == (np.bitwise_and.reduce(part), np.bitwise_or.reduce(part)), (k, i)
        assert len(x) == min(TILE, -(-n >> k))


def test_columns_while_growing(tmp_path):
    a = sparse(400_000, 0.01)
    c = Capture.create(tmp_path / "c")
    w = Writer(c.folder, 1, 1000, len(a))
    for i in range(0, len(a), 37_777):
        w.write(a[i:i + 37_777])
        if i % 2:
            c.update()
        n = c.count
        for k in (3, 9, 14):
            x, y = c.columns(k, 0, TILE)
            assert x[-1] == np.bitwise_and.reduce(a[(len(x) - 1) << k:min(n, len(x) << k)])
            assert y[0] == np.bitwise_or.reduce(a[:min(n, 1 << k)])
    w.close()


@pytest.mark.parametrize("density", [0.2, 0.0005, 0.000003])
def test_edges(tmp_path, density):
    a = sparse(2_000_000, density)
    c = make(tmp_path, a)
    rnd = random.Random(3)
    for ch in (0, 7):
        b = a >> ch & 1
        at = np.flatnonzero(b[1:] != b[:-1]) + 1
        for i in [0, len(a) - 1, *[rnd.randrange(len(a)) for _ in range(60)], *at[:20].tolist(), *(at[:20] - 1).tolist()]:
            after, before = at[at > i], at[at <= i]
            assert c.next_edge(ch, i) == (after[0] if len(after) else None)
            assert c.prev_edge(ch, i) == (before[-1] if len(before) else None)


def test_stats(tmp_path):
    a = np.tile(np.array([1, 1, 1, 0], np.uint8), 5000)
    s = make(tmp_path, a, 4000).stats(0, len(a), 2)
    assert s[0]["rising"] == 4999 and s[0]["falling"] == 5000
    assert s[0]["freq"] == pytest.approx(1000) and s[0]["duty"] == pytest.approx(0.75)
    assert s[1] == {"rising": 0, "falling": 0, "freq": None, "duty": 0.0}


# ---------------------------------------------------------------- trigger
def test_trigger_matches_brute_force():
    a = sparse(20_000, 0.02)
    for conds in ({0: "r"}, {1: "f", 2: "1"}, {3: "e", 0: "0"}, {4: "1", 5: "0"}):
        want = None
        for i in range(len(a)):
            ok = True
            for ch, k in conds.items():
                v, p = a[i] >> ch & 1, a[i - 1] >> ch & 1 if i else a[i] >> ch & 1
                ok &= {"0": v == 0, "1": v == 1, "r": v > p, "f": v < p, "e": v != p}[k]
            if ok:
                want = i
                break
        for size in (len(a), 113):
            t, got = Trigger(conds), None
            for i in range(0, len(a), size):
                j = t.find(a[i:i + size])
                if j is not None:
                    got = i + j
                    break
            assert got == want


def test_recorder_keeps_what_came_before(tmp_path):
    a = np.zeros(10_000, np.uint8)
    a[7000:] = 1
    c = Capture.create(tmp_path / "c")
    r = Recorder(c.folder, 1, 1000, 2000, {0: "r"}, 0.25)
    for i in range(0, len(a), 300):
        if not r.feed(a[i:i + 300]):
            break
        if i < 6000:
            assert c.head.state == WAITING
    r.close()
    assert (c.count, c.head.trigger, c.head.state) == (2000, 500, DONE)
    assert (c.reader.samples[:] == a[6500:8500]).all()


def test_stop_before_the_trigger(tmp_path):
    c = Capture.create(tmp_path / "c")
    r = Recorder(c.folder, 1, 1000, 2000, {0: "r"})
    c.head.stop = True
    assert not r.feed(bytes(100))
    r.close()
    assert c.count == 0 and c.head.state == DONE


# ---------------------------------------------------------------- the engine against a literal version of the C code
class Slow:
    def __init__(self, a, nch, initial):
        self.a, self.nch, self.cur, self.old, self.first = a, nch, 0, list(initial), True

    def pins(self, i):
        return [int(self.a[i]) >> c & 1 for c in range(self.nch)]

    def wait(self, conds):
        if not conds:
            conds = [{"skip": 0 if self.first else 1}]
        conds = [conds] if isinstance(conds, dict) else conds
        self.first = False
        left = [c.get("skip") for c in conds]
        while self.cur < len(self.a):
            p, m = self.pins(self.cur), []
            if self.cur == 0:
                self.old = [x if o is None else o for o, x in zip(self.old, p)]
            for j, c in enumerate(conds):
                ok = True
                for k, t in c.items():
                    if k == "skip":
                        if left[j] == 0:
                            continue
                        left[j] -= 1
                        ok = False
                    else:
                        v, o = p[k], self.old[k]
                        ok = {"h": v == 1, "l": v == 0, "r": o < v, "f": o > v, "e": o != v, "n": o == v}[t]
                    if not ok:
                        break
                m.append(ok)
            self.old = p
            if any(m):
                return self.cur, tuple(m), tuple(p)
            self.cur += 1
        return None


def test_engine_is_equivalent_to_sample_by_sample():
    rnd = random.Random(5)
    for n in range(400):
        a = sparse(rnd.choice([40, 400]), rnd.choice([0.5, 0.05]), seed=n) & 7
        ini = {c: v for c in range(3) if (v := rnd.choice([None, 0, 1])) is not None}
        d = srd.Decoder()
        e = srd.Engine(d, srd.ArraySource(a, rnd.choice([7, 64, 1000])), [0, 1, 2], ini)
        slow = Slow(a, 3, [ini.get(c) for c in range(3)])
        while True:
            def cond():
                c = {"skip": rnd.randrange(12)} if rnd.random() < 0.3 else {}
                c.update({ch: rnd.choice("hlrfen") for ch in range(3) if rnd.random() < 0.45})
                return c or {0: "e"}
            conds = rnd.choice([None, cond(), [cond(), cond()], [cond(), cond(), cond()]])
            want = slow.wait(conds)
            try:
                pins = e.wait(conds)
                got = (d.samplenum, d.matched, pins)
            except EOFError:
                got = None
            assert got == want, (n, conds)
            if want is None:
                break


# ---------------------------------------------------------------- files
CH = [(0, "SCL"), (1, "SDA line"), (3, "CS")]


@pytest.mark.parametrize("fmt", ["sr", "bin", "vcd", "csv"])
def test_round_trip(tmp_path, fmt):
    a = sparse(30_000, 0.01) & 0b1011
    a[-1] = a[-2] ^ 1                                      # a change in the last sample
    c = make(tmp_path, a, 2_000_000)
    p = tmp_path / f"x.{fmt}"
    files.save(c, p, fmt, CH, setup={"channels": []})
    d = Capture.create(tmp_path / "back")
    r = files.load(p, p.name, d.folder, {"rate": "2M"} if fmt == "bin" else {})
    got = d.reader.samples[:]
    if fmt in ("vcd", "csv"):                              # there the channels are renumbered
        got = (got & 3) | (got & 4) << 1
        assert r["names"][:1] == ["SCL"]
    if fmt == "sr":
        assert r["names"] == ["SCL", "SDA_line", "D2", "CS"] and r["used"] == [0, 1, 3]
    n = min(len(got), len(a))
    assert abs(len(got) - len(a)) <= (1 if fmt == "vcd" else 0) and d.rate == 2_000_000
    assert (got[:n] == a[:n]).all()


def test_save_a_range_and_every_sample(tmp_path):
    a = sparse(5000, 0.1)
    c = make(tmp_path, a)
    files.save(c, tmp_path / "a.csv", "csv", [(0, "A")], 100, 200, every=True)
    rows = (tmp_path / "a.csv").read_text().splitlines()
    assert len(rows) == 101 and [int(r.split(",")[1]) for r in rows[1:]] == (a[100:200] & 1).tolist()


@pytest.mark.parametrize("name,data", [("a.sr", b"PK nothing"), ("a.sr", b""), ("a.vcd", b"hello"), ("a.csv", b"a,b\n1,x\n"), ("a.csv", b""), ("a.bin", b"123")])
def test_bad_files_are_explained(tmp_path, name, data):
    p = tmp_path / "f"
    p.write_bytes(data)
    c = Capture.create(tmp_path / "c")
    with pytest.raises(files.FileError):
        files.load(p, name, c.folder, {})


def test_sr_with_odd_unit_size(tmp_path):
    p = tmp_path / "x.sr"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("version", "2")
        z.writestr("metadata", "[device 1]\ncapturefile=logic-1\nunitsize=3\ntotal probes=20\nprobe20=X\nsamplerate=1 MHz\n")
        z.writestr("logic-1-1", bytes([1, 2, 8, 3, 4, 0]))
    c = Capture.create(tmp_path / "c")
    files.load(p, "x.sr", c.folder)
    assert c.reader.samples[:].tolist() == [0x080201, 0x000403]


# ---------------------------------------------------------------- demo signals and decoders together
def decode(a, rate, stack):
    srd.install(srd.search_paths())
    out = []
    srd.run(srd.build(stack, srd.ArraySource(a), rate, lambda d, kind, ss, es, data, o: out.append((d.id, data[0], data[1])) if kind == srd.OUTPUT_ANN else None))
    return out


@pytest.mark.parametrize("rate", [4_000_000, 24_000_000])
def test_demo_contents(rate):
    a = demo.pattern(rate)
    uart = decode(a, rate, [{"id": "uart", "channels": {"tx": 0}, "options": {"baudrate": 115200, "format": "ascii"}}])
    assert "".join(t[0] for _, c, t in uart if c == 1).startswith("temp=21.50C ok[0D][0A]temp=21.75C")
    lm = decode(a, rate, [{"id": "i2c", "channels": {"scl": 1, "sda": 2}}, {"id": "lm75"}])
    assert any("21.5" in t[0] for d, _, t in lm if d == "lm75")
    fl = decode(a, rate, [{"id": "spi", "channels": {"cs": 3, "clk": 4, "mosi": 5, "miso": 6}}, {"id": "spiflash", "options": {"format": "ascii"}}])
    assert any("Lizard Logic demo page 0" in t[0] for d, _, t in fl if d == "spiflash")


# ---------------------------------------------------------------- the USB analyzer, against an imitation of it
class FakeUsb:
    """An FX2 that behaves like the real one: without firmware it only accepts memory writes; with it, it disconnects and comes back."""
    TRANSFER_COMPLETED, TRANSFER_TIMED_OUT, TRANSFER_CANCELLED, TRANSFER_NO_DEVICE = 0, 2, 3, 5
    USBError = type("USBError", (Exception,), {})
    USBErrorAccess = type("USBErrorAccess", (USBError,), {})
    USBErrorBusy = type("USBErrorBusy", (USBError,), {})

    def __init__(self, dies_after=None, loaded=False, denied=False, unplugged_at=None):
        self.ram, self.cpu, self.fw, self.away = bytearray(65536), 1, loaded, 0
        self.queue, self.sent, self.cmd, self.dies, self.denied, self.gone = [], 0, None, dies_after, denied, unplugged_at
        self.loads = 0

    def USBContext(self):
        return self

    __enter__ = open = lambda s: s
    __exit__ = close = lambda s, *a: None

    def getDeviceIterator(self, skip_on_error=False):
        if self.away:
            self.away -= 1
            return []
        return [self]

    getBusNumber, getPortNumberList, getDeviceAddress = lambda s: 3, lambda s: [1, 2], lambda s: 200
    getVendorID, getProductID = lambda s: 0x0925, lambda s: 0x3881
    getManufacturer, getProduct = lambda s: "sigrok" if s.fw else None, lambda s: "fx2lafw" if s.fw else None
    setAutoDetachKernelDriver = setConfiguration = claimInterface = releaseInterface = lambda s, x: None

    def __call__(self):
        return self

    def controlWrite(self, kind, req, value, index, data, timeout=0):
        assert kind == 0x40
        if req == 0xa0 and value == 0xe600:
            if self.cpu == 1 and data == b"\0" and any(self.ram):
                self.fw, self.away, self.loads = True, 3, self.loads + 1
            self.cpu = data[0]
        elif req == 0xa0:
            assert self.cpu == 1, "the memory is written with the processor stopped"
            self.ram[value:value + len(data)] = data
        elif req == 0xb1:
            assert self.fw and self.queue, "the transfers have to be waiting before it starts"
            self.cmd = bytes(data)

    def controlRead(self, kind, req, value, index, n, timeout=0):
        assert (kind, req) == (0xc0, 0xb0) and self.fw
        return b"\x01\x03"

    def getTransfer(self):
        usb = self

        class T:
            sub = False

            def setBulk(self, ep, size, callback, timeout):
                assert ep == 0x82 and size % 512 == 0
                self.size, self.cb = size, callback

            def submit(self):
                self.sub = True
                usb.queue.append(self)

            isSubmitted = lambda s: s.sub

            def cancel(self):
                self.cancelled = True
            getStatus, getActualLength, getBuffer = lambda s: s.st, lambda s: s.n, lambda s: s.data
        return T()

    def handleEventsTimeout(self, t):
        for x in list(self.queue[:4]) if self.cmd else []:
            self.queue.remove(x)
            x.sub = False
            if getattr(x, "cancelled", False):
                x.st, x.n, x.data = 3, 0, b""
            elif self.gone is not None and self.sent >= self.gone:
                x.st, x.n, x.data = 5, 0, b""
            elif self.dies is not None and self.sent >= self.dies:
                x.st, x.n, x.data = 2, 0, b""
            else:
                x.data = (np.arange(self.sent, self.sent + x.size) >> 3).astype(np.uint8).tobytes()
                x.st, x.n = 0, x.size
                self.sent += x.size
            x.cb(x)


def fx2_run(tmp_path, monkeypatch, usb, rate=24_000_000, limit=1_000_000, trigger=None):
    monkeypatch.setattr(fx2, "_usb", lambda: usb)
    monkeypatch.setattr(usb, "open", lambda: (_ for _ in ()).throw(usb.USBErrorAccess()) if usb.denied and usb.ram else usb, raising=False)
    c = Capture.create(tmp_path / "c")
    rec = Recorder(c.folder, 1, rate, limit, trigger, 0.1)
    err = ""
    try:
        a = fx2.Analyzer.__new__(fx2.Analyzer)
        a.usb1, a.place, a.ctx, a.h = usb, "3-1.2", usb, None
        a.open()
        a.run(rate, rec)
    except fx2.DeviceError as e:
        err = str(e)
    rec.close(err)
    return c


def test_fx2_loads_firmware_and_samples(tmp_path, monkeypatch):
    usb = FakeUsb()
    c = fx2_run(tmp_path, monkeypatch, usb)
    fw = (fx2.FIRMWARE / "fx2lafw-saleae-logic.fw").read_bytes()
    assert usb.ram[:len(fw)] == fw and usb.loads == 1
    assert usb.cmd == bytes([0x40, 0, 1])                                        # 48 MHz / 2
    assert c.head.state == DONE and c.count == 1_000_000
    assert (c.reader.samples[:] == (np.arange(1_000_000) >> 3).astype(np.uint8)).all()


def test_fx2_with_firmware_and_trigger(tmp_path, monkeypatch):
    usb = FakeUsb(loaded=True)
    c = fx2_run(tmp_path, monkeypatch, usb, trigger={7: "r"}, limit=5000)
    assert usb.loads == 0 and c.count == 5000 and c.head.trigger == 500
    s = c.reader.samples[:]
    assert s[499] >> 7 == 0 and s[500] >> 7 == 1


@pytest.mark.parametrize("usb,text", [(FakeUsb(loaded=True, dies_after=600_000), "stopped sending"), (FakeUsb(loaded=True, unplugged_at=600_000), "unplugged"),
                                      (FakeUsb(denied=True), "udevadm")])
def test_fx2_problems_are_explained(tmp_path, monkeypatch, usb, text):
    c = fx2_run(tmp_path, monkeypatch, usb, limit=5_000_000)
    assert c.head.state == FAILED and text in c.head.message
    assert (c.count > 0) == ("udevadm" not in text)                              # what had arrived is kept


def test_every_rate_has_a_divider():
    for r in fx2.RATES:
        f, h, lo = fx2.start_command(r)
        assert (48e6 if f & 0x40 else 30e6) / ((h << 8 | lo) + 1) == r and h < 6


def test_fx2_scan(monkeypatch):
    monkeypatch.setattr(fx2, "_usb", lambda: FakeUsb())
    (d,) = fx2.scan()
    assert d["id"] == "fx2:3-1.2" and "Saleae" in d["name"]
