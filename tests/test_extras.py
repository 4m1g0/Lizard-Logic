"""Triggers by protocol, detection, comparison and the MCP server, through the web server."""
import asyncio
import json
import sys

from aiohttp.test_utils import TestServer

from test_server import SPI, cmd, run, state, until
from weblogic.server import App

SETUP = {"device": "demo", "rate": 4_000_000, "limit": 1_200_000}


def test_protocol_trigger(tmp_path):
    async def body(c):
        sid = (await state(c))["sessions"][0]["id"]
        t = {"type": "spi", "clk": 4, "data_ch": 5, "cs": 3, "data": "03 00 02"}
        await cmd(c, op="setup", sid=sid, setup={**SETUP, "trigger": t})
        assert "MOSI" in (await cmd(c, False, op="setup", sid=sid, setup={"trigger": {**t, "data_ch": None}}))["error"]
        s = (await state(c))["sessions"][0]
        assert s["setup"]["trigger"]["data"] == "03 00 02" and s["waits"].startswith("SPI ")
        await cmd(c, op="decoder", sid=sid, decoder=SPI)
        await cmd(c, op="run", sid=sid)
        s = await until(c, lambda s: s["cap"] and not s["running"] and s["decoders"][0]["run"]["done"])
        z = s["cap"]["trigger"]
        assert z == 120_000
        d = s["decoders"][0]["id"]
        t = await (await c.get(f"/api/s/{sid}/table?dec={d}&rows=0.5,1.1,1.2&a={z - 200}&b={z + 1}")).json()
        assert any("00" in x[5] or "02" in x[5] for x in t["items"])
        await cmd(c, op="channel", sid=sid, i=0, trig="f")                # the buttons of the channels take its place
        s = (await state(c))["sessions"][0]
        assert s["setup"]["trigger"] is None and s["waits"] == "TX: falling edge"
        await cmd(c, op="setup", sid=sid, setup={"rate": 100_000, "trigger": {"type": "uart", "ch": 0, "baud": 115200, "match": "any"}})
        assert "sample rate" in (await cmd(c, False, op="run", sid=sid))["error"]
        assert (await state(c))["sessions"][0]["cap"]["count"] == 1_200_000          # and the capture is still there
    run(tmp_path, body)


def test_detect_and_compare(tmp_path):
    async def body(c):
        a = (await state(c))["sessions"][0]["id"]
        t = {"type": "pulse", "ch": 3, "level": "0", "op": "longer", "min": 1e-6}
        await cmd(c, op="setup", sid=a, setup={**SETUP, "trigger": t})
        await cmd(c, op="decoder", sid=a, decoder=SPI)
        await cmd(c, op="run", sid=a)
        s = await until(c, lambda s: s["cap"] and not s["running"] and s["decoders"][0]["run"]["done"])
        r = await (await c.get(f"/api/s/{a}/detect")).json()
        assert {f["name"] for f in r["found"]} == {"UART", "I²C", "SPI", "PWM"}
        for f in r["found"]:
            await cmd(c, op="decoder", sid=a, decoder={"stack": f["stack"]})           # what it proposes is accepted as it is
        s = await until(c, lambda s: all(d["run"]["done"] for d in s["decoders"]))
        assert all(d["run"]["counts"] and not d["run"]["error"] for d in s["decoders"])
        b = (await cmd(c, op="new"))["sid"]
        u = f"/api/s/{a}/compare?with={b}&align=trigger&dec={s['decoders'][0]['id']}"
        r = await c.get(u)
        assert r.status == 400 and "no finished capture" in (await r.json())["error"]
        await cmd(c, op="run", sid=b)
        await until(c, lambda s: s["cap"] and not s["running"])
        assert (await (await c.get(u)).json())["decoded"] == {"missing": True}
        await cmd(c, op="decoder", sid=b, decoder=SPI)
        await until(c, lambda s: s["decoders"][0]["run"]["done"])
        r = await (await c.get(u)).json()
        assert r["decoded"]["equal"] > 0 and r["zero"] == [48_004, 48_004] and len(r["channels"]) == 8
    run(tmp_path, body)


async def call(c, name, ok=True, **args):
    r = await c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    d = (await r.json())["result"]
    assert d["isError"] != ok, d
    t = d["content"][0]["text"]
    return json.loads(t) if ok else t


def test_mcp(tmp_path):
    async def body(c):
        r = await (await c.post("/mcp", json={"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})).json()
        assert r["result"]["serverInfo"]["name"] == "weblogic"
        assert len((await (await c.post("/mcp", json={"jsonrpc": "2.0", "id": 0, "method": "tools/list"})).json())["result"]["tools"]) == 12
        user = (await state(c))["sessions"][0]
        r = await call(c, "status")
        assert r["tabs"][0]["yours"] is False and any(d["id"] == "demo" for d in r["analyzers"])
        assert "belongs to the user" in await call(c, "capture", False, device="demo", tab=user["id"])
        assert "rate_hz must be" in await call(c, "capture", False, device="demo", rate_hz=12345)
        assert "needs channels" in await call(c, "capture", False, device="demo", decoders=[[{"id": "i2c"}]])
        assert "hexadecimal" in await call(c, "capture", False, device="demo", trigger={"type": "uart", "ch": 0, "data": "xyz"})
        assert "unknown argument" in await call(c, "capture", False, devise="demo")
        assert len((await state(c))["sessions"]) == 1                      # what failed leaves nothing behind
        r = await call(c, "capture", device="demo", duration_s=0.3, names={"0": "TX", "3": "CS"}, tab="before", trigger={"type": "uart", "ch": 0, "baud": 115200, "data": '"temp"'},
                       decoders=[[{"id": "uart", "channels": {"rx": 0}, "options": {"format": "ascii"}}], SPI["stack"]])
        assert r["state"] in ("capturing", "waiting for the trigger") and "invented" in r["warning"] and "temp" in r["waits_for"]
        r = await call(c, "capture_result", timeout_s=20)
        assert r["state"] == "done" and r["triggered"] and -0.03 <= r["from_s"] < 0 and len(r["channels"]) == 8
        uart, spi = r["decoders"]
        assert uart["total"] > 30 and "Lizard Logic demo page" in json.dumps(spi["items"]) and uart["bytes"]["rx"] > 30
        r = await call(c, "bytes", tab="before", decoder=uart["id"], length=60)
        assert "ok\r\n" in r["text"]
        r = await call(c, "decoded", decoder=spi["id"], contains="demo page", limit=1)
        assert r["total"] >= 3 and len(r["items"]) == 1 and r["next_offset"] == 1
        r = await call(c, "decoded", decoder=uart["id"], from_s=-0.001, to_s=0.0000001)
        assert [x[3] for x in r["items"]][-4:] == ["t", "e", "m", "p"]
        r = await call(c, "edges", channel=7, from_s=0, to_s=0.01, limit=3)
        assert r["edges"] in (19, 20, 21) and len(r["list"]) == 3 and r["high_pulses"]["count"] >= 9
        r = await call(c, "detect", add=True)
        assert {f["protocol"] for f in r["found"]} == {"UART", "I²C", "SPI", "PWM"} and len(r["added"]) == 2
        r = await call(c, "decode", stack=[{"id": "i2c", "channels": {"scl": 1, "sda": 2}}, {"id": "lm75"}])
        assert "Celsius" in json.dumps(r["items"]) or "°C" in json.dumps(r["items"], ensure_ascii=False)
        assert "no samples" in await call(c, "measure", False, tab=user["id"])
        assert (await call(c, "measure"))["channels"][0]["edges"] > 100
        await call(c, "capture", device="demo", duration_s=0.3, tab="after", trigger={"type": "pins", "levels": {"3": "f"}})
        assert (await call(c, "capture_result", tab="after", timeout_s=20))["state"] == "done"
        r = await call(c, "compare", a="before", b="after", align="activity")
        assert len(r["signals"]) == 8 and "decoder" in r["decoded"]
        await call(c, "capture", device="demo", tab="after")
        assert "already capturing" in await call(c, "capture", False, device="demo", tab="after")
        assert (await call(c, "stop", tab="after"))["state"] == "done"
        await call(c, "capture", device="demo", tab="after", duration_s=1, trigger={"type": "pulse", "ch": 0, "op": "longer", "min": 5})
        r = await call(c, "capture_result", timeout_s=0.3)
        assert r["state"] == "waiting for the trigger" and "hint" in r
        await call(c, "stop")
        assert {"uart", "modbus"} <= {d["id"] for d in (await call(c, "decoders", query="uart"))["decoders"]}
        assert (await call(c, "decoders", id="spi"))["channels"][0]["id"] == "clk"
        r = await (await c.post("/api/mcp", json={"enabled": False})).json()
        assert r["enabled"] is False and r["calls"] and r["command"][1] == "mcp"
        assert (await c.post("/mcp", json={"jsonrpc": "2.0", "id": 0, "method": "ping"})).status == 403
        assert (await c.post("/mcp", json={}, headers={"Origin": "http://evil.example"})).status == 403
    run(tmp_path, body)

    async def again(c):
        assert (await (await c.get("/api/mcp")).json())["enabled"] is False
        assert [s["mcp"] for s in (await state(c))["sessions"]].count(True) == 2
    run(tmp_path, again)


def test_mcp_over_stdio(tmp_path):
    async def body():
        async def ask(url, *msgs, token=""):
            p = await asyncio.create_subprocess_exec(sys.executable, "-m", "weblogic", "mcp", "--url", url, "--token", token, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
            out = []
            for m in msgs:
                p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, **m}).encode() + b"\n")
                out.append(json.loads(await asyncio.wait_for(p.stdout.readline(), 20)))
            p.stdin.close()
            await asyncio.wait_for(p.wait(), 5)
            return out
        status = {"method": "tools/call", "params": {"name": "status", "arguments": {}}}
        async with TestServer(App(tmp_path / "c", "secret").build()) as s:
            url = str(s.make_url("/")).rstrip("/")
            a, b = await ask(url, {"method": "tools/list"}, status, token="secret")
            assert len(a["result"]["tools"]) == 12 and "analyzers" in b["result"]["content"][0]["text"]
            r = (await ask(url, status))[0]["result"]
            assert r["isError"] and "WEBLOGIC_TOKEN" in r["content"][0]["text"]
        r = (await ask("http://127.0.0.1:9", status))[0]["result"]
        assert r["isError"] and "not running" in r["content"][0]["text"]
    asyncio.run(body())
