"""What each tool does.  An assistant uses the same tabs and commands as the page, so the user sees everything that happens."""
from __future__ import annotations

import asyncio
import collections
import contextvars
import re
import time

import numpy as np

from .protocol import ToolError, text

MINE = "Assistant"
_progress: contextvars.ContextVar = contextvars.ContextVar("progress")       # of the call that is running: there may be several at once


def known(x: float) -> float:
    return float(f"{x:.9g}")


class Toolbox:
    def __init__(self, app) -> None:
        self.app = app
        self.log: collections.deque = collections.deque(maxlen=30)
        self.last = ""                                              # the last tab that was used

    async def call(self, name: str, args: dict, progress, base: str) -> list[dict]:
        from ..files import FileError
        from ..fx2 import DeviceError
        from ..session import Problem
        entry = {"t": time.time(), "tool": name, "ok": None}
        self.log.append(entry)
        _progress.set(progress)
        try:
            r = await getattr(self, "t_" + name)(**args)
            entry["ok"] = True
            return [text({**r, "page": base + "/"} if name in ("status", "capture") else r)]
        except (Problem, FileError, DeviceError) as e:
            entry["ok"] = False
            raise ToolError(str(e)) from None
        except (ValueError, KeyError, TypeError, IndexError) as e:
            entry["ok"] = False
            raise ToolError(f"wrong arguments: {e}") from None
        except (ToolError, asyncio.CancelledError):
            entry["ok"] = False
            raise

    # ---------------------------------------------------------------- helpers
    def tab(self, tab: str | None = None, need: bool = True):
        ss = self.app.sessions
        if tab is None:
            s = ss.get(self.last) or next((s for s in reversed(ss.values()) if s.mcp), None) or (next(iter(ss.values())) if len(ss) == 1 else None)
            if not s:
                raise ToolError("Say which tab: " + ", ".join(s.name for s in ss.values()))
        else:
            s = ss.get(tab) or next((s for s in reversed(ss.values()) if s.name == tab and s.mcp), None) or next((s for s in reversed(ss.values()) if s.name == tab), None)
            if not s:
                raise ToolError(f"There is no tab {tab!r}. There are: " + ", ".join(s.name for s in ss.values()))
        if need and not (s.cap and s.cap.count):
            raise ToolError(f"The tab {s.name!r} has no samples" + (": it is still waiting for the trigger." if s.running else ": capture first."))
        self.last = s.id
        return s

    @staticmethod
    def when(s, sample: float) -> float:
        return known((sample - (s.cap.head.trigger or 0)) / (s.cap.rate or 1))

    @staticmethod
    def span(s, a: float | None, b: float | None) -> tuple[int, int]:
        z, r, n = s.cap.head.trigger or 0, s.cap.rate or 1, s.cap.count
        x = 0 if a is None else max(0, min(n, round(z + a * r)))
        y = n if b is None else max(0, min(n, round(z + b * r)))
        if y <= x:
            raise ToolError(f"Nothing was captured there: the capture goes from {-z / r:.6g} to {(n - z) / r:.6g} s.")
        return x, y

    async def until(self, done, timeout: float, note) -> bool:
        t0 = time.monotonic()
        while not done():
            t = time.monotonic() - t0
            if t >= timeout:
                return False
            _progress.get()(round(t, 1), timeout, note())
            await asyncio.sleep(0.05)
        return True

    def decoder(self, s, which: str | None):
        if not s.decoders:
            raise ToolError("This tab has no decoders: use decode.")
        d = s.decoders[-1] if which is None else next((d for d in s.decoders if d["id"] == which), None)
        if not d:
            raise ToolError(f"There is no decoder {which!r}. There are: " + ", ".join(f"{d['id']} ({self.title(d)})" for d in s.decoders))
        if d["id"] not in s.runs:
            raise ToolError("There is nothing decoded yet.")
        return d, s.runs[d["id"]]

    def title(self, d: dict) -> str:
        return " > ".join(self.app.catalogue[x["id"]]["name"] for x in d["stack"])

    def rows(self, d: dict, run) -> dict[str, str]:
        cat = self.app.catalogue
        return {k: f"{cat[d['stack'][int(k.split('.')[0])]['id']]['name']}: {cat[d['stack'][int(k.split('.')[0])]['id']]['rows'][int(k.split('.')[1])]['name']}" for k in sorted(run.status()["counts"])}

    def useful(self, d: dict, run, also: str = "") -> list[tuple[int, int]]:
        """The rows of the last level that found something, without those of the bits (and those that match `also`)."""
        rows = self.rows(d, run)
        good = [k for k, n in rows.items() if not re.search(rf"\b(bits?{also})\b", n.split(": ")[1], re.I)] or list(rows)
        top = max((int(k.split(".")[0]) for k in good), default=0)
        return [tuple(map(int, k.split("."))) for k in good if int(k.split(".")[0]) == top]

    def _items(self, s, d, run, rows, contains="", offset=0, limit=20, span=None) -> dict:
        t = run.table(rows, contains, offset, limit, None, span, self.app.noise(d))
        out = {"total": t["total"], "items": [[self.when(s, a), self.when(s, b), f"{i}.{r}", x if len(x) < 600 else x[:600] + "…"] for a, b, i, r, _, x in t["items"]]}
        if t["total"] > offset + len(t["items"]):
            out["next_offset"] = offset + len(t["items"])
        return out

    def found(self, s, d, limit: int = 20) -> dict:
        run = s.runs.get(d["id"])
        out = {"id": d["id"], "decoder": self.title(d)}
        if not run:
            return out
        if not run.done:
            out["decoding"] = f"{100 * run.pos / max(1, s.cap.count):.0f} %"
        if run.error:
            out["problem"] = run.error
        out["rows"] = {k: f"{n} ({run.status()['counts'][k]})" for k, n in self.rows(d, run).items()}
        if run.bins:
            out["bytes"] = {self.app.catalogue[d["stack"][k[0]]["id"]]["binary"][k[1]]["id"]: len(v[0]) for k, v in run.bins.items()}
        if out["rows"]:
            out |= self._items(s, d, run, self.useful(d, run), limit=limit)
            out["columns"] = "start s, end s, row, text"
        elif run.done and not run.error:
            out["hint"] = "It found nothing: check the channels, the options and the sample rate, or try detect."
        return out

    async def activity(self, s, a: int, b: int) -> list[dict]:
        n = min(b, a + 400_000_000)
        st = await asyncio.to_thread(s.cap.stats, a, n, len(s.channels))
        out = []
        for c, x in zip(s.channels, st):
            if c["on"]:
                e = x["rising"] + x["falling"]
                out.append({"ch": c["i"], "name": c["name"], "edges": e, **({"high_part": round(x["duty"], 4), "average_hz": x["freq"] and float(f"{x['freq']:.6g}")} if e else {"always": "high" if x["duty"] else "low"})})
        return out

    # ---------------------------------------------------------------- tools
    async def t_status(self) -> dict:
        a = self.app
        await a.scan()
        busy = {s.setup["device"]: s.name for s in a.sessions.values() if s.running}
        return {"analyzers": [{"id": d["id"], "name": d["name"], "rates_hz": d["rates"], **({"problem": d["problem"]} if d["problem"] else {}), **({"used_by_tab": busy[d["id"]]} if d["id"] in busy else {})} for d in a.devices],
                "tabs": [{"id": s.id, "name": s.name, "yours": s.mcp, "state": self.state(s), "names": {c["i"]: c["name"] for c in s.channels if c["on"]},
                          **({"rate_hz": s.cap.rate, "from_s": self.when(s, 0), "to_s": self.when(s, s.cap.count)} if s.cap and s.cap.count else {}),
                          "decoders": [{"id": d["id"], "decoder": self.title(d)} for d in s.decoders]} for s in a.sessions.values()],
                **({} if any(d["id"] != "demo" for d in a.devices) else {"hint": "No analyzer is connected. The device demo only gives invented signals."})}

    @staticmethod
    def state(s) -> str:
        return ("waiting for the trigger" if s.cap and s.cap.state == "waiting" else "capturing") if s.running else s.cap.state if s.cap else "empty"

    async def t_capture(self, rate_hz=4_000_000, duration_s=None, trigger=None, before=0.1, names=None, decoders=None, device=None, tab=MINE) -> dict:
        a = self.app
        await a.scan()
        real = [d for d in a.devices if d["id"] != "demo"]
        d = next((d for d in a.devices if d["id"] == device), None) if device else next((d for d in real if not d["problem"]), None) or next(iter(real), None)
        if not d:
            raise ToolError("No analyzer is connected. Ask the user to plug it in (or use device \"demo\", which gives invented signals, only to try the tools)." if not device else f"There is no analyzer {device!r}.")
        if d["problem"]:
            raise ToolError(d["problem"])
        if rate_hz not in d["rates"]:
            raise ToolError("rate_hz must be one of " + ", ".join(map(str, d["rates"])))
        busy = next((s for s in a.sessions.values() if s.running and s.setup["device"] == d["id"] and d["id"] != "demo"), None)
        s = a.sessions.get(tab) or next((s for s in reversed(a.sessions.values()) if s.name == tab and s.mcp), None)
        if s and not s.mcp:
            raise ToolError("That tab belongs to the user. Use a name of your own.")
        if busy:
            raise ToolError(f"The analyzer is being used by the tab {busy.name!r}" + (": stop it first." if busy.mcp else ", of the user. Ask them before going on."))
        if s and s.running:
            raise ToolError("That tab is already capturing: stop it first.")
        if s and s.cap and s.cap.count and len(s.channels) != d["channels"]:
            raise ToolError("That tab has a file with other channels. Use another name.")
        new = s is None
        if new:
            s = a._new()
            s.name, s.mcp = tab, True
        try:
            await self._setup(s, d, rate_hz, duration_s, trigger, before, names, decoders)
            await a.command({"op": "run", "sid": s.id})
        except Exception:
            if new:
                await a.command({"op": "close", "sid": s.id})
            raise
        self.last = s.id
        h = s.cap.head
        if not await self.until(lambda: h.over or h.seen > 0 or h.count > 0 or not s.running, 15, lambda: "preparing the analyzer"):
            raise ToolError("The analyzer does not send samples. Ask the user to unplug it and plug it in again.")
        if s.cap.state == "failed":
            raise ToolError(h.message)
        return {"tab": s.name, "state": self.state(s), "rate_hz": rate_hz, "length_s": duration_s or "until stop", **({"waits_for": s.trigger_text()} if s.trigger_text() else {}),
                "next": "Make the device act now, and then call " + ("capture_result." if duration_s else "stop, and capture_result."), **({"warning": "These signals are invented (demo)."} if d["id"] == "demo" else {})}

    async def _setup(self, s, d, rate, duration, trigger, before, names, decoders) -> None:
        a, pins = self.app, {}
        for c in s.channels:
            c["trig"] = ""
            c["on"] = True
        if trigger and trigger["type"] == "pins":
            pins = {int(k): str(v) for k, v in (trigger.get("levels") or {}).items()}
            if not pins or any(v not in "10rfe" or not v for v in pins.values()) or any(not 0 <= k < len(s.channels) for k in pins):
                raise ToolError('levels must be like {"3": "f"}, with r, f, e, 1 or 0')
            trigger = None
        await a.command({"op": "setup", "sid": s.id, "setup": {"device": d["id"], "rate": rate, "limit": max(1, round(duration * rate)) if duration else 0, "pre": before, "trigger": trigger}})
        for k, v in (names or {}).items():
            await a.command({"op": "channel", "sid": s.id, "i": int(k), "name": str(v)})
        for k, v in pins.items():
            await a.command({"op": "channel", "sid": s.id, "i": k, "trig": v})
        if decoders is not None:
            checked = [s.check({"stack": x}, a.catalogue) for x in decoders]
            for x in checked:
                self.complete(x)
            await asyncio.to_thread(s.stop_decoders)
            s.decoders = checked

    def complete(self, d: dict) -> None:
        info = self.app.catalogue[d["stack"][0]["id"]]
        lost = [c["id"] for c in info["channels"] if c["required"] and c["id"] not in d["stack"][0]["channels"]]
        if lost or info["channels"] and not d["stack"][0]["channels"]:
            raise ToolError(f"{info['id']} needs channels: {{" + ", ".join(f'"{c}": number' for c in lost or [c["id"] for c in info["channels"]]) + "}")

    async def t_capture_result(self, tab=None, timeout_s=30) -> dict:
        s = self.tab(tab, need=False)
        if not s.cap:
            raise ToolError("Nothing has been captured in this tab.")
        ready = await self.until(lambda: not s.running and all(r.done for r in s.runs.values()), timeout_s, lambda: self.state(s))
        c = s.cap
        out = {"tab": s.name, "state": self.state(s), "rate_hz": c.rate}
        if s.running and c.state == "waiting":
            return {**out, "waits_for": s.trigger_text(), "watched_s": round(c.head.seen / (c.rate or 1), 2), "hint": "It has not happened yet. Is the condition right, and did the device act? Call again to go on waiting, or stop."}
        if s.setup["device"] == "demo":
            out["warning"] = "These signals are invented (demo)."
        if c.head.message:
            out["message"] = c.head.message
        if not c.count:
            return {**out, "hint": "It was stopped before the trigger: there are no samples."}
        out |= {"from_s": self.when(s, 0), "to_s": self.when(s, c.count), "triggered": c.head.trigger is not None}
        if not ready:
            out["hint"] = "Not finished yet: call again" + (", or stop." if s.running else ".")
        out["channels"] = await self.activity(s, 0, c.count)
        out["decoders"] = [self.found(s, d) for d in s.decoders]
        if not any(x["edges"] for x in out["channels"]):
            out["hint"] = "No channel changed. Check the wires, the ground and whether the device did anything."
        return out

    async def t_stop(self, tab=None) -> dict:
        s = self.tab(tab, need=False)
        if not s.mcp and s.running:
            raise ToolError("The user is capturing in that tab: ask them to stop it.")
        s.stop()
        await self.until(lambda: not s.running, 10, lambda: "stopping")
        await self.app.publish()
        return {"tab": s.name, "state": self.state(s), "samples": s.cap.count if s.cap else 0}

    async def t_detect(self, tab=None, from_s=None, to_s=None, add=False) -> dict:
        s = self.tab(tab)
        r = await self.app.detect(s, *self.span(s, from_s, to_s))
        names = {c["i"]: c["name"] for c in s.channels}
        out = {"tab": s.name, "found": [{"protocol": f["name"], "confidence": f["conf"], "channels": f["channels"], "why": f["why"], **({"data": f["preview"]} if f["preview"] else {}),
                                         **({"note": f["note"]} if f.get("note") else {}), "stack": f["stack"]} for f in r["found"]],
               "not_recognized": [{"ch": u["ch"], "name": names[u["ch"]], "edges": u["edges"], "shortest_pulse_s": u["shortest"] and known(u["shortest"] / s.cap.rate)} for u in r["unknown"]], "without_activity": r["quiet"], "notes": r["notes"]}
        if add:
            out["added"] = []
            for f in r["found"]:
                if f["conf"] >= 0.7 and not any(d["stack"][0]["id"] == f["stack"][0]["id"] and d["stack"][0]["channels"] == f["stack"][0]["channels"] for d in s.decoders):
                    x = await self.app.command({"op": "decoder", "sid": s.id, "decoder": {"stack": f["stack"]}})
                    out["added"].append({"id": x["id"], "decoder": f["name"]})
        return out

    async def t_decode(self, stack, tab=None, timeout_s=30) -> dict:
        s = self.tab(tab)
        d = s.check({"stack": stack}, self.app.catalogue)
        self.complete(d)
        same = next((x for x in s.decoders if x["stack"] == d["stack"]), None)
        i = same["id"] if same else (await self.app.command({"op": "decoder", "sid": s.id, "decoder": d}))["id"]
        d, run = self.decoder(s, i)
        await self.until(lambda: run.done, timeout_s, lambda: "decoding")
        return {"tab": s.name, **self.found(s, d, 50)}

    async def t_decoded(self, tab=None, decoder=None, contains="", rows=None, from_s=None, to_s=None, offset=0, limit=100) -> dict:
        s = self.tab(tab)
        d, run = self.decoder(s, decoder)
        have = self.rows(d, run)
        if rows is not None and (bad := [r for r in rows if r not in have]):
            raise ToolError(f"There is no row {bad[0]!r}. There are: " + ", ".join(f"{k} ({v})" for k, v in have.items()))
        pick = [tuple(map(int, r.split("."))) for r in rows] if rows is not None else [tuple(map(int, k.split("."))) for k, n in have.items() if not re.search(r"\bbits?\b", n.split(": ")[1], re.I)] or None
        r = await asyncio.to_thread(self._items, s, d, run, pick, contains, offset, limit, None if from_s is None and to_s is None else self.span(s, from_s, to_s))
        return {"tab": s.name, "decoder": self.title(d), "rows": have, "columns": "start s, end s, row, text", **({"decoding": True} if not run.done else {}), **({"problem": run.error} if run.error else {}), **r}

    async def t_bytes(self, tab=None, decoder=None, stream=None, offset=0, length=512) -> dict:
        s = self.tab(tab)
        d, run = self.decoder(s, decoder)
        have = {self.app.catalogue[d["stack"][k[0]]["id"]]["binary"][k[1]]["id"]: k for k in run.bins}
        if not have:
            raise ToolError("This decoder did not extract bytes; see decoded.")
        if stream is None:
            stream = next(iter(have))
        if stream not in have:
            raise ToolError(f"There is no {stream!r}. There are: " + ", ".join(have))
        data = run.bins[have[stream]][0]
        b = bytes(data[offset:offset + length])
        at = run.position_of_byte(have[stream], offset)
        return {"tab": s.name, "stream": stream, "others": [x for x in have if x != stream], "total": len(data), "offset": offset, "first_at_s": self.when(s, at) if at is not None else None,
                "hex": b.hex(" "), "text": "".join(chr(x) if 32 <= x < 127 or x in (10, 13, 9) else "." for x in b)}

    async def t_edges(self, channel, tab=None, from_s=None, to_s=None, limit=100) -> dict:
        from ..detect import lines
        s = self.tab(tab)
        if channel >= len(s.channels):
            raise ToolError(f"There is no channel {channel}.")
        a, b = self.span(s, from_s, to_s)
        x = (await asyncio.to_thread(lines, s.cap, [c["name"] for c in s.channels], [channel], a, b, 1_000_000))[0]
        r = s.cap.rate or 1
        w = np.diff(x.e) / r
        out = {"tab": s.name, "channel": channel, "name": s.channels[channel]["name"], "level_at_start": x.first, "edges": len(x.e)}
        for level, n in ((1, "high"), (0, "low")):
            p = x.pulses(level)[1] / r
            if len(p):
                out[n + "_pulses"] = {"count": len(p), "shortest_s": known(p.min()), "median_s": known(np.median(p)), "longest_s": known(p.max())}
        if x.end < b:
            out["note"] = f"Only until {self.when(s, x.end)} s: there are more than a million edges."
        out["resolution_s"] = known(1 / r)
        out["columns"] = "time s, level from then on, width s"
        out["list"] = [[self.when(s, e), int(x.first ^ (i + 1 & 1)), known(w[i]) if i < len(w) else None] for i, e in enumerate(x.e[:limit].tolist())]
        return out

    async def t_measure(self, tab=None, from_s=None, to_s=None) -> dict:
        s = self.tab(tab)
        a, b = self.span(s, from_s, to_s)
        return {"tab": s.name, "from_s": self.when(s, a), "to_s": self.when(s, b), "channels": await self.activity(s, a, b)}

    async def t_compare(self, a, b, align="trigger", decoder=None) -> dict:
        x, y = self.tab(a), self.tab(b)
        if x is y:
            raise ToolError("They are the same tab.")
        d = rows = None
        if x.decoders:
            d, run = self.decoder(x, decoder)
            if not any([z["id"] for z in e["stack"]] == [z["id"] for z in d["stack"]] for e in y.decoders):
                await self.app.command({"op": "decoder", "sid": y.id, "decoder": {"stack": d["stack"]}})
            await self.until(lambda: all(r.done for s in (x, y) for r in s.runs.values()), 60, lambda: "decoding")
            rows = self.useful(d, run, "|transfers|packets")            # they repeat the data
        r = await self.app.compare(x, y, align, d and d["id"], rows)
        out = {"a": x.name, "b": y.name, "compared_from_s": known(r["from"]), "compared_to_s": known(r["to"]), "signals": [
            {"ch": c["ch"], "name": x.channels[c["ch"]]["name"], "equal": c["diff"] is None, "edges": c["edges"], **({"average_hz": [f and float(f"{f:.6g}") for f in c["freq"]], "high_part": [round(q, 4) for q in c["duty"]], "first_difference": c["diff"]} if c["diff"] else {})} for c in r["channels"]]}
        if q := r["decoded"]:
            out["decoded"] = {"decoder": self.title(d), **{k: q[k] for k in ("equal", "only_a", "only_b", "blocks", "partial", "shift") if k in q}, "columns": "start s, end s, row, text",
                              "differences": [{"at_s": known(h["t"]), "only_a": h["a"][:12], "only_b": h["b"][:12], "count": [h["na"], h["nb"]]} for h in q.get("hunks", [])[:30]]}
        return out

    async def t_decoders(self, query="", id=None) -> dict:
        cat = self.app.catalogue
        if id is not None:
            if id not in cat:
                raise ToolError(f"There is no decoder {id!r}; look for it with query.")
            d = cat[id]
            return {"id": id, "name": d["name"], "what": d["desc"], "works_on": d["inputs"], "gives": d["outputs"], "channels": [{"id": c["id"], "name": c["name"], "required": c["required"]} for c in d["channels"]],
                    "options": [{"id": o["id"], "what": o["desc"], "default": o["default"], **({"values": o["values"]} if o["values"] else {})} for o in d["options"]], "rows": [r["name"] for r in d["rows"]]}
        w = query.lower().split()
        found = [d for d in cat.values() if all(k in f"{d['id']} {d['name']} {d['longname']} {d['desc']} {' '.join(d['tags'])} {' '.join(d['inputs'])}".lower() for k in w)]
        return {"decoders": [{"id": d["id"], "what": d["longname"], "works_on": d["inputs"]} for d in found]}
