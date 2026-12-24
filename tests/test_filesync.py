"""
Tests for the synced folder: a real hub, real HTTP/WebSocket connections and several
"computers" (the agent's sync engine with a temporary folder each).

    python -m unittest discover tests
"""
import asyncio
import contextlib
import hashlib
import json
import logging
import os
import random
import shutil
import sys
import tempfile
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

import aiohttp
from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "hub"), str(ROOT / "agent")]
import filesync  # noqa: E402
import hub as hubmod  # noqa: E402

filesync.SETTLE, filesync.SCAN_ACTIVE, filesync.SCAN_IDLE = 0.25, 0.15, 0.15
filesync.KEEP_FREE = 0
logging.getLogger("hub").setLevel(logging.ERROR)
logging.getLogger("agent.files").setLevel(logging.ERROR)


class Computer:
    """The parts of agent.py that matter here: one hub connection and a FileSync."""

    def __init__(self, url, name, token, root):
        self.url, self.name, self.token, self.root = url, name, token, Path(root)
        self.sync = filesync.FileSync(url, token, self.send, None, self.root)
        self.task, self.out, self.sent_requests = None, None, []

    def send(self, obj):
        self.out.put_nowait(json.dumps(obj))

    async def connect(self):
        up = asyncio.Event()
        self.task = asyncio.create_task(self._session(up))
        await asyncio.wait_for(up.wait(), 10)

    async def _session(self, up):
        async with aiohttp.ClientSession() as http, http.ws_connect(self.url + "/ws/agent", max_msg_size=2 ** 26) as ws:
            await ws.send_json({"type": "hello", "token": self.token, "os": "test"})
            assert (await ws.receive_json())["type"] == "welcome"
            self.out = asyncio.Queue()

            async def pump():
                while True:
                    await ws.send_str(await self.out.get())
            p = asyncio.create_task(pump())
            try:
                async for msg in ws:
                    m = json.loads(msg.data)
                    if m["type"] == "sync_on":
                        self.sync.start(self.name) if m["on"] else self.sync.stop()
                        up.set()
                    elif m["type"].startswith("sync_"):
                        if m["type"] == "sync_send":
                            self.sent_requests.append(m)
                        self.sync.on_message(m)
            finally:
                p.cancel()
                self.sync.stop()

    async def disconnect(self):
        self.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.task
        await asyncio.get_running_loop().run_in_executor(self.sync.pool, lambda: None)

    # what the user does
    def write(self, rel, data):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
        return p

    def read(self, rel):
        return (self.root / rel).read_bytes().decode()

    def files(self):
        return {unicodedata.normalize("NFC", p.relative_to(self.root).as_posix()): p.read_bytes()
                for p in self.root.rglob("*") if p.is_file() and filesync.INTERNAL not in p.parts}

    def trash(self):
        return [p.read_bytes() for p in (self.root / filesync.INTERNAL / "trash").rglob("*") if p.is_file()]

    @property
    def status(self):
        return self.sync.last_status or {}


class SyncTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="hdsync"))
        self.computers = []
        cfg = hubmod.Config(self.dir / "hub.json")
        cfg.set_password("correct-horse-battery")
        cfg.save()
        self.cfg = cfg
        await self.start_hub()

    async def start_hub(self, port=0):
        app = hubmod.make_app(self.cfg)
        self.hub = app["hub"]
        self.runner = web.AppRunner(app, shutdown_timeout=0.2)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", port)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"

    async def asyncTearDown(self):
        for c in self.computers:
            if c.task:
                await c.disconnect()
        await self.runner.cleanup()
        shutil.rmtree(self.dir, ignore_errors=True)

    async def computer(self, name, connect=True):
        token = self.cfg.add_device(name)
        self.cfg.save()
        c = Computer(self.url, name, token, self.dir / name)
        c.id = token.split(".")[0]
        self.computers.append(c)
        if connect:
            await c.connect()
            await self.until(c.root.exists, "the folder to be created")
        return c

    async def until(self, cond, msg="condition", timeout=20):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with contextlib.suppress(FileNotFoundError):
                if cond():
                    return
            await asyncio.sleep(0.05)
        self.fail(f"timed out waiting for {msg}\n" + "\n".join(
            f"{c.name}: {sorted(c.files()) if c.root.exists() else None} {c.status}" for c in self.computers))

    async def settle(self, *cs, timeout=40):
        """Wait until all computers are idle and identical, and stay that way."""
        cs = cs or self.computers
        await self.until(lambda: all(c.status.get("state") == "ok" for c in cs)
                         and all(c.files() == cs[0].files() for c in cs), "identical folders", timeout)
        await asyncio.sleep(1.0)
        await self.until(lambda: all(c.status.get("state") == "ok" for c in cs)
                         and all(c.files() == cs[0].files() for c in cs), "stable folders", timeout)

    # ----------------------------------------------------------------------- #
    async def test_new_changed_and_deleted_files(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo")
        big = os.urandom(20_000_000)
        a.write("notes.txt", "v1")
        a.write("Work/2026/report.docx", b"\x00\x01binary")
        a.write("empty.txt", "")
        a.write(unicodedata.normalize("NFD", "Отчёт é.txt"), "accents")
        a.write("big.bin", big)
        os.utime(a.root / "notes.txt", (1_600_000_000, 1_600_000_000))
        await self.settle()
        self.assertEqual(len(b.files()), 5)
        self.assertEqual(b.files()["big.bin"], big)
        self.assertEqual(int((b.root / "notes.txt").stat().st_mtime), 1_600_000_000)
        b.write("notes.txt", "v2 from Lenovo")
        await self.until(lambda: a.read("notes.txt") == "v2 from Lenovo")
        self.assertIn(b"v1", a.trash())
        shutil.rmtree(b.root / "Work")
        await self.until(lambda: not (a.root / "Work").exists(), "folder removed")
        self.assertIn(b"\x00\x01binary", a.trash())
        await self.settle()
        self.assertFalse([n for n in a.files() if "conflict" in n])

    async def test_conflict_keeps_both(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo")
        a.write("plan.txt", "original")
        await self.settle()
        await a.disconnect()
        a.write("plan.txt", "edited on Mac")
        b.write("plan.txt", "edited on Lenovo")
        await self.until(lambda: self.hub.sync_index.get("plan.txt")["size"] == 16)
        await a.connect()
        await self.settle()
        self.assertEqual(a.read("plan.txt"), "edited on Lenovo")
        copies = [n for n in a.files() if n.startswith("plan (conflict, Mac, ") and n.endswith(").txt")]
        self.assertEqual(len(copies), 1, a.files())
        self.assertEqual(a.read(copies[0]), "edited on Mac")

    async def test_outdated_changes_are_refused(self):
        """Two proposals based on the same version: only the first is accepted."""
        a, b = await self.computer("Mac", connect=False), await self.computer("Lenovo", connect=False)
        put = lambda c, **kw: self.hub.sync_index.put_many(c.id, [dict({"path": "x", "size": 1, "mtime": 0}, **kw)])[0][0]
        first = put(a, base=0, hash="a" * 64)
        self.assertTrue(first["ok"])
        self.assertFalse(put(b, base=0, hash="b" * 64)["ok"])
        self.assertTrue(put(b, base=first["entry"]["rev"], hash="b" * 64)["ok"])
        self.assertFalse(put(a, base=first["entry"]["rev"], hash="c" * 64)["ok"])
        self.assertFalse(put(a, base=first["entry"]["rev"], deleted=True)["ok"])
        self.assertEqual(self.hub.sync_index.get("x")["hash"], "b" * 64)

    async def test_same_edit_and_touch_are_not_conflicts(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo")
        a.write("x.txt", "one")
        a.write("y.txt", "one")
        await self.settle()
        await a.disconnect()
        a.write("x.txt", "same")
        b.write("x.txt", "same")
        os.utime(a.root / "y.txt")              # only touched on the Mac...
        b.write("y.txt", "changed")             # ...really changed on the Lenovo
        await self.until(lambda: self.hub.sync_index.get("y.txt")["size"] == 7)
        await a.connect()
        await self.settle()
        self.assertEqual(a.files(), {"x.txt": b"same", "y.txt": b"changed"})

    async def test_edit_beats_delete(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo")
        for n in ("one.txt", "two.txt"):
            a.write(n, "original")
        await self.settle()
        await a.disconnect()
        a.write("one.txt", "edited while away")
        (a.root / "two.txt").unlink()
        (b.root / "one.txt").unlink()
        b.write("two.txt", "edited at home")
        await self.until(lambda: self.hub.sync_index.get("one.txt")["deleted"] and self.hub.sync_index.get("two.txt")["size"] == 14)
        await a.connect()
        await self.settle()
        self.assertEqual(b.files(), {"one.txt": b"edited while away", "two.txt": b"edited at home"})

    async def test_offline_computer_catches_up(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo")
        for i in range(30):
            a.write(f"d/{i}.txt", f"file {i}")
        await self.settle()
        await b.disconnect()
        for i in range(10):
            (a.root / f"d/{i}.txt").unlink()
        a.write("d/11.txt", "changed")
        a.write("new.txt", "new")
        await self.until(lambda: self.hub.sync_index.totals()[0] == 21)
        await b.connect()
        await self.settle()
        self.assertEqual(len(b.files()), 21)

    @unittest.skipIf(sys.platform == "win32", "Windows doesn't let the folder be moved while it is in use")
    async def test_removed_folder_is_refilled_not_deleted_everywhere(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo")
        for i in range(5):
            a.write(f"{i}.txt", str(i))
        await self.settle()
        a.root.rename(self.dir / "in the Finder trash")
        await self.settle()
        self.assertEqual(len(b.files()), 5)
        self.assertEqual(b.trash(), [])

    async def test_folder_removed_while_offline(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo")
        a.write("keep.txt", "keep")
        await self.settle()
        await a.disconnect()
        shutil.rmtree(a.root)
        await a.connect()
        await self.settle()
        self.assertEqual(b.files(), {"keep.txt": b"keep"})

    async def test_unreadable_folder_is_not_a_deletion(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo")
        a.write("Private/secret.txt", "s")
        a.write("ok.txt", "ok")
        await self.settle()
        real = os.scandir

        def denied(path):
            if str(path).startswith(str(a.root)) and str(path).endswith("Private"):
                raise PermissionError(13, "Permission denied")
            return real(path)
        with mock.patch.object(filesync.os, "scandir", denied):
            await asyncio.sleep(1.5)
            self.assertIn("Private", [p["path"] for p in a.status["problems"]])
        self.assertIn("Private/secret.txt", b.files())
        self.assertFalse(self.hub.sync_index.get("Private/secret.txt")["deleted"])

    async def test_lost_hub_index_merges_without_deleting(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo")
        for i in range(5):
            a.write(f"{i}.txt", str(i))
        await self.settle()
        for c in (a, b):
            await c.disconnect()
        await self.runner.cleanup()
        for f in self.dir.glob("hub-sync.db*"):
            f.unlink()
        a.write("only on mac.txt", "m")
        (b.root / "4.txt").unlink()
        await self.start_hub(self.port)
        await a.connect()
        await b.connect()
        await self.settle()
        self.assertEqual(len(a.files()), 6)

    async def test_rename_needs_no_transfer(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo")
        a.write("Videos/holiday.mov", os.urandom(3_000_000))
        await self.settle()
        n = len(a.sent_requests)
        (a.root / "Videos").rename(a.root / "Films")
        await self.settle()
        self.assertEqual(list(b.files()), ["Films/holiday.mov"])
        self.assertEqual(len(a.sent_requests), n, "content was sent again for a rename")

    async def test_waits_for_source_and_other_holders_help(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo")
        c = await self.computer("Office", connect=False)
        with mock.patch.object(b.sync, "_schedule", lambda wants: None):   # b learns of it but has no time to fetch
            a.write("late.txt", "late")
            await self.until(lambda: self.hub.sync_index.get("late.txt"))
            await a.disconnect()
        await self.until(lambda: b.status.get("state") == "waiting", "b waiting")
        self.assertNotIn("late.txt", b.files())
        await a.connect()
        await self.until(lambda: b.files() == {"late.txt": b"late"})
        await asyncio.sleep(0.5)
        await a.disconnect()
        await c.connect()                                                  # b now provides it instead of a
        await self.until(lambda: c.files() == {"late.txt": b"late"})

    async def test_interrupted_transfer_resumes(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo", connect=False)
        data = os.urandom(5_000_000)
        a.write("movie.bin", data)
        await self.until(lambda: self.hub.sync_index.get("movie.bin"))
        h = hashlib.sha256(data).hexdigest()
        (b.root / ".homedesk/tmp").mkdir(parents=True)
        (b.root / f".homedesk/tmp/{h}.part").write_bytes(data[:3_000_000])
        await b.connect()
        await self.settle()
        self.assertEqual([m["offset"] for m in a.sent_requests], [3_000_000])
        self.assertEqual(b.files()["movie.bin"], data)

    async def test_damaged_transfer_never_appears(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo", connect=False)
        data = os.urandom(2_000_000)
        a.write("doc.bin", data)
        await self.until(lambda: self.hub.sync_index.get("doc.bin"))
        h = hashlib.sha256(data).hexdigest()
        (b.root / ".homedesk/tmp").mkdir(parents=True)
        (b.root / f".homedesk/tmp/{h}.part").write_bytes(b"garbage" * 1000)
        await b.connect()
        await self.until(lambda: "doc.bin" in b.files())
        self.assertEqual(b.files()["doc.bin"], data)

    async def test_half_written_files_wait(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo")
        for i in range(12):
            with open(a.root / "export.csv", "ab") as f:
                f.write(b"row\n" * 1000)
            await asyncio.sleep(0.12)
            self.assertIsNone(self.hub.sync_index.get("export.csv"))
        await self.settle()
        self.assertEqual(len(b.files()["export.csv"]), 48000)
        self.assertEqual(self.hub.sync_index.seq, 1)

    async def test_upper_and_lower_case(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo")
        a.write("Readme.txt", "hello")
        await self.settle()
        (a.root / "Readme.txt").rename(a.root / "README.txt")
        await self.settle()
        self.assertEqual(b.files(), {"README.txt": b"hello"})
        (self.dir / "CaSe").touch()
        if (self.dir / "case").exists():       # Windows, macOS: there is only one such file, so this can't happen
            return
        b.write("readme.txt", "another file, same name to Windows and macOS")
        await self.settle()
        names = [n for n in a.files() if n != "README.txt"]
        self.assertEqual(len(names), 1)
        self.assertTrue(names[0].startswith("readme (conflict, Lenovo"), names)

    async def test_ignored_and_links(self):
        a, b = await self.computer("Mac"), await self.computer("Lenovo")
        for n in (".DS_Store", "~$report.docx", "video.crdownload", "Sub/Thumbs.db"):
            a.write(n, "junk")
        (self.dir / "outside.txt").write_text("private")
        (a.root / "link.txt").symlink_to(self.dir / "outside.txt")
        (a.root / "home").symlink_to(self.dir)
        a.write("real.txt", "real")
        await self.settle_names(b, {"real.txt"})
        await asyncio.sleep(1)
        self.assertEqual(set(b.files()), {"real.txt"})

    async def settle_names(self, c, names):
        await self.until(lambda: set(c.files()) == names, f"{names} on {c.name}")

    async def test_paths_cannot_escape(self):
        a = await self.computer("Mac")
        evil, h = await self.computer("Evil", connect=False), "0" * 64
        bad = ["../x", "a/../../x", "/etc/x", ".homedesk/state.db", ".HomeDesk/x", "a//b", "a/./b", "", "x\0y"]
        res, _ = self.hub.sync_index.put_many(evil.id, [{"path": p, "base": 0, "hash": h, "size": 1} for p in bad])
        self.assertFalse(any(r["ok"] for r in res))
        for p in bad:                                                  # and the agent checks for itself
            self.assertFalse(filesync.valid_path(p), p)
        (self.dir / "elsewhere").mkdir()
        (a.root / "link").symlink_to(self.dir / "elsewhere")
        await asyncio.sleep(0.5)
        self.hub.sync_index.put_many(evil.id, [{"path": "link/x.txt", "base": 0, "hash": hashlib.sha256(b"").hexdigest(), "size": 0}])
        a.sync.on_message({"type": "sync_update", "entries": [self.hub.sync_index.get("link/x.txt")]})
        await asyncio.sleep(1)
        self.assertEqual(list((self.dir / "elsewhere").iterdir()), [])

    async def test_pause_one_computer(self):
        a, b, c = [await self.computer(n) for n in ("Mac", "Lenovo", "Office")]
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as web_client:
            r = await web_client.post(self.url + "/api/settings", json={"file_sync": False})
            self.assertEqual(r.status, 401)
            await web_client.post(self.url + "/api/login", json={"password": "correct-horse-battery"})
            await web_client.post(self.url + "/api/settings", json={"file_sync_pause": {"id": a.id, "paused": True}})
            b.write("while paused.txt", "x")
            await self.settle(b, c)
            await asyncio.sleep(0.5)
            self.assertEqual(a.files(), {})
            fs = (await (await web_client.get(self.url + "/api/devices")).json())["filesync"]
            self.assertEqual([x["paused"] for x in fs["computers"]], [True, False, False])
            await web_client.post(self.url + "/api/settings", json={"file_sync_pause": {"id": a.id, "paused": False}})
            await self.settle()
            await web_client.post(self.url + "/api/settings", json={"file_sync": False})
            a.write("all off.txt", "x")
            await asyncio.sleep(1)
            self.assertNotIn("all off.txt", b.files())
            await web_client.post(self.url + "/api/settings", json={"file_sync": True})
            await self.settle()
            self.assertIn("all off.txt", b.files())

    async def test_transfer_needs_a_device_token(self):
        a = await self.computer("Mac")
        a.write("f.txt", "secret")
        await self.until(lambda: self.hub.sync_index.get("f.txt"))
        async with aiohttp.ClientSession() as s:
            for headers in ({}, {"Authorization": "Bearer nope.nope"}, {"Authorization": f"Bearer {a.id}.wrong"}):
                r = await s.get(f"{self.url}/api/sync/file?path=f.txt&rev=1", headers=headers)
                self.assertEqual(r.status, 401)
                r = await s.put(f"{self.url}/api/sync/put/abc", data=b"x", headers=headers)
                self.assertEqual(r.status, 401)

    async def test_random_edits_never_lose_anything(self):
        """Three people editing at random, with connections dropping. In the end all folders are
        identical and every version a person left behind exists in a folder or a trash."""
        rnd = random.Random(int(os.environ.get("SEED", 7)))
        cs = [await self.computer(n) for n in ("Mac", "Lenovo", "Office")]
        online = set(cs)
        left_behind = {}      # (computer, path) -> content the user last left there
        names = [f"{d}{n}.txt" for d in ("", "A/", "A/B/") for n in "abcd"]
        for step in range(150):
            c = rnd.choice(cs)
            op, name = rnd.random(), rnd.choice(names)
            p = c.root / name
            if op < 0.55:
                data = f"{c.name} {step} ".encode() * rnd.randint(1, 3000)
                c.write(name, data)
                left_behind[c, name] = data
            elif op < 0.7 and p.exists():
                p.unlink()
                left_behind.pop((c, name), None)
            elif op < 0.8 and p.exists():
                target = c.root / rnd.choice(names)
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    p.rename(target)
                    if (c, name) in left_behind:
                        left_behind[c, target.relative_to(c.root).as_posix()] = left_behind.pop((c, name))
            elif op < 0.9:
                if c in online and len(online) > 1:
                    online.discard(c)
                    await c.disconnect()
                elif c not in online:
                    online.add(c)
                    await c.connect()
            await asyncio.sleep(rnd.choice((0, 0, 0.05, 0.4)))
        for c in cs:
            if c not in online:
                await c.connect()
        await self.settle(timeout=90)
        kept = {hashlib.sha256(d).digest() for c in cs for d in [*c.files().values(), *c.trash()]}
        lost = [(c.name, n) for (c, n), d in left_behind.items() if hashlib.sha256(d).digest() not in kept]
        self.assertEqual(lost, [])


if __name__ == "__main__":
    unittest.main()
