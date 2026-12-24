"""
HomeDesk agent: copy files on one computer, paste them on another.

When files or folders are copied in Finder/Explorer, this computer offers them to the
others (names and sizes only). Each of them fetches the contents through the hub right
away into a private cache and then puts the local copies on its own clipboard, so a
normal paste in Finder/Explorer works.

* Up to AUTO_BYTES this happens by itself. Bigger copies wait until "Send anyway" is
  tapped on the phone: most big copies are only meant for the same computer.
* If something else is copied on the receiving computer in the meantime, that wins.
* The cache (~/.homedesk/clipboard) is cleaned up after a day.

Stream format, for every item:  [u32 header length][header JSON][file contents]
and finally a header {"end": true, "sha256": ...} covering all file contents sent.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import shutil
import struct
import sys
import time
from pathlib import Path

import aiohttp

from filesync import CHUNK, WIN_RESERVED, is_link, valid_path

log = logging.getLogger("agent.clipfiles")
IS_WIN = sys.platform.startswith("win")

CACHE = Path.home() / ".homedesk" / "clipboard"
AUTO_BYTES = 200 * 1024 * 1024
MAX_ITEMS = 20_000
LIST_SECONDS = 15
CACHE_HOURS = 24
KEEP_FREE = 500 * 1024 * 1024
RETRIES = (1, 3, 8)


class NotShareable(Exception):
    """Why these files can't be offered to the other computers."""


class Outdated(Exception):
    """Something newer was copied; stop quietly."""


def in_cache(path: str) -> bool:
    root = os.path.normcase(os.path.realpath(CACHE))
    return os.path.normcase(os.path.realpath(path)).startswith(root + os.sep)


# --------------------------------------------------------------------------- #
# Sending side
# --------------------------------------------------------------------------- #
def make_manifest(paths: list[str]) -> dict:
    """List everything inside the copied files and folders (blocking)."""
    items, top, names, total = [], [], set(), 0
    give_up = time.monotonic() + LIST_SECONDS

    def add(full, rel, is_dir, st):
        nonlocal total
        if len(items) >= MAX_ITEMS or time.monotonic() > give_up:
            raise NotShareable("too many files to copy this way; use the synced folder")
        item = {"path": rel, "full": full, "dir": is_dir, "mtime": st.st_mtime, "size": 0 if is_dir else st.st_size}
        if not is_dir and not IS_WIN and st.st_mode & 0o111:
            item["x"] = True
        total += item["size"]
        items.append(item)

    try:
        for full in paths:
            full = os.path.abspath(full)
            if os.path.islink(full) or not (os.path.isfile(full) or os.path.isdir(full)):
                continue
            name = os.path.basename(full.rstrip("\\/")) or "Disk"
            stem, ext = os.path.splitext(name)
            n = 2
            while name.casefold() in names:         # same name from two folders (search results)
                name, n = f"{stem} ({n}){ext}", n + 1
            names.add(name.casefold())
            is_dir = os.path.isdir(full)
            if not is_dir:
                open(full, "rb").close()            # macOS only refuses protected folders when we really read
            add(full, name, is_dir, os.stat(full))
            top.append({"name": name, "path": full, "dir": is_dir})
            stack = [(full, name)] if is_dir else []
            while stack:
                folder, rel = stack.pop()
                for e in sorted(os.scandir(folder), key=lambda e: e.name):
                    if is_link(e) or e.name in (".DS_Store", "Thumbs.db", "desktop.ini"):
                        continue
                    child = f"{rel}/{e.name}"
                    if e.is_dir(follow_symlinks=False):
                        add(e.path, child, True, e.stat(follow_symlinks=False))
                        stack.append((e.path, child))
                    elif e.is_file(follow_symlinks=False):
                        add(e.path, child, False, os.stat(e.path))
    except OSError as e:
        what = "isn't allowed to read" if isinstance(e, PermissionError) else "can't read"
        raise NotShareable(f"HomeDesk {what} {e.filename or 'these files'}") from e
    if not items:
        raise NotShareable("there is nothing to copy (links aren't supported)")
    fingerprint = json.dumps([[i["full"], i["size"], i["mtime"]] for i in items])
    return {"id": hashlib.sha256(fingerprint.encode("utf-8", "surrogatepass")).hexdigest()[:20],
            "items": items, "top": top, "size": total, "files": sum(not i["dir"] for i in items)}


async def stream(items: list[dict], start: int):
    """The wire format above, beginning with item number `start`."""
    digest = hashlib.sha256()

    def header(h: dict) -> bytes:
        raw = json.dumps(h).encode()
        return struct.pack(">I", len(raw)) + raw
    for item in items[start:]:
        head = header({k: item[k] for k in ("path", "dir", "size", "mtime", "x") if k in item})
        if item["dir"]:
            yield head
            continue
        f = await asyncio.to_thread(open, item["full"], "rb")
        try:
            yield head
            left = item["size"]
            while left:
                data = await asyncio.to_thread(f.read, min(CHUNK, left))
                if not data:
                    raise OSError(f"{item['full']} changed while it was being sent")
                left -= len(data)
                digest.update(data)
                yield data
        finally:
            f.close()
    yield header({"end": True, "sha256": digest.hexdigest()})


# --------------------------------------------------------------------------- #
# Receiving side
# --------------------------------------------------------------------------- #
def local_path(rel: str) -> str:
    """Make a path from another system storable here without leaving the cache folder."""
    if not valid_path("x/" + rel):
        raise ValueError(f"unacceptable path {rel!r}")
    parts = rel.split("/")
    if IS_WIN:
        for i, p in enumerate(parts):
            p = "".join("_" if c in '<>:"|?*\\' or ord(c) < 32 else c for c in p)
            if p[-1] in " .":
                p = p[:-1] + "_"
            if p.split(".")[0].rstrip().lower() in WIN_RESERVED:
                p = "_" + p
            parts[i] = p
    return os.path.join(*parts)


class Receiver:
    """Unpacks a stream into a folder. Can continue after an interruption."""

    def __init__(self, folder: Path, progress):
        self.folder, self.progress = folder, progress
        self.done_items = 0
        self.done_bytes = 0
        self.top: list[str] = []       # what will go on the clipboard

    async def read(self, content: aiohttp.StreamReader, limit: int):
        digest = hashlib.sha256()
        while True:
            (n,) = struct.unpack(">I", await content.readexactly(4))
            if n > 65536:
                raise ValueError("bad stream")
            h = json.loads(await content.readexactly(n))
            if h.get("end"):
                if h.get("sha256") != digest.hexdigest():
                    raise ValueError("the files were damaged on the way")
                return
            rel = local_path(h["path"])
            dest = self.folder / rel
            if h["dir"]:
                dest.mkdir(parents=True, exist_ok=True)
            else:
                if self.done_bytes + h["size"] > limit:
                    raise ValueError("more data than announced")
                dest = await self._file(content, dest, h, digest)
                self.done_bytes += h["size"]
            if "/" not in h["path"]:
                self.top.append(str(dest))
            self.done_items += 1

    async def _file(self, content, dest: Path, h: dict, digest) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        stem, ext = os.path.splitext(dest)
        for n in range(1, 1000):       # two names may become the same here (upper/lower case)
            try:
                f = open(dest, "xb")
                break
            except FileExistsError:
                dest = Path(f"{stem} ({n + 1}){ext}")
        ok = False
        try:
            left = h["size"]
            while left:
                data = await content.read(min(CHUNK, left))
                if not data:
                    raise ConnectionError("transfer was interrupted")
                left -= len(data)
                digest.update(data)
                await asyncio.to_thread(f.write, data)
                self.progress(self.done_bytes + h["size"] - left)
            ok = True
        finally:
            f.close()
            if not ok:
                os.unlink(dest)
        try:
            os.utime(dest, (h["mtime"], h["mtime"]))
            if h.get("x") and not IS_WIN:
                os.chmod(dest, os.stat(dest).st_mode | 0o111)
        except (OSError, ValueError, OverflowError):
            pass
        return dest


def clean_cache():
    """Remove received files that have been lying around for a day."""
    if not CACHE.is_dir():
        return
    for d in CACHE.iterdir():
        try:
            if time.time() - d.stat().st_mtime > CACHE_HOURS * 3600:
                shutil.rmtree(d)
        except OSError as e:
            log.debug("couldn't clean %s: %r", d, e)


# --------------------------------------------------------------------------- #
class ClipFiles:
    """Lives on the agent's event loop. `clip` is the agent's ClipSync."""

    def __init__(self, hub_http: str, token: str, send_json, ssl_ctx, clip):
        self.hub, self.send_json, self.ssl, self.clip = hub_http.rstrip("/"), send_json, ssl_ctx, clip
        self.headers = {"Authorization": f"Bearer {token}"}
        self.offered: dict | None = None        # manifest of what is on our clipboard
        self.fetching: asyncio.Task | None = None
        self.tasks: set[asyncio.Task] = set()

    def _session(self) -> aiohttp.ClientSession:
        return aiohttp.ClientSession(headers=self.headers, timeout=aiohttp.ClientTimeout(
            total=None, connect=15, sock_read=150))

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def start(self):
        self._spawn(self._tidy())

    async def _tidy(self):
        while True:
            await asyncio.to_thread(clean_cache)
            await asyncio.sleep(3600)

    def stop(self):
        for t in list(self.tasks):
            t.cancel()

    def superseded(self):
        """Something newer is on the shared clipboard: stop fetching."""
        if self.fetching:
            self.fetching.cancel()
            self.fetching = None

    def on_message(self, m: dict):
        if m["type"] == "clip_files_offer":
            self.superseded()
            self.fetching = self._spawn(self._fetch(m))
        elif m["type"] == "clip_files_send":
            self._spawn(self._send(m))

    # -- files were copied here ------------------------------------------------ #
    def copied(self, paths: list[str]):
        self.superseded()
        self._spawn(self._offer(paths))

    async def _offer(self, paths: list[str]):
        msg = {"type": "clip_files", "id": secrets.token_hex(10), "size": 0, "files": 0,
               "top": [{"name": os.path.basename(p.rstrip("\\/")) or p} for p in paths[:50]], "count": len(paths)}
        try:
            m = await asyncio.to_thread(make_manifest, paths)
            self.offered = m
            msg.update(id=m["id"], top=m["top"][:50], count=len(m["top"]), size=m["size"], files=m["files"],
                       held=m["size"] > AUTO_BYTES)
            log.info("%d file(s) copied here (%d KB)", m["files"], m["size"] // 1024)
        except NotShareable as e:
            msg["error"] = str(e)
            log.info("Copied files not shared: %s", e)
        self.send_json(msg)

    async def _send(self, m: dict):
        offered = self.offered
        try:
            if not offered or offered["id"] != m.get("id"):
                raise FileNotFoundError("something else was copied")
            body = stream(offered["items"], int(m.get("start") or 0))
            async with self._session() as http, \
                    http.put(f"{self.hub}/api/sync/put/{m['xid']}", data=body, ssl=self.ssl) as r:
                await r.read()
        except (OSError, aiohttp.ClientError, asyncio.TimeoutError) as e:
            log.info("couldn't send copied files: %s", e)
            self.send_json({"type": "sync_send_fail", "xid": m.get("xid"), "gone": isinstance(e, FileNotFoundError)})

    # -- files were copied elsewhere --------------------------------------------- #
    async def _fetch(self, m: dict):
        cid, size, last = m["id"], int(m["size"]), 0.0

        def state(name, **kw):
            self.send_json({"type": "clip_files_state", "id": cid, "state": name, **kw})

        def progress(done):
            nonlocal last
            if time.monotonic() - last > 1:
                last = time.monotonic()
                state("loading", done=done)
        folder = None
        try:
            if not valid_path(cid) or "/" in cid:
                return
            marker = self.clip.version              # to notice if the user copies something meanwhile
            state("loading", done=0)
            CACHE.mkdir(parents=True, exist_ok=True)
            if not IS_WIN:
                os.chmod(CACHE, 0o700)
            if shutil.disk_usage(CACHE).free < size + KEEP_FREE:
                raise ValueError("not enough free disk space")
            folder = CACHE / f"{cid}-{secrets.token_hex(3)}"
            folder.mkdir()
            rx = Receiver(folder, progress)
            for delay in (*RETRIES, None):
                try:
                    async with self._session() as http, \
                            http.get(f"{self.hub}/api/clip/files/{cid}?start={rx.done_items}", ssl=self.ssl) as r:
                        if r.status == 410:
                            raise Outdated()
                        if r.status != 200:
                            raise ConnectionError("the other computer can't be reached")
                        await rx.read(r.content, size)
                    break
                except (aiohttp.ClientError, ConnectionError, asyncio.IncompleteReadError, asyncio.TimeoutError) as e:
                    if delay is None:
                        raise ConnectionError("the connection was interrupted") from e
                    log.info("copied files: %r; trying again", e)
                    await asyncio.sleep(delay)
            received, folder = folder, None         # from here on the clipboard may refer to it
            if await asyncio.to_thread(self.clip.apply_files, rx.top, marker):
                state("ready")
                log.info("%d copied item(s) from another computer are ready to paste", len(rx.top))
            else:
                folder = received
                state("skipped")
        except Outdated:
            pass
        except (OSError, ValueError, KeyError) as e:
            log.warning("couldn't receive copied files: %s", e)
            state("failed", msg=getattr(e, "strerror", None) or str(e))
        finally:
            if folder:
                shutil.rmtree(folder, ignore_errors=True)
