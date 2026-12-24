"""Tests for adding and removing computers in the app."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

import aiohttp
from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "hub"), str(ROOT / "agent")]
import agent as agentmod  # noqa: E402
import hub as hubmod  # noqa: E402


class ComputersTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "hub.json"
        cfg = hubmod.Config(self.path)
        cfg.set_password("correct-horse-battery")
        cfg.save()
        self.app = hubmod.make_app(cfg)
        runner = web.AppRunner(self.app, shutdown_timeout=0.2)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        self.s = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        self.addAsyncCleanup(self.s.close)

    def devices(self):
        return json.loads(self.path.read_text("utf-8"))["devices"]

    async def test_only_when_signed_in_and_from_the_app(self):
        for method, path in (("POST", "/api/devices"), ("DELETE", "/api/devices/12345678")):
            r = await self.s.request(method, self.url + path, json={"name": "x"})
            self.assertEqual(r.status, 401)
        await self.s.post(self.url + "/api/login", json={"password": "correct-horse-battery"})
        r = await self.s.post(self.url + "/api/devices", json={"name": "x"}, headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status, 403)
        self.assertEqual(self.devices(), {})

    async def test_add_connect_remove(self):
        await self.s.post(self.url + "/api/login", json={"password": "correct-horse-battery"})
        r = await self.s.post(self.url + "/api/devices", json={"name": "  "})
        self.assertEqual(r.status, 400)
        # added on the command line at the same time: must not be lost
        other = hubmod.Config(self.path)
        other.add_device("Office")
        other.save()
        token = (await (await self.s.post(self.url + "/api/devices", json={"name": " Mac\n Book "})).json())["token"]
        self.assertEqual(sorted(d["name"] for d in self.devices().values()), ["Mac Book", "Office"])
        self.assertNotIn(token.split(".")[1], self.path.read_text("utf-8"), "the token itself must not be stored")
        self.assertEqual(agentmod.parse_code(f"{self.url}#{token}"), (self.url, token))

        async def connect():
            async with self.s.ws_connect(self.url + "/ws/agent") as ws:
                await ws.send_json({"type": "hello", "token": token})
                return (await ws.receive_json())["type"]
        self.assertEqual(await connect(), "welcome")
        r = await self.s.delete(f"{self.url}/api/devices/{token.split('.')[0]}")
        self.assertEqual(r.status, 200)
        self.assertEqual(await connect(), "denied")
        self.assertEqual([d["name"] for d in self.devices().values()], ["Office"])


if __name__ == "__main__":
    unittest.main()
