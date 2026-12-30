import asyncio
import json

import numpy as np
import pytest
from aiohttp.test_utils import TestClient, TestServer

from weblogic.server import App


def run(tmp_path, body, token="", **kw):
    async def go():
        async with TestClient(TestServer(App(tmp_path / "cache", token).build()), **kw) as c:
            await body(c)
    asyncio.run(go())


async def state(c):
    async with c.ws_connect("/api/ws") as ws:
        return json.loads((await ws.receive()).data)


async def cmd(c, ok=True, **m):
    r = await c.post("/api/cmd", json=m)
    d = await r.json()
    assert (r.status == 200) == ok, d
    return d


async def until(c, what, t=30):
    for _ in range(int(t / 0.1)):
        s = await state(c)
        if what(s["sessions"][-1]):
            return s["sessions"][-1]
        await asyncio.sleep(0.1)
    raise AssertionError(f"timeout: {s['sessions'][-1]}")


SPI = {"stack": [{"id": "spi", "channels": {"cs": 3, "clk": 4, "mosi": 5, "miso": 6}}, {"id": "spiflash", "options": {"format": "ascii"}}]}


def test_whole_session(tmp_path):
    async def body(c):
        s = (await state(c))["sessions"][0]
        sid = s["id"]
        await cmd(c, op="setup", sid=sid, setup={"device": "demo", "rate": 4_000_000, "limit": 2_000_000})
        await cmd(c, op="decoder", sid=sid, decoder=SPI)
        await cmd(c, op="channel", sid=sid, i=3, trig="f", name="Chip select")
        await cmd(c, op="run", sid=sid)
        assert "already" in (await cmd(c, False, op="run", sid=sid))["error"]
        live = await until(c, lambda s: s["decoders"][0]["run"] and s["decoders"][0]["run"]["counts"] and s["running"])       # decodes while it captures
        assert live["cap"]["trigger"] is not None
        s = await until(c, lambda s: not s["running"] and s["decoders"][0]["run"]["done"])
        cap, dec = s["cap"], s["decoders"][0]
        assert cap["count"] == 2_000_000 and cap["state"] == "done" and not dec["run"]["error"]
        u = f"/api/s/{sid}/"
        r = await (await c.get(u + f"tiles?cap={cap['id']}&k=11&t=0,1")).read()
        assert len(r) == 2 * (8 + 2048) and np.frombuffer(r, np.uint32, 2)[0] == -(-2_000_000 >> 11)
        t = await (await c.get(u + f"table?dec={dec['id']}&q=demo+page")).json()
        assert t["total"] >= 2 and "Lizard Logic demo page" in t["items"][0][5]
        a = await (await c.get(u + "ann?a=0&b=2000000&spp=1500")).json()
        rows = a[dec["id"]]["rows"]
        assert sum(len(x["a"]) + len(x["b"]) for x in rows.values()) < 3000 and any(x["b"] for x in rows.values())
        e = await (await c.get(u + f"edges?ch=3&s={cap['trigger']}")).json()
        assert e["edges"][1] == cap["trigger"] and e["level"] == 0
        csv = await (await c.get(u + f"table.csv?dec={dec['id']}&rows=1.1,1.2,1.0")).text()
        assert csv.startswith("start_s") and len(csv.splitlines()) > 3
        k = next(iter(dec["run"]["binary"]))
        assert int((await c.get(u + f"binary?dec={dec['id']}&key={k}")).headers["X-Total"]) > 50
        sr = await (await c.get(u + "save?fmt=sr")).read()
        # opened again in another tab, everything comes back
        n = await (await c.post("/api/open?name=mine.sr", data=sr)).json()
        s = await until(c, lambda s: s["id"] == n["sid"] and s["decoders"][0]["run"]["done"])
        assert s["name"] == "mine" and s["channels"][3]["name"] == "Chip select" and s["decoders"][0]["run"]["counts"] == dec["run"]["counts"]
        await cmd(c, op="close", sid=n["sid"])
    run(tmp_path, body)

    async def again(c):                                             # and after restarting the server
        s = await until(c, lambda s: s["decoders"][0]["run"]["done"])
        assert s["cap"]["count"] == 2_000_000 and s["channels"][3]["name"] == "Chip select"
    run(tmp_path, again)


def test_stop_and_errors(tmp_path):
    async def body(c):
        sid = (await state(c))["sessions"][0]["id"]
        await cmd(c, op="setup", sid=sid, setup={"device": "demo", "rate": 1_000_000, "limit": 0})
        assert "needs another" in (await cmd(c, False, op="decoder", sid=sid, decoder={"stack": [{"id": "lm75"}]}))["error"]
        assert "cannot be placed" in (await cmd(c, False, op="decoder", sid=sid, decoder={"stack": [{"id": "spi"}, {"id": "lm75"}]}))["error"]
        await cmd(c, op="decoder", sid=sid, decoder={"stack": [{"id": "i2c", "channels": {"scl": 1}}]})
        await cmd(c, op="run", sid=sid)
        s = await until(c, lambda s: s["cap"]["count"] > 100_000)
        s = await until(c, lambda s: s["decoders"][0]["run"]["error"])
        assert "SDA" in s["decoders"][0]["run"]["error"]
        await cmd(c, op="stop", sid=sid)
        s = await until(c, lambda s: not s["running"])
        assert s["cap"]["state"] == "done" and s["cap"]["count"] > 100_000
        r = await c.post("/api/open?name=x.sr", data=b"rubbish")
        assert r.status == 400 and "sigrok" in (await r.json())["error"]
        assert len((await state(c))["sessions"]) == 1
        await cmd(c, op="setup", sid=sid, setup={"device": "fx2:9-9"})
        assert "not connected" in (await cmd(c, False, op="run", sid=sid))["error"]
    run(tmp_path, body)


def test_who_may_enter(tmp_path):
    async def body(c):
        assert (await c.get("/")).status == 401
        assert (await c.get("/?token=wrong")).status == 401
        assert (await c.get("/api/decoders", headers={"Authorization": "Bearer abc"})).status == 200
        assert (await c.get("/?token=abc")).status == 200
        assert (await c.get("/api/decoders")).status == 200             # the cookie is enough from now on
    run(tmp_path, body, token="abc")

    async def local(c):
        assert (await c.get("/", headers={"Host": "evil.example"})).status == 403
        assert (await c.post("/api/cmd", json={"op": "new"}, headers={"Origin": "http://evil.example"})).status == 403
        assert (await c.get("/static/../server.py")).status == 404
        assert "<title>Lizard Logic</title>" in await (await c.get("/")).text() and (await c.get("/static/favicon.svg")).status == 200
        assert (await (await c.get("/favicon.ico")).read())[:4] == b"\0\0\1\0"
        r = await c.get("/api/decoders")
        assert len((await r.json())["decoders"]) > 120
    run(tmp_path, local)
