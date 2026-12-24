"""
Checks an installed HomeDesk from the outside, as the phone would use it:
    python smoke.py <password> [port]
Signs in, waits for this computer to be online, and looks at its screen as pictures and as video.
"""
import asyncio
import json
import struct
import sys
import time

import aiohttp


async def main(password, port=8765):
    url = f"http://127.0.0.1:{port}"
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as s:
        for _ in range(60):
            try:
                assert (await (await s.post(url + "/api/login", json={"password": password})).json())["ok"]
                break
            except aiohttp.ClientError:
                await asyncio.sleep(1)
        for _ in range(60):
            d = (await (await s.get(url + "/api/devices")).json())
            on = [x for x in d["devices"] if x["online"]]
            if on:
                break
            await asyncio.sleep(1)
        assert on, f"no computer came online: {d}"
        print("online:", on[0]["name"], "|", on[0]["os"], "|", on[0]["monitors"])
        async with s.ws_connect(f"{url}/ws/view/{on[0]['id']}", max_msg_size=2 ** 26) as ws:
            await ws.send_json({"t": "cfg", "preset": "balanced", "video": True})
            end, seen = time.time() + 15, {}
            while time.time() < end and len(seen) < 3:
                try:
                    m = await ws.receive(timeout=5)
                except asyncio.TimeoutError:
                    break
                if m.type == aiohttp.WSMsgType.BINARY and m.data[0] == 1:
                    w, h, n = struct.unpack_from(">HHH", m.data, 1)
                    seen["picture"] = f"{w}x{h}, {len(m.data) // 1024} KB"
                    await ws.send_json({"t": "ack"})
                    if "file list" not in seen:
                        await ws.send_json({"t": "ls", "path": "", "req": 1})
                elif m.type == aiohttp.WSMsgType.TEXT:
                    msg = json.loads(m.data)
                    if msg.get("t") == "state" and "audio" in msg:
                        seen["sound"] = msg["audio"]
                    elif msg.get("t") == "ls":
                        seen["file list"] = f"{len(msg['entries'])} entries in {msg['path']}"
        print(json.dumps(seen, indent=1))
        assert "picture" in seen, "no picture of the screen"
        fs = {c["name"]: (c["status"] or {}).get("state") for c in d["filesync"]["computers"]}
        print("synced folder:", fs)
        print("SMOKE TEST PASSED")


asyncio.run(main(*sys.argv[1:]))
