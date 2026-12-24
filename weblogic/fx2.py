"""Logic analyzers based on the Cypress FX2: Saleae Logic (the original one, 8 channels) and its many clones.

They have no memory of their own: on every connection a firmware is loaded (fx2lafw, of the sigrok project) that sends the samples through USB as
they are taken.  Up to 24 MS/s; the computer has to keep up, so 32 transfers are always queued and the disk is written by another thread.
Protocol taken from libsigrok (src/hardware/fx2lafw and src/ezusb.c).
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
from pathlib import Path

RATES = [20_000, 25_000, 50_000, 100_000, 200_000, 250_000, 500_000, 1_000_000, 2_000_000, 3_000_000, 4_000_000, 6_000_000, 8_000_000,
         12_000_000, 16_000_000, 24_000_000]
MODELS = {(0x0925, 0x3881): ("Saleae Logic (or compatible)", "saleae-logic"), (0x04b4, 0x8613): ("Cypress FX2", "cypress-fx2"),
          (0x1d50, 0x608c): ("sigrok FX2 LA (8 channels)", "sigrok-fx2-8ch"), (0x1d50, 0x608d): ("sigrok FX2 LA (16 channels)", "sigrok-fx2-16ch")}
UNSUPPORTED = {(0x21a9, 0x1001): "Saleae Logic16", (0x21a9, 0x1003): "Saleae Logic 4", (0x21a9, 0x1004): "Saleae Logic 8",
               (0x21a9, 0x1005): "Saleae Logic Pro 8", (0x21a9, 0x1006): "Saleae Logic Pro 16"}
FIRMWARE = Path(__file__).parent / "firmware"
VENDOR_OUT, VENDOR_IN = 0x40, 0xc0
CMD_VERSION, CMD_START, CMD_FX2_RAM = 0xb0, 0xb1, 0xa0
CPUCS = 0xe600
EP_IN = 0x82
QUEUED = 32
RULES = "sudo cp {} /etc/udev/rules.d/ && sudo udevadm control --reload && sudo udevadm trigger"


class DeviceError(Exception):
    pass


def _usb():
    try:
        import usb1
    except ImportError as e:
        raise DeviceError(f"the Python package libusb1 is missing ({e})") from None
    return usb1


def _place(dev) -> str:
    return f"{dev.getBusNumber()}-{'.'.join(map(str, dev.getPortNumberList()))}"


def permission_hint() -> str:
    rules = Path(__file__).parent / "firmware" / "60-web-logic.rules"
    return "No permission to use the USB device. Run this once and plug the analyzer in again: " + RULES.format(rules)


def scan() -> list[dict]:
    """Analyzers that are plugged in; it only looks at the list of the system, without opening them."""
    out = []
    try:
        usb1 = _usb()
        with usb1.USBContext() as ctx:
            for d in ctx.getDeviceIterator(skip_on_error=True):
                key = (d.getVendorID(), d.getProductID())
                if key in MODELS:
                    node = f"/dev/bus/usb/{d.getBusNumber():03d}/{d.getDeviceAddress():03d}"
                    bad = sys.platform == "linux" and os.path.exists(node) and not os.access(node, os.R_OK | os.W_OK)
                    out.append({"id": "fx2:" + _place(d), "name": MODELS[key][0], "channels": 8, "rates": RATES, "problem": permission_hint() if bad else ""})
                elif key in UNSUPPORTED:
                    out.append({"id": "none:" + _place(d), "name": UNSUPPORTED[key], "channels": 8, "rates": [],
                                "problem": f"{UNSUPPORTED[key]} uses a closed protocol that is not implemented here: only the original 8-channel Saleae Logic and compatible ones work."})
    except Exception as e:                                          # no USB in this computer or container
        if not isinstance(e, DeviceError) and "usb" not in type(e).__module__:
            raise
    return out


def start_command(rate: int) -> bytes:
    """Clock source and divider for a rate (8 bits per sample)."""
    for flag, clock in ((0x40, 48_000_000), (0x00, 30_000_000)):
        if rate > 0 and clock % rate == 0 and clock // rate - 1 <= 6 * 256:
            delay = clock // rate - 1
            return bytes([flag, delay >> 8, delay & 0xff])
    raise DeviceError(f"this analyzer cannot sample at {rate} Hz")


class Analyzer:
    def __init__(self, place: str) -> None:
        self.usb1 = _usb()
        self.place = place
        self.ctx = self.usb1.USBContext()
        self.ctx.open()
        self.h = None

    def _find(self):
        for d in self.ctx.getDeviceIterator(skip_on_error=True):
            if _place(d) == self.place and (d.getVendorID(), d.getProductID()) in MODELS:
                return d
        return None

    def _open(self, d):
        try:
            h = d.open()
        except self.usb1.USBErrorAccess:
            raise DeviceError(permission_hint()) from None
        if sys.platform == "linux":
            h.setAutoDetachKernelDriver(True)
        return h

    def _ready(self, h) -> bool:
        try:
            return h.getManufacturer() == "sigrok" and h.getProduct() == "fx2lafw"
        except self.usb1.USBError:
            return False

    def open(self) -> None:
        d = self._find()
        if d is None:
            raise DeviceError("The analyzer is not connected.")
        self.h = self._open(d)
        if not self._ready(self.h):
            self._load(d)
        major, minor = self.h.controlRead(VENDOR_IN, CMD_VERSION, 0, 0, 2, 500)
        if major != 1:
            raise DeviceError(f"unknown firmware version {major}.{minor}: unplug the analyzer and plug it in again")
        try:
            self.h.claimInterface(0)
        except self.usb1.USBErrorBusy:
            raise DeviceError("Another program is using the analyzer (PulseView, Logic...).") from None

    def _load(self, d) -> None:
        data = (FIRMWARE / f"fx2lafw-{MODELS[d.getVendorID(), d.getProductID()][1]}.fw").read_bytes()
        try:
            self.h.setConfiguration(1)
            self.h.controlWrite(VENDOR_OUT, CMD_FX2_RAM, CPUCS, 0, b"\x01", 500)          # stop the processor
            for i in range(0, len(data), 4096):
                self.h.controlWrite(VENDOR_OUT, CMD_FX2_RAM, i, 0, data[i:i + 4096], 500)
            self.h.controlWrite(VENDOR_OUT, CMD_FX2_RAM, CPUCS, 0, b"\x00", 500)          # and run what was loaded
        except self.usb1.USBErrorBusy:
            raise DeviceError("Another program is using the analyzer (PulseView, Logic...).") from None
        finally:
            self.h.close()
            self.h = None
        end = time.monotonic() + 5                                 # it disconnects and comes back as another device
        time.sleep(0.3)
        while time.monotonic() < end:
            d = self._find()
            if d is not None:
                try:
                    h = self._open(d)
                    if self._ready(h):
                        self.h = h
                        return
                    h.close()
                except (self.usb1.USBError, DeviceError):          # the system is still setting its permissions
                    pass
            time.sleep(0.1)
        raise DeviceError("The analyzer did not come back after loading its firmware. Unplug it, plug it in again and retry.")

    def run(self, rate: int, rec) -> None:
        """Sample until the recorder has enough."""
        usb1 = self.usb1
        cmd = start_command(rate)
        ms = max(1, rate // 1000)
        size = (10 * ms + 511) // 512 * 512                         # 10 ms each
        n = max(2, min(QUEUED, 500 * ms // size))
        timeout = size * n // ms * 5 // 4 + 100
        q: queue.SimpleQueue = queue.SimpleQueue()
        st = {"live": 0, "empty": 0, "end": False, "error": ""}

        def store() -> None:
            try:
                full = False
                while (b := q.get()) is not None:                   # what arrived before an error is kept
                    if not full and not rec.feed(b):
                        full = st["end"] = True
            except Exception as e:
                st["error"], st["end"] = f"The capture could not be written: {e}", True

        def done(t) -> None:
            s = t.getStatus()
            if not st["end"]:
                k = t.getActualLength()
                if s == usb1.TRANSFER_NO_DEVICE:
                    st["error"], st["end"] = "The analyzer was unplugged.", True
                elif k and s in (usb1.TRANSFER_COMPLETED, usb1.TRANSFER_TIMED_OUT):
                    st["empty"] = 0
                    q.put(bytes(t.getBuffer()[:k]))
                else:
                    st["empty"] += 1
                    if st["empty"] > 2 * n:
                        st["error"], st["end"] = ("The analyzer stopped sending: at this rate the USB port or the computer does not keep up. "
                                                  "Use a lower rate, or connect it straight to the computer without a hub."), True
            if not st["end"]:
                try:
                    t.submit()
                    return
                except usb1.USBError as e:
                    st["error"], st["end"] = f"USB error: {e}", True
            st["live"] -= 1

        th = threading.Thread(target=store, daemon=True)
        th.start()
        transfers = []
        try:
            for _ in range(n):
                t = self.h.getTransfer()
                t.setBulk(EP_IN, size, callback=done, timeout=timeout)
                t.submit()
                st["live"] += 1
                transfers.append(t)
            self.h.controlWrite(VENDOR_OUT, CMD_START, 0, 0, cmd, 500)
            while st["live"] and not st["end"]:
                self.ctx.handleEventsTimeout(0.05)
                if rec.stopped:
                    st["end"] = True
        finally:
            st["end_wait"] = time.monotonic() + 2
            st["end"] = True
            for t in transfers:
                if t.isSubmitted():
                    try:
                        t.cancel()
                    except usb1.USBError:
                        pass
            while st["live"] > 0 and time.monotonic() < st["end_wait"]:
                self.ctx.handleEventsTimeout(0.05)
            q.put(None)
            th.join()
        if st["error"]:
            raise DeviceError(st["error"])

    def close(self) -> None:
        if self.h is not None:
            try:
                self.h.releaseInterface(0)
            except self.usb1.USBError:
                pass
            self.h.close()
        self.ctx.close()
