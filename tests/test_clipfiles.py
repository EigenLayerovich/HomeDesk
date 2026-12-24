"""
Tests for copying files on one computer and pasting them on another: the real agent and
hub over real connections; only the system clipboard is replaced by a simple stand-in.

    python -m unittest discover tests
"""
import asyncio
import contextlib
import json
import logging
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import aiohttp
from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "hub"), str(ROOT / "agent")]
import agent as agentmod  # noqa: E402
import clipfiles  # noqa: E402
import clipsync  # noqa: E402
import hub as hubmod  # noqa: E402

clipsync.POLL = 0.1
clipfiles.RETRIES = (0.1, 0.1, 0.1)
clipfiles.KEEP_FREE = 0
for name in ("hub", "agent", "agent.clip", "agent.clipfiles", "agent.files"):
    logging.getLogger(name).setLevel(logging.CRITICAL)


class FakeClipboard(clipsync._Clipboard):
    def __init__(self):
        self.n, self.text, self.files, self.hidden = 1, None, [], False

    def counter(self):
        return self.n

    def secret(self):
        return self.hidden

    def read(self):
        return self.text

    def read_files(self):
        return self.files

    def _set(self, text=None, files=(), hidden=False):
        self.n, self.text, self.files, self.hidden = self.n + 1, text, [str(f) for f in files], hidden

    def write(self, text):
        self._set(text=text)

    def write_files(self, paths):
        self._set(files=paths)

    def copy_files(self, *paths):             # what Finder does: the files, plus their names as text
        self._set(files=paths, text="\n".join(os.path.basename(p) for p in paths))


class ClipFilesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="hdclip")
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(clipfiles, "CACHE", self.dir / "cache")
        p.start()
        self.addCleanup(p.stop)
        self.cfg = hubmod.Config(self.dir / "hub.json")
        self.cfg.set_password("correct-horse-battery")
        self.cfg.data["settings"]["file_sync"] = False       # only the clipboard here
        app = hubmod.make_app(self.cfg)
        self.hub = app["hub"]
        self.runner = web.AppRunner(app, shutdown_timeout=0.2)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        self.tasks = {}
        self.a, self.b = await self.computer("Mac"), await self.computer("Lenovo")
        self.src = self.dir / "Documents"
        self.src.mkdir()

    async def asyncTearDown(self):
        for a in list(self.tasks):
            await self.disconnect(a)
        await self.runner.cleanup()

    async def computer(self, name):
        token = self.cfg.add_device(name)
        self.cfg.save()
        a = agentmod.Agent(self.url, token, self.dir / f"sync-{name}")
        a.id, a.cb = token.split(".")[0], FakeClipboard()
        a.clip.cb = a.cb
        await self.connect(a)
        return a

    async def connect(self, a):
        a.loop = asyncio.get_running_loop()
        self.tasks[a] = asyncio.create_task(a.session(None))
        await self.until(lambda: a.clip.running)
        await asyncio.sleep(0.15)

    async def disconnect(self, a):
        t = self.tasks.pop(a)
        t.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await t

    async def until(self, cond, timeout=10):
        for _ in range(int(timeout / 0.03)):
            if cond():
                return
            await asyncio.sleep(0.03)
        self.fail(f"timed out; hub clipboard: { {k: v for k, v in self.hub.clip.items() if k != 'top'} }")

    def state(self, a):
        return self.hub.clip.get("states", {}).get(a.id, {}).get("state")

    def file(self, rel, data):
        p = self.src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
        return p

    async def browser(self):
        s = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        self.addAsyncCleanup(s.close)
        await s.post(self.url + "/api/login", json={"password": "correct-horse-battery"})
        return s

    @contextlib.contextmanager
    def slow(self, after=1):
        """Transfers stop after a few pieces until the event is set."""
        go, real = asyncio.Event(), clipfiles.stream

        async def stream(items, start):
            n = 0
            async for part in real(items, start):
                n += 1
                if n > after:
                    await go.wait()
                yield part
        with mock.patch.object(clipfiles, "stream", stream):
            yield go
            go.set()

    # ----------------------------------------------------------------------- #
    async def test_files_and_folders(self):
        c = await self.computer("Office")
        big = os.urandom(3_000_000)
        one = self.file("Отчёт «ü».pdf", big)
        self.file("Trip/day 1/photo.jpg", "jpeg")
        self.file("Trip/empty.txt", "")
        (self.src / "Trip/nothing here").mkdir()
        os.symlink("/etc/passwd", self.src / "Trip/link")
        script = self.file("run.sh", "#!/bin/sh")
        script.chmod(0o755)
        os.utime(one, (1_600_000_000, 1_600_000_000))
        self.a.cb.copy_files(one, self.src / "Trip", script)
        for x in (self.b, c):
            await self.until(lambda: self.state(x) == "ready")
            got = [Path(p) for p in x.cb.files]
            self.assertEqual([p.name for p in got], [one.name, "Trip", "run.sh"])
            self.assertEqual(got[0].read_bytes(), big)
            self.assertEqual(int(got[0].stat().st_mtime), 1_600_000_000)
            self.assertEqual(sorted(p.relative_to(got[1]).as_posix() for p in got[1].rglob("*")),
                             ["day 1", "day 1/photo.jpg", "empty.txt", "nothing here"])
            self.assertTrue(os.access(got[2], os.X_OK))
            self.assertIsNone(x.cb.text, "file names must not arrive as text")
        first = self.hub.clip
        await asyncio.sleep(0.5)                               # no echo from the receivers
        self.assertIs(self.hub.clip, first)
        self.assertEqual(first["from"], "Mac")
        self.assertEqual(self.a.cb.files[0], str(one))

    async def test_changed_file_is_sent_again_and_text_still_works(self):
        f = self.file("a.txt", "v1")
        self.a.cb.copy_files(f)
        await self.until(lambda: self.state(self.b) == "ready")
        f.write_text("version 2")
        self.a.cb.copy_files(f)
        await self.until(lambda: self.b.cb.files and Path(self.b.cb.files[0]).read_text() == "version 2")
        self.b.cb.write("hello")
        await self.until(lambda: self.a.cb.text == "hello")
        self.a.cb.copy_files(f)                                # the same file again, after something else
        await self.until(lambda: self.b.cb.files)

    async def test_newer_copy_wins_over_a_running_transfer(self):
        f = self.file("big.bin", os.urandom(2_000_000))
        with self.slow():
            self.a.cb.copy_files(f)
            await self.until(lambda: self.state(self.b) == "loading")
            self.a.cb.write("copied later on the Mac")
            await self.until(lambda: self.b.cb.text == "copied later on the Mac")
        await asyncio.sleep(0.5)
        self.assertEqual((self.b.cb.text, self.b.cb.files), ("copied later on the Mac", []))
        with self.slow():
            self.a.cb.copy_files(f)
            await self.until(lambda: self.state(self.b) == "loading")
            self.b.cb.write("copied on the Lenovo")
            await self.until(lambda: self.a.cb.text == "copied on the Lenovo")
        await asyncio.sleep(0.5)
        self.assertEqual((self.b.cb.text, self.b.cb.files), ("copied on the Lenovo", []))
        with self.slow():                                      # a password isn't shared, but must survive too
            self.a.cb.copy_files(f)
            await self.until(lambda: self.state(self.b) == "loading")
            self.b.cb._set(text="hunter2", hidden=True)
        await self.until(lambda: self.state(self.b) == "skipped")
        self.assertEqual(self.b.cb.text, "hunter2")
        await self.until(lambda: not any(clipfiles.CACHE.iterdir()))   # and nothing is left lying around

    async def test_big_copies_wait_for_permission(self):
        s = await self.browser()
        with mock.patch.object(clipfiles, "AUTO_BYTES", 1000):
            self.a.cb.copy_files(self.file("film.mov", os.urandom(5000)))
            await self.until(lambda: self.hub.clip.get("kind") == "files")
            await asyncio.sleep(0.4)
            self.assertEqual(self.b.cb.files, [])
            info = (await (await s.get(self.url + "/api/devices")).json())["clipboard"]
            self.assertTrue(info["held"])
            r = await s.post(self.url + "/api/clipboard/files", json={"id": "something else"})
            self.assertEqual(r.status, 409)
            r = await s.post(self.url + "/api/clipboard/files", json={"id": info["id"]}, headers={"Origin": "https://evil.example"})
            self.assertEqual(r.status, 403)
            r = await s.post(self.url + "/api/clipboard/files", json={"id": info["id"]})
            self.assertEqual((await r.json())["computers"], 1)
            await self.until(lambda: self.state(self.b) == "ready")
        async with aiohttp.ClientSession() as stranger:
            r = await stranger.post(self.url + "/api/clipboard/files", json={"id": info["id"]})
            self.assertEqual(r.status, 401)

    async def test_interruption_continues_where_it_stopped(self):
        paths = [self.file(f"{i}.bin", os.urandom(200_000)) for i in range(6)]
        starts, real = [], clipfiles.stream

        async def flaky(items, start):
            starts.append(start)
            n = 0
            async for part in real(items, start):
                n += 1
                if len(starts) < 3 and n == 5:
                    raise OSError("Wi-Fi went away")
                yield part
        with mock.patch.object(clipfiles, "stream", flaky):
            self.a.cb.copy_files(*paths)
            await self.until(lambda: self.state(self.b) == "ready")
        self.assertEqual(len(starts), 3)
        self.assertEqual(starts, sorted(set(starts)), "completed files were sent twice")
        self.assertEqual([Path(p).read_bytes() for p in self.b.cb.files], [p.read_bytes() for p in paths])

    async def test_reconnecting_computer_gets_the_files(self):
        with self.slow():
            self.a.cb.copy_files(self.file("x.bin", os.urandom(600_000)))
            await self.until(lambda: self.state(self.b) == "loading")
            await self.disconnect(self.b)
            await self.until(lambda: not self.hub.devices[self.b.id].online)
        await self.connect(self.b)
        await self.until(lambda: self.state(self.b) == "ready")

    async def test_failure_is_reported_and_copying_again_retries(self):
        f = self.file("a.txt", "data")
        with mock.patch.object(clipfiles.Receiver, "read", side_effect=OSError(28, "No space left on device")):
            self.a.cb.copy_files(f)
            await self.until(lambda: self.state(self.b) == "failed")
        self.assertIn("No space left", self.hub.clip["states"][self.b.id]["msg"])
        self.a.cb.copy_files(f)
        await self.until(lambda: self.state(self.b) == "ready")

    async def test_unreadable_folder_explains_itself(self):
        self.file("Private/x", "x")
        with mock.patch.object(clipfiles.os, "scandir", side_effect=PermissionError(1, "Operation not permitted", "/Private")):
            self.a.cb.copy_files(self.src / "Private")
            await self.until(lambda: self.hub.clip.get("error"))
        self.assertIn("isn't allowed to read /Private", self.hub.clip["error"])
        self.assertEqual(self.b.cb.files, [])

    async def test_paused_and_switched_off(self):
        s = await self.browser()
        await s.post(self.url + "/api/settings", json={"file_sync_pause": {"id": self.b.id, "paused": True}})
        f = self.file("a.txt", "data")
        self.a.cb.copy_files(f)
        await self.until(lambda: self.hub.clip.get("kind") == "files")
        await asyncio.sleep(0.3)
        self.assertIsNone(self.state(self.b))
        before = self.hub.clip
        self.b.cb.copy_files(f)
        await asyncio.sleep(0.4)
        self.assertIs(self.hub.clip, before)
        await s.post(self.url + "/api/settings", json={"file_sync_pause": {"id": self.b.id, "paused": False}, "clipboard_sync": False})
        self.a.cb.copy_files(f)
        await asyncio.sleep(0.4)
        self.assertEqual(self.hub.clip, {})

    async def test_received_files_are_removed_after_a_day(self):
        for name, age in (("old", 25), ("recent", 23)):
            (clipfiles.CACHE / name).mkdir(parents=True)
            (clipfiles.CACHE / name / "f.txt").write_text("x")
            t = clipfiles.time.time() - age * 3600
            os.utime(clipfiles.CACHE / name, (t, t))
        await self.disconnect(self.b)
        await self.connect(self.b)
        await self.until(lambda: not (clipfiles.CACHE / "old").exists())
        self.assertTrue((clipfiles.CACHE / "recent/f.txt").exists())

    async def test_same_name_from_two_folders(self):
        self.a.cb.copy_files(self.file("x/a.txt", "1"), self.file("y/A.txt", "2"))
        await self.until(lambda: self.state(self.b) == "ready")
        self.assertEqual([Path(p).name for p in self.b.cb.files], ["a.txt", "A (2).txt"])

    async def test_only_the_other_computers_can_fetch(self):
        self.a.cb.copy_files(self.file("a.txt", "secret"))
        await self.until(lambda: self.state(self.b) == "ready")
        cid = self.hub.clip["id"]
        async with aiohttp.ClientSession() as s:
            for url, headers, status in (
                    (f"/api/clip/files/{cid}", {}, 401),
                    (f"/api/clip/files/{cid}", {"Authorization": "Bearer x.y"}, 401),
                    ("/api/clip/files/older", self.b.clipfiles.headers, 410),
                    (f"/api/clip/files/{cid}", self.b.clipfiles.headers, 200)):
                self.assertEqual((await s.get(self.url + url, headers=headers)).status, status, url)

    async def test_hostile_streams(self):
        def packet(h, data=b""):
            raw = json.dumps(h).encode()
            return struct.pack(">I", len(raw)) + raw + data

        async def receive(*parts, limit=1000):
            r = aiohttp.StreamReader(mock.Mock(_reading_paused=False), 2 ** 16, loop=asyncio.get_running_loop())
            r.feed_data(b"".join(parts))
            r.feed_eof()
            folder = self.dir / "in"
            folder.mkdir(exist_ok=True)
            await clipfiles.Receiver(folder, lambda n: None).read(r, limit)
        f = {"dir": False, "size": 1, "mtime": 0}
        for path in ("../evil", "/etc/evil", "a/../../evil", "", ".", "a//b", "x\0y"):
            with self.assertRaises(ValueError, msg=path):
                await receive(packet({**f, "path": path}, b"x"), packet({"end": True}))
        with self.assertRaises(ValueError):                    # damaged
            await receive(packet({**f, "path": "ok"}, b"x"), packet({"end": True, "sha256": "0" * 64}))
        with self.assertRaises(ValueError):                    # more than announced
            await receive(packet({**f, "path": "huge", "size": 5000}, b"x" * 5000))
        with self.assertRaises(ConnectionError):               # cut off: no half file remains
            await receive(packet({**f, "path": "half", "size": 500}, b"x" * 100))
        self.assertFalse((self.dir / "in/half").exists())
        self.assertFalse(list(self.dir.glob("evil*")))


if __name__ == "__main__":
    unittest.main()
