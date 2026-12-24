"""A tab: its capture, its channels, its decoders and the settings of the next capture."""
from __future__ import annotations

import json
import multiprocessing as mp
import shutil
import time
import uuid
from pathlib import Path

from . import acquire, files, triggers
from .capture import DONE, FAILED, Capture
from .decode import Decode

_ctx = mp.get_context("spawn")
COLORS = ["#c08a5a", "#ff6b6b", "#ffb84d", "#f2e35c", "#3ddc97", "#4cc2ff", "#c792ea", "#b8c1cf"]       # order of the wires: brown, red, orange...


class Problem(Exception):
    """Something to tell the user."""


def channel(i: int, name: str | None = None, on: bool = True) -> dict:
    return {"i": i, "name": name or f"D{i}", "color": COLORS[i % 8], "on": on, "trig": ""}


class Session:
    def __init__(self, base: Path, sid: str | None = None) -> None:
        self.id = sid or uuid.uuid4().hex[:8]
        self.folder = base / self.id
        self.folder.mkdir(parents=True, exist_ok=True)
        self.name = "Capture"
        self.channels = [channel(i) for i in range(8)]
        self.setup = {"device": "", "rate": 4_000_000, "limit": 4_000_000, "pre": 0.1, "loop": False, "trigger": None}
        self.decoders: list[dict] = []                               # {"id", "stack": [...], "hidden": ["0.1", ...]}
        self.ui: dict = {}                                           # what only the page understands: order, heights, cursors, markers
        self.cap: Capture | None = None
        self.runs: dict[str, Decode] = {}
        self.proc = None
        self.started = 0.0
        self.saved = True
        self.busy = ""
        self.mcp = False                                             # made by an assistant (mcp/tools.py)

    # ---- persistence
    def to_dict(self) -> dict:
        return {"name": self.name, "channels": self.channels, "setup": self.setup, "decoders": self.decoders, "ui": self.ui, "started": self.started,
                "saved": self.saved, "mcp": self.mcp, "cap": self.cap.folder.name if self.cap else None}

    def store(self) -> None:
        p = self.folder / "session.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_dict()))
        tmp.replace(p)

    @classmethod
    def restore(cls, folder: Path, catalogue: dict) -> "Session":
        d = json.loads((folder / "session.json").read_text())
        s = cls(folder.parent, folder.name)
        s.name, s.channels, s.ui, s.started, s.saved = d["name"], d["channels"], d["ui"], d["started"], d["saved"]
        s.setup.update(d["setup"])
        s.mcp = bool(d.get("mcp"))
        s.decoders = [x for x in d["decoders"] if all(y["id"] in catalogue for y in x["stack"])]
        if d["cap"] and (folder / d["cap"] / "head.bin").exists():
            c = Capture(folder / d["cap"])
            if c.head.state in (DONE, FAILED) and c.count:
                s.cap = c
        for p in folder.glob("cap-*"):                               # captures that were replaced or did not finish
            if s.cap is None or p != s.cap.folder:
                shutil.rmtree(p, ignore_errors=True)
        return s

    # ---- capture
    @property
    def running(self) -> bool:
        return self.proc is not None

    def _new_capture(self) -> Capture:
        self.stop_decoders()
        old, self.cap = self.cap, None
        if old:
            old.delete()
        self.cap = Capture.create(self.folder / f"cap-{uuid.uuid4().hex[:8]}")
        return self.cap

    def start(self, device: dict, catalogue: dict) -> None:
        if self.running or self.busy:
            raise Problem("This tab is already capturing.")
        if device["problem"]:
            raise Problem(device["problem"])
        if self.setup["rate"] not in device["rates"]:
            raise Problem("This analyzer does not have that sample rate.")
        if len(self.channels) != device["channels"]:                 # the tab had a file with another number of channels
            self.channels = [channel(i) for i in range(device["channels"])]
            self.decoders = []
        trig = self.setup.get("trigger")
        if trig:
            try:
                trig = triggers.clean(trig, len(self.channels))      # the channels may be others now
            except ValueError as e:
                raise Problem(f"Trigger: {e}") from None
            if why := triggers.check_rate(trig, self.setup["rate"]):
                raise Problem(why)
        else:
            trig = {c["i"]: c["trig"] for c in self.channels if c["trig"] and c["on"]}
        cap = self._new_capture()
        spec = {**self.setup, "device": device["id"], "trigger": trig}
        self.proc = _ctx.Process(target=acquire.main, args=(str(cap.folder), spec), daemon=True)
        self.proc.start()
        self.started, self.saved = time.time(), False
        self.start_decoders(catalogue)

    def stop(self) -> None:
        self.setup["loop"] = False
        if self.cap and self.running:
            self.cap.head.stop = True

    def poll(self) -> bool:
        """Called often by the server; True when a capture has just ended."""
        if self.cap:
            self.cap.update()
        if self.proc is None or self.proc.is_alive():
            return False
        self.proc.join()
        self.proc = None
        if not self.cap.head.over:                                   # the process died without a word
            self.cap.head.message = "The capture process ended unexpectedly."
            self.cap.head.state = FAILED
        self.cap.update()
        self.store()
        return True

    # ---- files
    def load(self, path: Path, name: str, opts: dict, catalogue: dict) -> None:
        cap = self._new_capture()
        try:
            r = files.load(path, name, cap.folder, opts)
        except Exception:
            self.cap = None
            cap.delete()
            raise
        used = r.get("used")
        self.channels = [channel(i, n, used is None or i in used) for i, n in enumerate(r["names"])]
        self.name, self.decoders, self.ui, self.started = Path(name).stem, [], {}, time.time()
        if s := r["setup"]:
            for c, d in zip(self.channels, s.get("channels", [])):
                c.update({k: str(d[k]) for k in ("name", "color") if k in d}, on=bool(d.get("on", True)))
            self.ui = s.get("ui") if isinstance(s.get("ui"), dict) else {}
            for d in s.get("decoders", []):
                try:
                    self.decoders.append(self.check(d, catalogue))
                except Problem:
                    pass
        self.saved = True
        cap.update()
        self.start_decoders(catalogue)
        self.store()

    # ---- decoders
    def check(self, d: dict, cat: dict) -> dict:
        """A decoder stack as it came from the page, with only what is valid."""
        out = []
        for i, s in enumerate(d.get("stack") or []):
            info = cat.get(s.get("id"))
            if not info:
                raise Problem(f"Unknown decoder: {s.get('id')}")
            if i and not set(info["inputs"]) & set(cat[out[-1]["id"]]["outputs"]):
                raise Problem(f"{info['name']} cannot be placed on {cat[out[-1]['id']]['name']}.")
            if not i and "logic" not in info["inputs"]:
                raise Problem(f"{info['name']} needs another decoder below it ({', '.join(info['inputs'])}).")
            ids = {c["id"] for c in info["channels"]}
            n = len(self.channels)
            out.append({"id": info["id"], "options": {o["id"]: s["options"][o["id"]] for o in info["options"] if o["id"] in (s.get("options") or {})},
                        "channels": {k: int(v) for k, v in (s.get("channels") or {}).items() if k in ids and v is not None and 0 <= int(v) < n},
                        "initial": {k: int(v) for k, v in (s.get("initial") or {}).items() if k in ids and v in (0, 1)}})
        if not out:
            raise Problem("Empty decoder.")
        return {"id": d.get("id") or uuid.uuid4().hex[:6], "stack": out, "hidden": [str(x) for x in d.get("hidden") or []]}

    def start_decoder(self, d: dict, cat: dict) -> None:
        if old := self.runs.pop(d["id"], None):
            old.stop()
        if self.cap:
            self.runs[d["id"]] = Decode(self.cap.folder, d["stack"], cat)

    def start_decoders(self, cat: dict) -> None:
        for d in self.decoders:
            self.start_decoder(d, cat)

    def stop_decoders(self) -> None:
        for r in self.runs.values():
            r.stop()
        self.runs = {}

    def close(self, delete: bool) -> None:
        if self.proc:
            if self.cap:
                self.cap.head.stop = True
            self.proc.join(3)
            if self.proc.is_alive():
                self.proc.terminate()
            self.proc = None
        self.stop_decoders()
        if delete:
            shutil.rmtree(self.folder, ignore_errors=True)
        else:
            self.store()

    def trigger_text(self) -> str:
        """What the capture waits for."""
        if t := self.setup.get("trigger"):
            return triggers.describe(t, [c["name"] for c in self.channels])
        kinds = {"r": "rising edge", "f": "falling edge", "e": "any edge", "1": "high", "0": "low"}
        return ", ".join(f"{c['name']}: {kinds[c['trig']]}" for c in self.channels if c["trig"] and c["on"])

    # ---- for the page
    def state(self) -> dict:
        c = self.cap
        return {"id": self.id, "name": self.name, "channels": self.channels, "setup": self.setup, "ui": self.ui, "saved": self.saved, "started": self.started,
                "running": self.running, "busy": self.busy, "waits": self.trigger_text(), "mcp": self.mcp,
                "decoders": [{**d, "run": self.runs[d["id"]].status() if d["id"] in self.runs else None} for d in self.decoders],
                "cap": {"id": c.folder.name, "count": c.count, "rate": c.rate, "state": c.state, "trigger": c.head.trigger, "seen": c.head.seen, "unit": c.unitsize,
                        "message": c.head.message} if c else None}
