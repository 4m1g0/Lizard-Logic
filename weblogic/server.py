"""Web server: the page, the drawing data and the commands.  One user (or a few) looking at the same thing: every page sees the same tabs."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path

import numpy as np
from aiohttp import WSMsgType, web

from . import __version__, compare, demo, detect, files, fx2, triggers
from .capture import TILE
from .mcp import http as mcp
from .mcp.tools import Toolbox
from .session import Problem, Session

log = logging.getLogger("weblogic")
STATIC = Path(__file__).parent / "static"
LOCAL = {"localhost", "127.0.0.1", "::1"}
MIME = {"sr": "application/zip", "vcd": "text/plain", "csv": "text/csv", "bin": "application/octet-stream"}


def cache_folder() -> Path:
    return Path(os.environ.get("WEBLOGIC_CACHE") or Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "web-logic")


def load_catalogue() -> tuple[dict, dict]:
    """In another process, so that the names of the decoder packages (can, uart...) do not get mixed with those of the server."""
    r = subprocess.run([sys.executable, "-m", "weblogic.srd"], capture_output=True, text=True, cwd=Path(__file__).parent.parent)
    if r.returncode:
        log.error("the list of decoders could not be read: %s", r.stderr[-2000:])
        return {}, {"all": "see the log"}
    a, bad = json.loads(r.stdout)
    return {d["id"]: d for d in a}, bad


class App:
    def __init__(self, base: Path, token: str = "", with_demo: bool = True) -> None:
        self.base, self.token, self.with_demo = base, token, with_demo
        self.sessions: dict[str, Session] = {}
        self.catalogue: dict = {}
        self.broken: dict = {}
        self.devices: list[dict] = []
        self.clients: set = set()
        self.last = ""
        self.lock = asyncio.Lock()
        self.uploads = base / "uploads"
        self.settings = {"mcp": True}
        self.box = Toolbox(self)

    # ---------------------------------------------------------------- life
    async def start(self, _app) -> None:
        self.base.mkdir(parents=True, exist_ok=True)
        try:
            self.settings.update(json.loads((self.base / "settings.json").read_text()))
        except (OSError, ValueError):
            pass
        self.catalogue, self.broken = await asyncio.to_thread(load_catalogue)
        await self.scan()
        for p in sorted(self.base.glob("*/session.json"), key=lambda p: p.stat().st_ctime):
            try:
                s = Session.restore(p.parent, self.catalogue)
                self.sessions[s.id] = s
            except (ValueError, KeyError, OSError) as e:
                log.warning("tab %s could not be restored: %s", p.parent.name, e)
        if not self.sessions:
            self._new()
        for s in self.sessions.values():
            await asyncio.to_thread(s.poll)
            s.start_decoders(self.catalogue)
        self.tasks = [asyncio.create_task(self._pulse()), asyncio.create_task(self._watch())]

    async def stop(self, _app) -> None:
        for t in self.tasks:
            t.cancel()
        for ws in list(self.clients):
            await ws.close()
        await asyncio.gather(*[asyncio.to_thread(s.close, False) for s in self.sessions.values()])

    def _new(self) -> Session:
        s = Session(self.base)
        real = [d for d in self.devices if d["id"] != "demo"] or self.devices
        s.setup["device"] = real[0]["id"] if real else ""
        if self.sessions:
            s.setup = {**list(self.sessions.values())[-1].setup, "loop": False}
        n = len(self.sessions) + 1
        s.name = f"Capture {n}"
        self.sessions[s.id] = s
        s.store()
        return s

    async def scan(self) -> None:
        self.devices = await asyncio.to_thread(fx2.scan) + (demo.scan() if self.with_demo else [])

    async def _watch(self) -> None:
        """Analyzers that are plugged in and out."""
        while True:
            await asyncio.sleep(2)
            try:
                if not any(s.running for s in self.sessions.values()):
                    await self.scan()
            except Exception:
                log.exception("scan")

    async def _pulse(self) -> None:
        while True:
            await asyncio.sleep(0.05 if any(s.running for s in self.sessions.values()) else 0.15)
            for s in list(self.sessions.values()):
                try:
                    if await asyncio.to_thread(s.poll) and s.setup["loop"] and s.cap.state == "done":
                        s.start(self.device(s), self.catalogue)
                except Problem as e:
                    s.setup["loop"] = False
                    log.warning("%s", e)
                except Exception:
                    log.exception("tab %s", s.id)
            await self.publish()

    def state(self) -> dict:
        return {"type": "state", "version": __version__, "devices": self.devices, "sessions": [s.state() for s in self.sessions.values()]}

    async def publish(self) -> None:
        t = json.dumps(self.state(), default=float)
        if t == self.last:
            return
        self.last = t
        for ws in list(self.clients):
            try:
                await asyncio.wait_for(ws.send_str(t), 2)
            except (asyncio.TimeoutError, ConnectionError, RuntimeError):
                self.clients.discard(ws)

    # ---------------------------------------------------------------- helpers
    def session(self, sid) -> Session:
        s = self.sessions.get(str(sid))
        if not s:
            raise Problem("That tab no longer exists.")
        return s

    def device(self, s: Session) -> dict:
        d = next((d for d in self.devices if d["id"] == s.setup["device"]), None)
        if not d:
            raise Problem("The analyzer is not connected.")
        return d

    # ---------------------------------------------------------------- commands
    async def command(self, m: dict) -> dict | None:
        op = m.get("op")
        f = getattr(self, "c_" + str(op), None)
        if not f:
            raise Problem(f"unknown command {op!r}")
        async with self.lock:
            r = await f(m)
        await self.publish()
        return r

    async def c_run(self, m) -> None:
        s = self.session(m["sid"])
        await self.scan()
        d = self.device(s)
        for o in self.sessions.values():
            if o is not s and o.running and o.setup["device"] == d["id"] and d["id"] != "demo":
                raise Problem(f"The analyzer is being used by the tab “{o.name}”.")
        s.setup["loop"] = bool(m.get("loop"))
        await asyncio.to_thread(s.start, d, self.catalogue)

    async def c_stop(self, m) -> None:
        self.session(m["sid"]).stop()

    async def c_setup(self, m) -> None:
        s = self.session(m["sid"])
        v = m["setup"]
        if "device" in v:
            s.setup["device"] = str(v["device"])
        for k in ("rate", "limit"):
            if k in v:
                s.setup[k] = max(0, int(v[k]))
        if "pre" in v:
            s.setup["pre"] = min(1.0, max(0.0, float(v["pre"])))
        if "trigger" in v:
            try:
                s.setup["trigger"] = triggers.clean(v["trigger"], len(s.channels)) if v["trigger"] else None
            except (ValueError, TypeError) as e:
                raise Problem(str(e)) from None
        d = next((d for d in self.devices if d["id"] == s.setup["device"]), None)
        if d and d["rates"] and s.setup["rate"] not in d["rates"]:
            s.setup["rate"] = min(d["rates"], key=lambda r: abs(r - s.setup["rate"]))
        if d and d.get("names") and not s.cap and all(c["name"] == f"D{c['i']}" for c in s.channels):
            for c, n in zip(s.channels, d["names"]):
                c["name"] = n
        s.store()

    async def c_channel(self, m) -> None:
        s = self.session(m["sid"])
        c = s.channels[int(m["i"])]
        if "name" in m:
            c["name"] = str(m["name"]).strip()[:40] or f"D{c['i']}"
        if "color" in m and re.fullmatch(r"#[0-9a-fA-F]{6}", str(m["color"])):
            c["color"] = m["color"]
        if "on" in m:
            c["on"] = bool(m["on"])
        if m.get("trig") in ("", "0", "1", "r", "f", "e"):
            c["trig"] = m["trig"]
            s.setup["trigger"] = None                                # one or the other
        s.store()

    async def c_ui(self, m) -> None:
        s = self.session(m["sid"])
        if len(json.dumps(m["ui"])) < 200_000:
            s.ui = m["ui"]
            s.store()

    async def c_rename(self, m) -> None:
        s = self.session(m["sid"])
        s.name = str(m["name"]).strip()[:80] or s.name
        s.store()

    async def c_new(self, m) -> dict:
        return {"sid": self._new().id}

    async def c_close(self, m) -> dict:
        s = self.session(m["sid"])
        del self.sessions[s.id]
        await asyncio.to_thread(s.close, True)
        if not self.sessions:
            self._new()
        return {"sid": list(self.sessions)[-1]}

    async def c_decoder(self, m) -> dict:
        """Add a stack or change one (when it has the id of an existing one)."""
        s = self.session(m["sid"])
        d = s.check(m["decoder"], self.catalogue)
        i = next((i for i, x in enumerate(s.decoders) if x["id"] == d["id"]), None)
        again = i is None or s.decoders[i]["stack"] != d["stack"]
        if i is None:
            s.decoders.append(d)
        else:
            s.decoders[i] = d
        if again:
            await asyncio.to_thread(s.start_decoder, d, self.catalogue)
        s.store()
        return {"id": d["id"]}

    async def c_undecode(self, m) -> None:
        s = self.session(m["sid"])
        s.decoders = [d for d in s.decoders if d["id"] != m["id"]]
        if r := s.runs.pop(m["id"], None):
            await asyncio.to_thread(r.stop)
        s.store()

    # ---------------------------------------------------------------- requests
    async def h_command(self, req) -> web.Response:
        m = await req.json()
        return web.json_response(await self.command(m) or {})

    async def h_ws(self, req) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(req)
        await ws.send_str(json.dumps(self.state(), default=float))
        self.clients.add(ws)
        try:
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    break
        finally:
            self.clients.discard(ws)
        return ws

    async def h_catalogue(self, _req) -> web.Response:
        return web.json_response({"decoders": list(self.catalogue.values()), "broken": self.broken})

    def _cap(self, req):
        s = self.session(req.match_info["sid"])
        c = s.cap
        if c is None or req.query.get("cap", c.folder.name) != c.folder.name:
            raise web.HTTPGone(text="another capture")
        return s, c

    async def h_tiles(self, req) -> web.Response:
        """?k=zoom&t=tile,tile...  For each tile: number of columns (uint32), AND of each column and OR of each column (padded to TILE columns)."""
        _, c = self._cap(req)
        k = int(req.query["k"])
        want = [int(t) for t in req.query["t"].split(",")][:64]
        if not 0 <= k <= 40 or min(want) < 0:
            raise web.HTTPBadRequest()

        def build() -> bytes:
            out = []
            for t in want:
                a, o = c.columns(k, t * TILE, TILE)
                # the last column can still change while capturing: only the columns that are complete are final
                out.append(np.array([len(a), int(c.count >= (t + 1) * TILE << k)], np.uint32).tobytes())
                for x in (a, o):
                    out.append(x.tobytes() + bytes((TILE - len(x)) * c.unitsize))
            return b"".join(out)
        return web.Response(body=await asyncio.to_thread(build), content_type="application/octet-stream", headers={"Cache-Control": "no-store"})

    async def h_edges(self, req) -> web.Response:
        """Edges around a sample: ?ch=&s=  -> [before previous, previous, next, after next]"""
        _, c = self._cap(req)
        ch, i = int(req.query["ch"]), int(req.query["s"])

        def find():
            p = c.prev_edge(ch, i)
            n = c.next_edge(ch, i)
            pp = c.prev_edge(ch, p - 1) if p else None
            nn = c.next_edge(ch, n) if n is not None else None
            return {"edges": [pp, p, n, nn], "level": c.level(ch, i) if 0 <= i < c.count else None}
        return web.json_response(await asyncio.to_thread(find))

    async def h_stats(self, req) -> web.Response:
        s, c = self._cap(req)
        a, b = int(req.query["a"]), int(req.query["b"])
        if b - a > 400_000_000:
            return web.json_response({"error": "The range is too long to measure (400 million samples at most)."})
        return web.json_response({"channels": await asyncio.to_thread(c.stats, a, b, len(s.channels))})

    async def h_detect(self, req) -> web.Response:
        s, _ = self._cap(req)
        q = req.query
        return web.json_response(await self.detect(s, int(q["a"]) if "a" in q else 0, int(q["b"]) if "b" in q else None))

    async def detect(self, s: Session, a: int = 0, b: int | None = None) -> dict:
        r = await asyncio.to_thread(detect.detect, s.cap, [c["name"] for c in s.channels], [c["i"] for c in s.channels if c["on"]], a, b)
        r["found"] = [f for f in r["found"] if all(x["id"] in self.catalogue for x in f["stack"])]
        return r

    async def h_compare(self, req) -> web.Response:
        """?with=another tab&align=trigger|activity&dec=decoder&rows="""
        s, _ = self._cap(req)
        q = req.query
        rows = [tuple(int(x) for x in r.split(".")) for r in q["rows"].split(",") if r] if "rows" in q else None
        return web.json_response(await self.compare(s, self.session(q["with"]), q.get("align", "trigger"), q.get("dec"), rows))

    def noise(self, d: dict) -> frozenset:
        """The annotations that only say that there is a start or stop bit, as (level, class)."""
        return frozenset((i, k) for i, x in enumerate(d["stack"]) for k, c in enumerate(self.catalogue[x["id"]]["annotations"]) if re.search(r"\b(start|stop|parity) bit\b", c["name"], re.I))

    async def compare(self, s: Session, o: Session, align: str = "trigger", dec: str | None = None, rows=None) -> dict:
        for x in (s, o):
            if not x.cap or not x.cap.count or x.running:
                raise Problem(f"The tab “{x.name}” has no finished capture.")
        n = min(len(s.channels), len(o.channels))
        chans = [c["i"] for c in s.channels[:n] if c["on"]]
        za, zb = await asyncio.to_thread(lambda: [compare.zero(x.cap, align, chans) for x in (s, o)])
        r = {"zero": [za, zb], "cap": o.cap.folder.name, "decoded": None}
        r |= await asyncio.to_thread(compare.signals, s.cap, o.cap, chans, [c["name"] for c in s.channels], za, zb)
        if dec:
            d = next((d for d in s.decoders if d["id"] == dec), None)
            if not d:
                raise Problem("That decoder no longer exists.")
            e = next((e for e in o.decoders if e["stack"] == d["stack"]), None) or next((e for e in o.decoders if [x["id"] for x in e["stack"]] == [x["id"] for x in d["stack"]]), None)
            x, y = s.runs.get(d["id"]), e and o.runs.get(e["id"])
            if not y:
                r["decoded"] = {"missing": True}
            elif not x.done or not y.done:
                r["decoded"] = {"busy": True}
            else:
                (p, m1), (q, m2) = await asyncio.to_thread(lambda: [z.sequence(rows, 200_000, self.noise(d)) for z in (x, y)])
                r["decoded"] = await asyncio.to_thread(compare.decoded, p, q, s.cap.rate or 1, o.cap.rate or 1, za, zb, m1 or m2)
        return r

    async def h_ann(self, req) -> web.Response:
        s, _ = self._cap(req)
        a, b, spp = (float(req.query[k]) for k in ("a", "b", "spp"))
        runs = dict(s.runs)
        r = await asyncio.to_thread(lambda: {k: {"v": x.version, "rows": x.view(a, b, spp)} for k, x in runs.items()})
        return web.json_response(r)

    def _run(self, req):
        s, c = self._cap(req)
        r = s.runs.get(req.query.get("dec", ""))
        if not r:
            raise web.HTTPNotFound()
        return s, c, r

    @staticmethod
    def _table_args(q) -> dict:
        rows = [tuple(int(x) for x in r.split(".")) for r in q["rows"].split(",") if r] if "rows" in q else None
        return {"rows": rows, "text": q.get("q", ""), "span": (int(q["a"]), int(q["b"])) if "a" in q and "b" in q else None}

    async def h_table(self, req) -> web.Response:
        _, _, r = self._run(req)
        q = req.query
        at = float(q["at"]) if "at" in q else None
        t = await asyncio.to_thread(lambda: r.table(**self._table_args(q), offset=int(q.get("offset", 0)), limit=min(1000, int(q.get("limit", 200))), at=at))
        return web.json_response(t)

    async def h_table_csv(self, req) -> web.StreamResponse:
        s, c, r = self._run(req)
        args, rate = self._table_args(req.query), c.rate or 1
        info = [self.catalogue[x["id"]] for x in r.stack]
        res = web.StreamResponse(headers={"Content-Type": "text/csv; charset=utf-8", "Content-Disposition": attachment(f"{s.name} {info[-1]['name']}.csv")})
        await res.prepare(req)
        await res.write(b"start_s,end_s,start_sample,end_sample,decoder,row,class,text\r\n")

        def cell(t: str) -> str:
            t = str(t)
            if t[:1] in "=+-@\t\r" and not re.fullmatch(r"[+-]?[\d.]+(e[+-]?\d+)?", t):      # a spreadsheet would run it as a formula
                t = "'" + t
            return '"' + t.replace('"', '""') + '"' if any(x in t for x in ',"\r\n') else t
        i = 0
        while True:
            t = await asyncio.to_thread(lambda: r.table(**args, offset=i, limit=20000))
            if not t["items"]:
                break
            await res.write("".join(f"{a / rate:.9f},{b / rate:.9f},{a},{b},{cell(info[d]['name'])},{cell(info[d]['rows'][w]['name'])},"
                                    f"{cell(info[d]['annotations'][k]['name'])},{cell(x)}\r\n" for a, b, d, w, k, x in t["items"]).encode())
            i += len(t["items"])
        await res.write_eof()
        return res

    async def h_binary(self, req) -> web.Response:
        """Bytes that a decoder extracted: ?dec=&key=decoder.class&offset=&limit=, or all of them as a file with ?save=1"""
        s, _, r = self._run(req)
        key = tuple(int(x) for x in req.query["key"].split("."))
        data = r.bins.get(key, (b"",))[0]
        if "save" in req.query:
            cls = self.catalogue[r.stack[key[0]]["id"]]["binary"][key[1]]["id"]
            return web.Response(body=bytes(data), content_type="application/octet-stream", headers={"Content-Disposition": attachment(f"{s.name} {cls}.bin")})
        o, n = int(req.query.get("offset", 0)), min(65536, int(req.query.get("limit", 4096)))
        return web.Response(body=bytes(data[o:o + n]), content_type="application/octet-stream",
                            headers={"X-Total": str(len(data)), "X-Sample": str(r.position_of_byte(key, o) or 0)})

    async def h_open(self, req) -> web.Response:
        """Body: the file.  ?name=&sid= (an empty tab is used again)&rate=&channels="""
        name = Path(req.query.get("name", "capture.sr")).name
        self.uploads.mkdir(exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.uploads)
        s = None
        try:
            with os.fdopen(fd, "wb") as f:
                async for b in req.content.iter_chunked(1 << 20):
                    await asyncio.to_thread(f.write, b)
            s = self.sessions.get(req.query.get("sid", ""))
            fresh = s is None or s.cap is not None or s.running or bool(s.busy)
            if fresh:
                s = self._new()
            s.busy = "Opening…"
            try:
                await asyncio.to_thread(s.load, Path(tmp), name, dict(req.query), self.catalogue)
            except Exception:
                s.busy = ""
                if fresh:
                    self.sessions.pop(s.id, None)
                    await asyncio.to_thread(s.close, True)
                raise
            s.busy = ""
        finally:
            os.unlink(tmp)
        await self.publish()
        return web.json_response({"sid": s.id})

    async def h_save(self, req) -> web.StreamResponse:
        s, c = self._cap(req)
        if s.running:
            raise Problem("Stop the capture before saving it.")
        q = req.query
        fmt = q.get("fmt", "sr")
        if fmt not in MIME:
            raise Problem("Unknown format.")
        chans = [(x["i"], x["name"]) for x in s.channels if x["on"]]
        if not chans:
            raise Problem("All the channels are hidden.")
        part = "a" in q
        a, b = (int(q["a"]), int(q["b"])) if part else (0, c.count)
        setup = {"channels": s.channels, "decoders": s.decoders, "ui": {} if part else s.ui}
        self.uploads.mkdir(exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.uploads)
        os.close(fd)
        try:
            await asyncio.to_thread(files.save, c, Path(tmp), fmt, chans, a, b, setup, "all" in q)
            res = web.StreamResponse(headers={"Content-Type": MIME[fmt], "Content-Length": str(os.path.getsize(tmp)),
                                              "Content-Disposition": attachment(f"{s.name}.{fmt}")})
            await res.prepare(req)
            with open(tmp, "rb") as f:
                while x := await asyncio.to_thread(f.read, 1 << 20):
                    await res.write(x)
            await res.write_eof()
        finally:
            os.unlink(tmp)
        if fmt == "sr" and not part:
            s.saved = True
            s.store()
        return res

    # ---------------------------------------------------------------- who may enter
    @web.middleware
    async def guard(self, req, handler):
        host = urllib.parse.urlsplit("//" + (req.host or "")).hostname or ""
        origin = req.headers.get("Origin")
        if origin and origin != "null" and urllib.parse.urlsplit(origin).netloc != req.host or origin == "null":
            raise web.HTTPForbidden(text="request from another site")
        given = ""
        if self.token:
            given = req.query.get("token") or req.cookies.get("weblogic") or req.headers.get("Authorization", "").removeprefix("Bearer ")
            if not hmac.compare_digest(given.encode(), self.token.encode()):
                raise web.HTTPUnauthorized(text="Open the address that Lizard Logic printed when it started: it includes the access token.")
        elif host not in LOCAL:                                      # another name for this computer: a page on the internet could use it
            raise web.HTTPForbidden(text="unknown host name")
        try:
            res = await handler(req)
        except (Problem, files.FileError, fx2.DeviceError) as e:
            return web.json_response({"error": str(e)}, status=400)
        except (KeyError, ValueError, IndexError, TypeError) as e:
            log.warning("bad request %s: %r", req.path_qs, e)
            return web.json_response({"error": f"bad request: {e}"}, status=400)
        if self.token and "token" in req.query and not res.prepared:
            res.set_cookie("weblogic", self.token, httponly=True, samesite="Strict", max_age=30 * 86400)
        return res

    def build(self) -> web.Application:
        app = web.Application(middlewares=[self.guard], client_max_size=1 << 40)
        app.on_startup.append(self.start)
        app.on_shutdown.append(self.stop)

        async def index(_req):
            return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

        async def favicon(_req):                                     # browsers without SVG icons ask for this one
            return web.FileResponse(STATIC / "favicon.ico")
        app.add_routes([web.get("/", index), web.get("/favicon.ico", favicon), web.get("/api/ws", self.h_ws), web.post("/api/cmd", self.h_command), web.get("/api/decoders", self.h_catalogue),
                        web.post("/api/open", self.h_open)])
        for name in ("tiles", "edges", "stats", "ann", "table", "binary", "save", "detect", "compare"):
            app.router.add_get(f"/api/s/{{sid}}/{name}", getattr(self, "h_" + name))
        app.router.add_get("/api/s/{sid}/table.csv", self.h_table_csv)

        async def static(req):
            p = STATIC / Path(req.match_info["f"]).name
            if not p.is_file():
                raise web.HTTPNotFound()
            return web.FileResponse(p, headers={"Cache-Control": "no-cache"})
        app.router.add_get("/static/{f}", static)
        mcp.mount(app, self)
        return app


def attachment(name: str) -> str:
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name)
    return f"attachment; filename=\"{safe.encode('ascii', 'replace').decode().replace('?', '_')}\"; filename*=UTF-8''{urllib.parse.quote(safe)}"
