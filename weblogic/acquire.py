"""The acquisition process: a device on one side and the capture file on the other.  Being a process of its own, nothing that the server or the
decoders do can delay the USB transfers."""
from __future__ import annotations

import os
import signal

from . import demo, fx2, triggers
from .trigger import Recorder


def main(folder: str, spec: dict) -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)                    # Ctrl-C is for the server, which asks this process to end
    try:
        os.nice(-5)
    except (OSError, AttributeError):                               # only if the system allows it
        pass
    trig = spec.get("trigger") or {}
    trig = triggers.make(trig, spec["rate"]) if "type" in trig else {int(k): v for k, v in trig.items()}
    rec = Recorder(folder, 1, spec["rate"], spec.get("limit") or 0, trig, spec.get("pre", 0))
    error = ""
    try:
        acquire(spec, rec)
    except fx2.DeviceError as e:
        error = str(e)
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
    rec.close(error)


def acquire(spec: dict, rec: Recorder) -> None:
    kind, _, place = spec["device"].partition(":")
    if kind == "demo":
        demo.run(spec["rate"], rec)
    elif kind == "fx2":
        a = fx2.Analyzer(place)
        try:
            a.open()
            a.run(spec["rate"], rec)
        finally:
            a.close()
    else:
        raise fx2.DeviceError("Choose an analyzer first.")
