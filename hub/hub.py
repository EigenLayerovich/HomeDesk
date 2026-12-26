#!/usr/bin/env python3
"""
HomeDesk hub: the rendezvous/relay server.

Every computer you want to control runs the *agent*, which dials OUT to this
hub over a WebSocket (so laptops behind hotel Wi-Fi / mobile hotspots need no
port forwarding). Your phone or any browser opens the hub's web app, logs in,
and the hub relays the screen stream and input events between them.

Run it on the always-on machine (e.g. the home Lenovo) or a small VPS.

    python hub.py init                     # set the web login password
    python hub.py add-device "MacBook"     # prints a token for that agent
    python hub.py run --port 8765          # start the hub
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import secrets
import struct
import sys
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

from aiohttp import WSMsgType, web

from syncindex import SyncIndex

VERSION = "1.1.1"
log = logging.getLogger("hub")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
DEFAULT_CONFIG = Path.home() / ".homedesk" / "hub.json"
COOKIE = "hd_session"
SESSION_DAYS = 30
MAX_UPLOAD = 4 * 1024 ** 3  # 4 GiB

# Binary message types (first byte) on the agent <-> hub socket.
B_FRAME = 1   # agent -> hub -> viewer : screen update
B_THUMB = 2   # agent -> hub           : dashboard thumbnail
B_FILE = 3    # hub -> agent           : file upload chunk
B_DOWN = 4    # agent -> hub           : file download chunk
B_AUDIO = 5   # agent -> hub -> viewer : audio packet (Opus or PCM)
B_MIC = 6     # viewer -> hub -> agent : microphone packet (Opus or PCM)
B_CLIP_IMG = 7  # agent <-> hub        : clipboard image: [7][u32 header len][header json][image]
B_VIDEO = 8   # agent -> hub -> viewer : H.264 video frame
MAX_CLIP_IMAGE = 25 * 1024 * 1024


# --------------------------------------------------------------------------- #
# Config / crypto helpers
# --------------------------------------------------------------------------- #
class Config:
    def __init__(self, path: Path):
        self.path = path
        self.data: dict = {}
        self.mtime = 0.0
        if path.exists():
            self.data = json.loads(path.read_text("utf-8"))
            self.mtime = path.stat().st_mtime
        self.data.setdefault("secret", secrets.token_hex(32))
        self.data.setdefault("session_gen", 1)
        self.data.setdefault("devices", {})
        self.data.setdefault("allowed_origins", [])
        self.data.setdefault("settings", {}).setdefault("clipboard_sync", True)
        self.data["settings"].setdefault("file_sync", True)
        self.data["settings"].setdefault("file_sync_paused", [])   # device ids

    def maybe_reload(self) -> None:
        """Pick up devices added/removed with the CLI while the hub is running."""
        try:
            mtime = self.path.stat().st_mtime
            if mtime != self.mtime:
                fresh = json.loads(self.path.read_text("utf-8"))
                self.mtime = mtime
                for k in ("devices", "password_hash", "session_gen"):
                    if k in fresh:
                        self.data[k] = fresh[k]
        except (OSError, ValueError) as e:
            log.warning("Could not reload config: %s", e)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), "utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)
        self.mtime = self.path.stat().st_mtime

    # -- password -------------------------------------------------------- #
    def set_password(self, pw: str) -> None:
        salt = secrets.token_bytes(16)
        h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
        self.data["password_hash"] = f"scrypt${salt.hex()}${h.hex()}"

    def check_password(self, pw: str) -> bool:
        stored = self.data.get("password_hash", "")
        try:
            _, salt, want = stored.split("$")
        except ValueError:
            return False
        h = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(h.hex(), want)

    # -- sessions (stateless signed cookies, survive hub restarts) ------- #
    def _sign(self, payload: str) -> str:
        return hmac.new(bytes.fromhex(self.data["secret"]), payload.encode(), hashlib.sha256).hexdigest()

    def make_session(self) -> str:
        exp = int(time.time()) + SESSION_DAYS * 86400
        payload = f"{exp}.{self.data['session_gen']}.{secrets.token_hex(8)}"
        return f"{payload}.{self._sign(payload)}"

    def check_session(self, token: str | None) -> bool:
        if not token:
            return False
        try:
            exp, gen, nonce, sig = token.split(".")
        except ValueError:
            return False
        payload = f"{exp}.{gen}.{nonce}"
        if not hmac.compare_digest(self._sign(payload), sig):
            return False
        return int(exp) > time.time() and int(gen) == self.data["session_gen"]

    # -- devices ---------------------------------------------------------- #
    def add_device(self, name: str) -> str:
        dev_id = secrets.token_hex(4)
        secret = secrets.token_urlsafe(32)
        self.data["devices"][dev_id] = {
            "name": name,
            "token_hash": hashlib.sha256(secret.encode()).hexdigest(),
            "created": int(time.time()),
        }
        return f"{dev_id}.{secret}"

    def check_device(self, token: str) -> str | None:
        try:
            dev_id, secret = token.split(".", 1)
        except (ValueError, AttributeError):
            return None
        dev = self.data["devices"].get(dev_id)
        if not dev:
            return None
        if hmac.compare_digest(hashlib.sha256(secret.encode()).hexdigest(), dev["token_hash"]):
            return dev_id
        return None


# --------------------------------------------------------------------------- #
# Runtime state
# --------------------------------------------------------------------------- #
class Peer:
    """A WebSocket with a serialized, bounded outgoing queue."""

    def __init__(self, ws: web.WebSocketResponse, label: str, max_queue: int = 200):
        self.ws = ws
        self.label = label
        self.queue: asyncio.Queue = asyncio.Queue()
        self.max_queue = max_queue
        self.task = asyncio.create_task(self._pump())

    async def _pump(self):
        try:
            while True:
                item = await self.queue.get()
                if item is None:
                    break
                if isinstance(item, (bytes, bytearray, memoryview)):
                    await self.ws.send_bytes(bytes(item))
                else:
                    await self.ws.send_str(item)
        except (ConnectionError, RuntimeError, asyncio.CancelledError):
            pass
        except Exception:  # noqa: BLE001
            log.exception("send loop for %s failed", self.label)

    def send(self, item) -> None:
        if self.ws.closed:
            return
        if self.queue.qsize() > self.max_queue:
            log.warning("%s is not keeping up; disconnecting it", self.label)
            asyncio.create_task(self.ws.close())
            return
        if isinstance(item, dict):
            item = json.dumps(item, separators=(",", ":"))
        self.queue.put_nowait(item)

    async def close(self):
        self.queue.put_nowait(None)
        if not self.ws.closed:
            await self.ws.close()


class Download:
    """A computer -> browser file transfer in flight."""

    def __init__(self):
        self.started: asyncio.Future = asyncio.get_running_loop().create_future()
        self.chunks: asyncio.Queue = asyncio.Queue()  # bytes, None (= end) or Exception

    def fail(self, error: str):
        if not self.started.done():
            self.started.set_result({"ok": False, "error": error})
        self.chunks.put_nowait(ConnectionError(error))


def content_disposition(name: str) -> str:
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in name) or "download"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


class SyncTransfer:
    """One file on its way from the computer that has it to one that needs it."""

    def __init__(self, source: str):
        self.source = source
        self.started: asyncio.Future = asyncio.get_running_loop().create_future()  # -> bool
        self.chunks: asyncio.Queue = asyncio.Queue(maxsize=8)   # bytes, None (= end) or Exception
        self.closed = False


class Device:
    def __init__(self, dev_id: str):
        self.id = dev_id
        self.peer: Peer | None = None
        self.info: dict = {}
        self.viewers: dict[int, Peer] = {}
        self.thumb: bytes | None = None
        self.thumb_at = 0.0
        self.thumb_req_at = 0.0
        self.thumb_event = asyncio.Event()
        self.uploads: dict[int, asyncio.Future] = {}
        self.downloads: dict[int, "Download"] = {}
        self.sync_status: dict | None = None
        self.connected_at = 0.0
        self.last_seen = 0.0

    @property
    def online(self) -> bool:
        return self.peer is not None and not self.peer.ws.closed


class Hub:
    def __init__(self, cfg: Config, trust_proxy: bool):
        self.cfg = cfg
        self.trust_proxy = trust_proxy
        self.devices: dict[str, Device] = {}
        self.next_id = 1
        self.login_fail: dict[str, tuple[int, float]] = {}
        self.clip: dict = {}   # latest shared clipboard text: text, hash, from, at
        self.sync_index = SyncIndex(cfg.path.with_name(cfg.path.stem + "-sync.db"))
        self.transfers: dict[str, SyncTransfer] = {}
        self.sync_recent: list[dict] = []   # latest changes, for the phone

    def device_name(self, dev_id: str) -> str:
        return self.cfg.data["devices"].get(dev_id, {}).get("name", dev_id)

    # -- file sync ----------------------------------------------------------- #
    def file_sync_on(self, dev_id: str) -> bool:
        st = self.cfg.data["settings"]
        return bool(st.get("file_sync", True)) and dev_id not in st.get("file_sync_paused", [])

    def sync_peers(self, but: str) -> list[Device]:
        return [d for i, d in self.devices.items() if i != but and d.online and self.file_sync_on(i)]

    def _sync_message(self, d: Device, m: dict):
        t = m["type"]
        if t == "sync_status":
            d.sync_status = m.get("status")
        elif not self.file_sync_on(d.id):
            return
        elif t == "sync_hello":
            entries = self.sync_index.all()
            d.peer.send({"type": "sync_index", "epoch": self.sync_index.epoch, "seq": self.sync_index.seq, "entries": entries})
            for other in self.sync_peers(d.id):   # d may have files they are waiting for
                other.peer.send({"type": "sync_retry"})
        elif t == "sync_put":
            results, changes = self.sync_index.put_many(d.id, m.get("items") or [])
            d.peer.send({"type": "sync_ack", "id": m.get("id"), "results": results})
            if changes:
                for other in self.sync_peers(d.id):
                    other.peer.send({"type": "sync_update", "entries": [e for _, e in changes]})
                name = self.device_name(d.id)
                for what, e in changes[-20:]:
                    self.sync_recent.insert(0, {"what": what, "path": e["path"], "from": name, "at": time.time()})
                del self.sync_recent[20:]
                log.info("Synced folder: %d change(s) from %s", len(changes), name)
        elif t == "sync_have":
            self.sync_index.have(d.id, m.get("items") or [])
        elif t == "sync_send_fail":
            tr = self.transfers.get(m.get("xid"))
            if tr and tr.source == d.id and not tr.started.done():
                tr.started.set_result("gone" if m.get("gone") else "failed")

    def _agent_auth(self, req: web.Request) -> str:
        """Device id for an agent's HTTP request (device token), or 401."""
        scheme, _, token = req.headers.get("Authorization", "").partition(" ")
        dev_id = self.cfg.check_device(token) if scheme == "Bearer" else None
        if not dev_id:
            raise web.HTTPUnauthorized(text="device token required")
        return dev_id

    async def _relay(self, req: web.Request, source: str, ask: dict, length: int | None = None):
        """Ask computer `source` for something and stream its upload as our response.

        Returns (response, "ok"), or (None, reason) if nothing was sent yet."""
        xid = secrets.token_hex(12)
        tr = self.transfers[xid] = SyncTransfer(source)
        resp = None
        try:
            self.devices[source].peer.send(dict(ask, xid=xid))
            try:
                outcome = await asyncio.wait_for(tr.started, 45)
            except asyncio.TimeoutError:
                outcome = "timeout"
            if outcome != "ok":
                return None, outcome
            resp = web.StreamResponse(headers={"Content-Type": "application/octet-stream"})
            if length is not None:
                resp.content_length = length         # a short transfer is then an error
            await resp.prepare(req)
            while (item := await asyncio.wait_for(tr.chunks.get(), 120)) is not None:
                if isinstance(item, Exception):
                    raise item
                await resp.write(item)
            await resp.write_eof()
            return resp, "ok"
        except (ConnectionError, asyncio.TimeoutError) as e:
            log.info("Transfer from %s interrupted: %r", self.device_name(source), e)
            if resp is None:
                return None, "interrupted"
            if req.transport:
                req.transport.close()                # headers are out: break off so it's seen as incomplete
            return resp, "ok"
        finally:
            tr.closed = True
            while not tr.chunks.empty():             # unblock the sender
                tr.chunks.get_nowait()
            del self.transfers[xid]

    async def sync_get(self, req: web.Request):
        """A computer fetches a file's current version; we relay it from one that has it."""
        dev = self._agent_auth(req)
        if not self.file_sync_on(dev):
            raise web.HTTPForbidden(text="file sync is off")
        path = req.query.get("path", "")
        try:
            rev, offset = int(req.query["rev"]), max(0, int(req.query.get("offset", 0)))
        except (KeyError, ValueError):
            raise web.HTTPBadRequest()
        entry = self.sync_index.get(path)
        if not entry or entry["deleted"] or entry["rev"] != rev:
            raise web.HTTPConflict(text="there is a newer version")
        for source in self.sync_index.holders(path):
            d = self.devices.get(source)
            if source == dev or not d or not d.online or not self.file_sync_on(source):
                continue
            resp, outcome = await self._relay(
                req, source, {"type": "sync_send", "path": path, "hash": entry["hash"], "offset": offset},
                entry["size"] - offset)
            if resp is not None:
                return resp
            if outcome == "gone":
                self.sync_index.drop_holder(path, source)
        raise web.HTTPServiceUnavailable(text="no computer with this file is online")

    async def sync_put(self, req: web.Request):
        """The computer that has the file(s) streams them here."""
        dev = self._agent_auth(req)
        tr = self.transfers.get(req.match_info["xid"])
        if not tr or tr.source != dev or tr.started.done():
            raise web.HTTPNotFound()
        tr.started.set_result("ok")
        try:
            async for chunk in req.content.iter_chunked(256 * 1024):
                if tr.closed:
                    raise web.HTTPGone(text="no longer needed")
                await asyncio.wait_for(tr.chunks.put(chunk), 120)
            await asyncio.wait_for(tr.chunks.put(None), 120)
        except web.HTTPException:
            raise
        except BaseException as e:
            if not tr.closed:
                while tr.chunks.full():
                    tr.chunks.get_nowait()
                tr.chunks.put_nowait(ConnectionError(f"sender stopped: {e!r}"))
            raise
        return web.json_response({"ok": True})

    def sync_summary(self) -> dict:
        files, size = self.sync_index.totals()
        st = self.cfg.data["settings"]
        return {"on": bool(st.get("file_sync", True)), "files": files, "bytes": size, "recent": self.sync_recent[:5],
                "computers": [{
                    "id": i, "name": meta["name"], "paused": i in st.get("file_sync_paused", []),
                    "online": bool((d := self.devices.get(i)) and d.online),
                    "status": d.sync_status if d and d.online else None,
                } for i, meta in self.cfg.data["devices"].items()]}

    # -- clipboard sync ---------------------------------------------------- #
    @property
    def clip_sync(self) -> bool:
        return bool(self.cfg.data["settings"].get("clipboard_sync", True))

    def share_clip(self, text: str, origin: str | None, label: str):
        """New clipboard text from one computer (or the phone): copy it to every other computer."""
        if not self.clip_sync or not isinstance(text, str) or not text or len(text) > 1_000_000:
            return
        h = hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8", "surrogatepass")).hexdigest()
        if h == self.clip.get("hash"):
            return
        self.clip = {"kind": "text", "text": text, "hash": h, "from": label, "at": time.time()}
        targets = [d for i, d in self.devices.items() if i != origin and d.online]
        for d in targets:
            d.peer.send({"type": "clip_set", "text": text})
        log.info("Clipboard from %s (%d chars) shared with %d computer(s)", label, len(text), len(targets))

    def share_clip_image(self, data: bytes, header: dict, origin: str | None, label: str):
        """New clipboard image (PNG/JPEG) from a computer or the phone: copy it to every other computer."""
        if not self.clip_sync or not data or len(data) > MAX_CLIP_IMAGE:
            return
        mime = header.get("mime") if header.get("mime") in ("image/png", "image/jpeg") else "image/png"
        h = str(header.get("hash") or "raw:" + hashlib.sha256(data).hexdigest())
        if h == self.clip.get("hash"):
            return
        w, hgt = int(header.get("w") or 0), int(header.get("h") or 0)
        self.clip = {"kind": "image", "image": data, "mime": mime, "w": w, "h": hgt, "hash": h,
                     "from": label, "at": time.time()}
        hdr = json.dumps({"hash": h, "mime": mime, "w": w, "h": hgt}).encode()
        packet = struct.pack(">BI", B_CLIP_IMG, len(hdr)) + hdr + data
        targets = [d for i, d in self.devices.items() if i != origin and d.online]
        for d in targets:
            d.peer.send(packet)
        log.info("Clipboard image from %s (%dx%d, %d KB) shared with %d computer(s)",
                 label, w, hgt, len(data) // 1024, len(targets))

    # Copied files: self.clip holds names and sizes only; the contents are relayed on request.
    def clip_paused(self, dev_id: str) -> bool:
        """"Pause" on the phone is about saving data, so it covers copied files too."""
        return dev_id in self.cfg.data["settings"].get("file_sync_paused", [])

    def _clip_files_message(self, d: Device, m: dict):
        c, cid = self.clip, str(m.get("id"))
        same = c.get("kind") == "files" and c["id"] == cid
        if m["type"] == "clip_files_state":
            if same and d.id != c["source"]:
                c["states"][d.id] = {k: m.get(k) for k in ("state", "done", "msg")}
                if m.get("state") in ("ready", "failed"):
                    log.info("Copied files on %s: %s %s", self.device_name(d.id), m["state"], m.get("msg") or "")
        elif m["type"] == "clip_files" and self.clip_sync and not self.clip_paused(d.id):
            if not (same and c["source"] == d.id):
                self.clip = {"kind": "files", "hash": "files:" + cid, "id": cid, "source": d.id,
                             "top": (m.get("top") or [])[:50], "count": int(m.get("count") or 0),
                             "files": int(m.get("files") or 0), "size": int(m.get("size") or 0),
                             "error": m.get("error"), "open": not m.get("held") and not m.get("error"),
                             "states": {}, "from": self.device_name(d.id), "at": time.time()}
                log.info("%d item(s) copied on %s (%d KB)%s", self.clip["count"], self.clip["from"],
                         self.clip["size"] // 1024, "" if self.clip["open"] else ", not sent automatically")
            self.offer_clip_files()

    def offer_clip_files(self, only: str | None = None):
        """Tell the other computers to fetch the copied files (those that didn't yet)."""
        c = self.clip
        if c.get("kind") != "files" or not c["open"] or not self.clip_sync:
            return 0
        n = 0
        for i, d in self.devices.items():
            if i == c["source"] or not d.online or self.clip_paused(i) or (only and i != only):
                continue
            if not only and c["states"].get(i, {}).get("state") in ("offered", "loading", "ready"):
                continue
            c["states"][i] = {"state": "offered"}
            d.peer.send({"type": "clip_files_offer", "id": c["id"], "size": c["size"]})
            n += 1
        return n

    async def clip_files_get(self, req: web.Request):
        """A computer fetches the files that were copied on another one."""
        dev = self._agent_auth(req)
        c = self.clip
        if (c.get("kind") != "files" or c["id"] != req.match_info["id"] or not c["open"]
                or not self.clip_sync or self.clip_paused(dev) or dev == c["source"]):
            raise web.HTTPGone(text="something else was copied")
        source = self.devices.get(c["source"])
        if source and source.online:
            resp, outcome = await self._relay(req, c["source"], {
                "type": "clip_files_send", "id": c["id"], "start": max(0, int(req.query.get("start", 0)))})
            if resp is not None:
                return resp
            if outcome == "gone":
                raise web.HTTPGone(text="something else was copied")
        raise web.HTTPServiceUnavailable(text="the other computer can't be reached")

    async def post_clipboard_files(self, req: web.Request):
        """"Send anyway" on the phone, for copies that were too big to send automatically."""
        self.require(req, check_origin=True)
        c = self.clip
        if c.get("kind") != "files" or c["id"] != (await req.json()).get("id") or c["error"] or not self.clip_sync:
            return web.json_response({"ok": False, "error": "Something else was copied since."}, status=409)
        c["open"] = True
        return web.json_response({"ok": True, "computers": self.offer_clip_files()})

    def clip_summary(self) -> dict:
        c = self.clip
        base = {"sync": self.clip_sync, "kind": c.get("kind"), "from": c.get("from"), "at": c.get("at")}
        if c.get("kind") == "image":
            return dict(base, w=c["w"], h=c["h"], size=len(c["image"]), mime=c["mime"],
                        hash=c["hash"][-16:], length=0, preview="", text=None)
        if c.get("kind") == "files":
            devs = self.cfg.data["devices"]
            source = self.devices.get(c["source"])
            return dict(base, **{k: c[k] for k in ("id", "source", "top", "count", "files", "size", "error")},
                        held=not c["open"] and not c["error"], source_online=bool(source and source.online),
                        states=[dict(st, name=self.device_name(i), online=bool(self.devices[i].online))
                                for i, st in c["states"].items() if i in devs],
                        length=0, preview="", text=None)
        text = c.get("text", "")
        return dict(base, length=len(text), preview=text[:300], text=text if len(text) <= 20000 else None)

    def device(self, dev_id: str) -> Device:
        if dev_id not in self.devices:
            self.devices[dev_id] = Device(dev_id)
        return self.devices[dev_id]

    def new_id(self) -> int:
        self.next_id = (self.next_id + 1) % 0xFFFFFFFF or 1
        return self.next_id

    async def watch_config(self, app):
        """Every few seconds: pick up CLI changes and disconnect revoked devices."""
        async def loop():
            while True:
                await asyncio.sleep(5)
                self.cfg.maybe_reload()
                for dev_id, d in list(self.devices.items()):
                    if dev_id not in self.cfg.data["devices"] and d.peer:
                        log.info("Device %s was removed; disconnecting it", dev_id)
                        await d.peer.ws.close()
        task = asyncio.create_task(loop())
        yield
        task.cancel()
        self.sync_index.close()

    # -- request helpers --------------------------------------------------- #
    def client_ip(self, req: web.Request) -> str:
        if self.trust_proxy:
            xff = req.headers.get("X-Forwarded-For")
            if xff:
                return xff.split(",")[0].strip()
        return req.remote or "?"

    def is_secure(self, req: web.Request) -> bool:
        return req.secure or req.headers.get("X-Forwarded-Proto", "").lower() == "https"

    def authed(self, req: web.Request) -> bool:
        return self.cfg.check_session(req.cookies.get(COOKIE))

    def origin_ok(self, req: web.Request) -> bool:
        origin = req.headers.get("Origin")
        if not origin:
            return True  # non-browser client; cookie auth still required
        o = urlsplit(origin).netloc.lower()
        hosts = {req.host.lower()}
        for h in ("X-Forwarded-Host", "X-Original-Host"):
            if req.headers.get(h):
                hosts.add(req.headers[h].split(",")[0].strip().lower())
        allowed = {urlsplit(a).netloc.lower() or a.lower() for a in self.cfg.data["allowed_origins"]}
        if o in hosts or o in allowed:
            return True
        log.warning("Rejected request from origin %s (host %s). Add it to allowed_origins "
                    "in the hub config if this is legitimate.", origin, ", ".join(hosts))
        return False

    def require(self, req: web.Request, check_origin: bool = False) -> None:
        if not self.authed(req):
            raise web.HTTPUnauthorized(text="login required")
        if check_origin and not self.origin_ok(req):
            raise web.HTTPForbidden(text="bad origin")

    # -- HTTP API -------------------------------------------------------- #
    async def index(self, req: web.Request):
        return web.FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    async def login(self, req: web.Request):
        if not self.origin_ok(req):
            raise web.HTTPForbidden(text="bad origin")
        ip = self.client_ip(req)
        fails, until = self.login_fail.get(ip, (0, 0.0))
        if until > time.time():
            return web.json_response({"ok": False, "error": f"Too many attempts. Try again in "
                                      f"{int(until - time.time()) + 1}s."}, status=429)
        try:
            body = await req.json()
            pw = str(body.get("password", ""))
        except Exception:  # noqa: BLE001
            raise web.HTTPBadRequest()
        await asyncio.sleep(0.3)  # blunt brute force a little
        if not self.cfg.check_password(pw):
            fails += 1
            lock = min(2 ** (fails - 4), 900) if fails >= 5 else 0
            self.login_fail[ip] = (fails, time.time() + lock)
            log.warning("Failed login from %s (%d)", ip, fails)
            return web.json_response({"ok": False, "error": "Wrong password."}, status=401)
        self.login_fail.pop(ip, None)
        log.info("Login from %s", ip)
        resp = web.json_response({"ok": True})
        resp.set_cookie(COOKIE, self.cfg.make_session(), max_age=SESSION_DAYS * 86400,
                        httponly=True, samesite="Strict", secure=self.is_secure(req), path="/")
        return resp

    async def logout(self, req: web.Request):
        resp = web.json_response({"ok": True})
        resp.del_cookie(COOKIE, path="/")
        return resp

    async def me(self, req: web.Request):
        return web.json_response({"authed": self.authed(req), "version": VERSION})

    def device_json(self, dev_id: str, meta: dict) -> dict:
        d = self.devices.get(dev_id)
        online = bool(d and d.online)
        info = d.info if d else {}
        return {
            "id": dev_id,
            "name": meta["name"],
            "online": online,
            "os": info.get("os", ""),
            "hostname": info.get("hostname", ""),
            "monitors": info.get("monitors", []),
            "since": d.connected_at if online else None,
            "last_seen": d.last_seen if d else None,
            "viewers": len(d.viewers) if d else 0,
            "has_thumb": bool(d and d.thumb),
        }

    async def list_devices(self, req: web.Request):
        self.require(req)
        self.cfg.maybe_reload()
        devs = [self.device_json(i, m) for i, m in self.cfg.data["devices"].items()]
        devs.sort(key=lambda x: (not x["online"], x["name"].lower()))
        return web.json_response({"devices": devs, "clipboard": self.clip_summary(), "filesync": self.sync_summary()})

    async def post_device(self, req: web.Request):
        """"Add a computer" in the app: returns the token for its connection code (shown once)."""
        self.require(req, check_origin=True)
        name = " ".join(str((await req.json()).get("name") or "").split())[:60]
        if not name:
            return web.json_response({"ok": False, "error": "Please enter a name."}, status=400)
        self.cfg.maybe_reload()
        token = self.cfg.add_device(name)
        self.cfg.save()
        log.info("Computer added: %s", name)
        return web.json_response({"ok": True, "token": token})

    async def delete_device(self, req: web.Request):
        self.require(req, check_origin=True)
        self.cfg.maybe_reload()
        dev = self.cfg.data["devices"].pop(req.match_info["id"], None)
        if not dev:
            raise web.HTTPNotFound()
        self.cfg.save()              # watch_config() disconnects it within seconds
        log.info("Computer removed: %s", dev["name"])
        return web.json_response({"ok": True})

    async def get_clipboard(self, req: web.Request):
        self.require(req)
        return web.json_response(dict(self.clip_summary(), text=self.clip.get("text", "")),
                                 headers={"Cache-Control": "no-store"})

    async def get_clipboard_image(self, req: web.Request):
        self.require(req)
        if self.clip.get("kind") != "image":
            raise web.HTTPNotFound()
        ext = "png" if self.clip["mime"] == "image/png" else "jpg"
        return web.Response(body=self.clip["image"], content_type=self.clip["mime"], headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'inline; filename="clipboard.{ext}"'})

    async def post_clipboard_image(self, req: web.Request):
        """An image from the phone (PNG or JPEG body): put it on every computer's clipboard."""
        self.require(req, check_origin=True)
        if not self.clip_sync:
            return web.json_response({"ok": False, "error": "Clipboard sync is turned off."}, status=409)
        mime = req.content_type
        if mime not in ("image/png", "image/jpeg"):
            return web.json_response({"ok": False, "error": "Send a PNG or JPEG image."}, status=415)
        if (req.content_length or 0) > MAX_CLIP_IMAGE:
            return web.json_response({"ok": False, "error": "Image is larger than 25 MB."}, status=413)
        data = bytearray()
        async for chunk in req.content.iter_chunked(256 * 1024):
            data += chunk
            if len(data) > MAX_CLIP_IMAGE:
                return web.json_response({"ok": False, "error": "Image is larger than 25 MB."}, status=413)
        try:
            w, h = int(req.query.get("w", 0)), int(req.query.get("h", 0))
        except ValueError:
            w = h = 0
        self.clip.pop("hash", None)  # always send, even if identical
        self.share_clip_image(bytes(data), {"mime": mime, "w": w, "h": h}, None, "phone")
        return web.json_response({"ok": True, "computers": sum(1 for d in self.devices.values() if d.online)})

    async def post_clipboard(self, req: web.Request):
        """Text from the phone: put it on every computer's clipboard."""
        self.require(req, check_origin=True)
        body = await req.json()
        text = body.get("text")
        if not isinstance(text, str) or not text:
            raise web.HTTPBadRequest(text="text required")
        if not self.clip_sync:
            return web.json_response({"ok": False, "error": "Clipboard sync is turned off."}, status=409)
        self.clip.pop("hash", None)  # always send, even if identical
        self.share_clip(text, None, "phone")
        return web.json_response({"ok": True, "computers": sum(1 for d in self.devices.values() if d.online)})

    async def post_settings(self, req: web.Request):
        self.require(req, check_origin=True)
        body = await req.json()
        self.cfg.maybe_reload()   # don't overwrite devices just added with the command line
        if "clipboard_sync" in body:
            on = bool(body["clipboard_sync"])
            self.cfg.data["settings"]["clipboard_sync"] = on
            self.cfg.save()
            if not on:
                self.clip = {}  # don't keep clipboard text around once sync is off
            for d in self.devices.values():
                if d.online:
                    d.peer.send({"type": "clip_sync", "on": on})
            log.info("Clipboard sync turned %s", "on" if on else "off")
        if "file_sync" in body or "file_sync_pause" in body:
            before = {i: self.file_sync_on(i) for i in self.devices}
            st = self.cfg.data["settings"]
            if "file_sync" in body:
                st["file_sync"] = bool(body["file_sync"])
            if isinstance(change := body.get("file_sync_pause"), dict) and change.get("id") in self.cfg.data["devices"]:
                paused = set(st.get("file_sync_paused", [])) - {change["id"]}
                if change.get("paused"):
                    paused.add(change["id"])
                st["file_sync_paused"] = sorted(paused)
            self.cfg.save()
            for i, d in self.devices.items():
                on = self.file_sync_on(i)
                if d.online and on != before[i]:
                    d.sync_status = None
                    d.peer.send({"type": "sync_on", "on": on})
                    log.info("File sync turned %s for %s", "on" if on else "off", self.device_name(i))
        return web.json_response({"ok": True, "settings": self.cfg.data["settings"]})

    async def thumb(self, req: web.Request):
        self.require(req)
        d = self.devices.get(req.match_info["id"])
        if not d:
            raise web.HTTPNotFound()
        now = time.time()
        if d.online and now - d.thumb_at > 4 and now - d.thumb_req_at > 3:
            d.thumb_req_at = now
            d.thumb_event.clear()
            d.peer.send({"type": "thumb"})
            if d.thumb is None:
                try:
                    await asyncio.wait_for(d.thumb_event.wait(), 4)
                except asyncio.TimeoutError:
                    pass
        if d.thumb is None:
            raise web.HTTPNotFound()
        return web.Response(body=d.thumb, content_type="image/jpeg",
                            headers={"Cache-Control": "no-store"})

    async def upload(self, req: web.Request):
        self.require(req, check_origin=True)
        d = self.devices.get(req.match_info["id"])
        if not d or not d.online:
            return web.json_response({"ok": False, "error": "Device is offline."}, status=409)
        name = req.query.get("name", "upload.bin")[:200]
        size = req.content_length or 0
        if size > MAX_UPLOAD:
            return web.json_response({"ok": False, "error": "File too large."}, status=413)
        tid = self.new_id()
        fut = asyncio.get_running_loop().create_future()
        d.uploads[tid] = fut
        peer = d.peer
        try:
            peer.send({"type": "file_start", "tid": tid, "name": name, "size": size})
            sent = 0
            prefix = struct.pack(">BI", B_FILE, tid)
            async for chunk in req.content.iter_chunked(256 * 1024):
                sent += len(chunk)
                if sent > MAX_UPLOAD or peer.ws.closed:
                    raise ConnectionError("aborted")
                peer.send(prefix + chunk)
                while peer.queue.qsize() > 32:  # don't buffer the whole file in RAM
                    await asyncio.sleep(0.02)
                    if peer.ws.closed:
                        raise ConnectionError("device disconnected")
            peer.send({"type": "file_end", "tid": tid})
            result = await asyncio.wait_for(fut, 120)
            return web.json_response(result)
        except (ConnectionError, asyncio.TimeoutError) as e:
            return web.json_response({"ok": False, "error": f"Upload failed: {e or 'timeout'}"}, status=502)
        finally:
            d.uploads.pop(tid, None)

    async def download(self, req: web.Request):
        """Stream a file (or a folder as .zip) from a computer to the browser."""
        self.require(req)
        d = self.devices.get(req.match_info["id"])
        path = req.query.get("path", "")
        if not d or not d.online:
            return web.json_response({"ok": False, "error": "Device is offline."}, status=409)
        if not path:
            raise web.HTTPBadRequest(text="path required")
        tid = self.new_id()
        dl = Download()
        d.downloads[tid] = dl
        peer = d.peer
        resp = None
        try:
            peer.send({"type": "dl_get", "tid": tid, "path": path, "zip": req.query.get("zip") == "1"})
            start = await asyncio.wait_for(dl.started, 30)
            if not start["ok"]:
                return web.json_response(start, status=404)
            name = str(start["name"])
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
            resp = web.StreamResponse(headers={
                "Content-Type": ctype,
                "Content-Disposition": content_disposition(name),
                "Cache-Control": "no-store",
            })
            if isinstance(start.get("size"), int):
                resp.content_length = start["size"]
            await resp.prepare(req)
            log.info("Download started: %s from %s", name, d.id)
            while True:
                item = await asyncio.wait_for(dl.chunks.get(), 120)
                if item is None:
                    break
                if isinstance(item, Exception):
                    raise item
                await resp.write(item)
                peer.send({"type": "dl_ack", "tid": tid})  # flow control credit
            await resp.write_eof()
            return resp
        except (ConnectionError, asyncio.TimeoutError, asyncio.CancelledError) as e:
            if not peer.ws.closed:
                peer.send({"type": "dl_cancel", "tid": tid})
            if isinstance(e, asyncio.CancelledError):
                raise
            if resp is None:
                return web.json_response({"ok": False, "error": f"Download failed: {e or 'timeout'}"}, status=502)
            log.warning("Download %d aborted: %s", tid, e)
            return resp  # headers already sent; the browser sees a truncated download
        finally:
            d.downloads.pop(tid, None)

    # -- agent socket ------------------------------------------------------ #
    async def ws_agent(self, req: web.Request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=64 * 1024 * 1024)
        await ws.prepare(req)
        try:
            msg = await asyncio.wait_for(ws.receive(), 10)
            hello = json.loads(msg.data) if msg.type == WSMsgType.TEXT else {}
        except Exception:  # noqa: BLE001
            hello = {}
        self.cfg.maybe_reload()
        dev_id = self.cfg.check_device(hello.get("token", ""))
        if hello.get("type") != "hello" or not dev_id:
            log.warning("Rejected agent from %s (bad token)", self.client_ip(req))
            await ws.send_json({"type": "denied", "error": "invalid device token"})
            await ws.close()
            return ws

        d = self.device(dev_id)
        if d.peer is not None:
            log.info("Device %s reconnected; dropping old connection", dev_id)
            old = d.peer
            d.peer = None
            await self._drop_viewers(d)
            await old.close()

        peer = Peer(ws, f"agent {dev_id}", max_queue=400)
        d.peer = peer
        d.info = {k: hello.get(k) for k in ("os", "hostname", "monitors", "version")}
        d.connected_at = d.last_seen = time.time()
        name = self.cfg.data["devices"][dev_id]["name"]
        log.info("Device online: %s (%s, %s) from %s", name, d.info.get("hostname"),
                 d.info.get("os"), self.client_ip(req))
        peer.send({"type": "welcome", "name": name, "hub_version": VERSION})
        peer.send({"type": "clip_sync", "on": self.clip_sync})
        d.sync_status = None
        peer.send({"type": "sync_on", "on": self.file_sync_on(dev_id)})
        if self.clip.get("kind") == "files" and self.clip["states"].get(dev_id, {}).get("state") in ("offered", "loading"):
            self.offer_clip_files(only=dev_id)     # its connection dropped in the middle: start over

        try:
            async for msg in ws:
                d.last_seen = time.time()
                if msg.type == WSMsgType.BINARY:
                    self._agent_binary(d, msg.data)
                elif msg.type == WSMsgType.TEXT:
                    self._agent_text(d, msg.data)
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            if d.peer is peer:
                d.peer = None
                log.info("Device offline: %s", name)
                await self._drop_viewers(d)
                for fut in d.uploads.values():
                    if not fut.done():
                        fut.set_result({"ok": False, "error": "Device disconnected."})
                for dl in d.downloads.values():
                    dl.fail("Device disconnected.")
            await peer.close()
        return ws

    async def _drop_viewers(self, d: Device):
        for v in list(d.viewers.values()):
            v.send({"t": "offline"})
            await v.close()
        d.viewers.clear()

    def _agent_binary(self, d: Device, data: bytes):
        if len(data) < 5:
            return
        kind, vid = struct.unpack_from(">BI", data)
        if kind in (B_FRAME, B_VIDEO):
            v = d.viewers.get(vid)
            if v:
                v.send(data[:1] + data[5:])
        elif kind == B_AUDIO:
            v = d.viewers.get(vid)
            if v and v.queue.qsize() < 40:   # late audio is useless: drop instead of queueing
                v.send(data[:1] + data[5:])
        elif kind == B_DOWN:
            dl = d.downloads.get(vid)
            if dl:
                dl.chunks.put_nowait(bytes(data[5:]))
        elif kind == B_CLIP_IMG:
            hlen = vid  # for this type the u32 is the header length
            try:
                header = json.loads(data[5:5 + hlen])
            except ValueError:
                return
            name = self.cfg.data["devices"].get(d.id, {}).get("name", d.id)
            self.share_clip_image(bytes(data[5 + hlen:]), header, d.id, name)
        elif kind == B_THUMB:
            d.thumb = bytes(data[5:])
            d.thumb_at = time.time()
            d.thumb_event.set()

    def _agent_text(self, d: Device, raw: str):
        try:
            m = json.loads(raw)
        except ValueError:
            return
        t = m.get("type")
        if isinstance(t, str) and t.startswith("sync_"):
            self._sync_message(d, m)
        elif t in ("clip_files", "clip_files_state"):
            self._clip_files_message(d, m)
        elif t == "clip_update":
            self.share_clip(m.get("text"), d.id, self.cfg.data["devices"].get(d.id, {}).get("name", d.id))
        elif t == "to_viewer":
            v = d.viewers.get(m.get("vid"))
            if v:
                v.send(m.get("msg", {}))
        elif t == "info":
            d.info.update({k: m[k] for k in ("monitors",) if k in m})
            for v in d.viewers.values():
                v.send({"t": "monitors", "monitors": d.info.get("monitors", [])})
        elif t in ("dl_start", "dl_end", "dl_error"):
            dl = d.downloads.get(m.get("tid"))
            if not dl:
                return
            if t == "dl_start" and not dl.started.done():
                dl.started.set_result({"ok": True, "name": m.get("name") or "download", "size": m.get("size")})
            elif t == "dl_end":
                dl.chunks.put_nowait(None)
            elif t == "dl_error":
                dl.fail(m.get("error") or "Download failed.")
        elif t in ("file_done", "file_error"):
            fut = d.uploads.get(m.get("tid"))
            if fut and not fut.done():
                fut.set_result({"ok": t == "file_done", "path": m.get("path"), "error": m.get("error")})

    # -- viewer socket ----------------------------------------------------- #
    async def ws_view(self, req: web.Request):
        self.require(req, check_origin=True)
        dev_id = req.match_info["id"]
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1024 * 1024)
        await ws.prepare(req)
        d = self.devices.get(dev_id)
        if dev_id not in self.cfg.data["devices"] or not d or not d.online:
            await ws.send_json({"t": "offline"})
            await ws.close()
            return ws

        vid = self.new_id()
        viewer = Peer(ws, f"viewer {vid}", max_queue=120)
        d.viewers[vid] = viewer
        agent = d.peer
        log.info("Viewer %d connected to %s from %s", vid, dev_id, self.client_ip(req))
        viewer.send({"t": "hello", "device": self.device_json(dev_id, self.cfg.data["devices"][dev_id])})
        agent.send({"type": "viewer_join", "vid": vid})
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        obj = json.loads(msg.data)
                    except ValueError:
                        continue
                    if isinstance(obj, dict) and agent is d.peer:
                        agent.send({"type": "in", "vid": vid, "msg": obj})
                elif msg.type == WSMsgType.BINARY:
                    data = msg.data
                    # Microphone packets: small, and dropped rather than queued if the link is slow.
                    if (data[:1] == bytes([B_MIC]) and len(data) <= 16384 and agent is d.peer
                            and agent.queue.qsize() < 100):
                        agent.send(struct.pack(">BI", B_MIC, vid) + data[1:])
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            if d.viewers.get(vid) is viewer:
                del d.viewers[vid]
                if d.peer is agent and agent is not None:
                    agent.send({"type": "viewer_leave", "vid": vid})
            await viewer.close()
            log.info("Viewer %d disconnected", vid)
        return ws


@web.middleware
async def security_headers(request: web.Request, handler):
    resp = await handler(request)
    if isinstance(resp, web.StreamResponse) and not isinstance(resp, web.WebSocketResponse):
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' blob: data:; connect-src 'self' ws: wss:; "
            "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
    return resp


def make_app(cfg: Config, trust_proxy: bool = False) -> web.Application:
    hub = Hub(cfg, trust_proxy)
    app = web.Application(middlewares=[security_headers], client_max_size=MAX_UPLOAD)
    app["hub"] = hub
    app.cleanup_ctx.append(hub.watch_config)
    app.router.add_get("/", hub.index)
    app.router.add_get("/api/me", hub.me)
    app.router.add_post("/api/login", hub.login)
    app.router.add_post("/api/logout", hub.logout)
    app.router.add_get("/api/devices", hub.list_devices)
    app.router.add_post("/api/devices", hub.post_device)
    app.router.add_delete("/api/devices/{id}", hub.delete_device)
    app.router.add_get("/api/devices/{id}/thumb", hub.thumb)
    app.router.add_post("/api/devices/{id}/upload", hub.upload)
    app.router.add_get("/api/devices/{id}/download", hub.download)
    app.router.add_get("/api/clipboard", hub.get_clipboard)
    app.router.add_post("/api/clipboard", hub.post_clipboard)
    app.router.add_get("/api/clipboard/image", hub.get_clipboard_image)
    app.router.add_post("/api/clipboard/image", hub.post_clipboard_image)
    app.router.add_post("/api/settings", hub.post_settings)
    app.router.add_post("/api/clipboard/files", hub.post_clipboard_files)
    app.router.add_get("/api/clip/files/{id}", hub.clip_files_get)
    app.router.add_get("/api/sync/file", hub.sync_get)
    app.router.add_put("/api/sync/put/{xid}", hub.sync_put)
    app.router.add_get("/ws/agent", hub.ws_agent)
    app.router.add_get("/ws/view/{id}", hub.ws_view)

    async def static(req: web.Request):
        rel = req.match_info["path"]
        p = (WEB_DIR / rel).resolve()
        if WEB_DIR.resolve() not in p.parents or not p.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Cache-Control": "no-cache"})

    app.router.add_get("/{path:.+}", static)
    return app


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def setup_logging(verbose: bool, path: str | None) -> None:
    handlers = None
    if path:
        from logging.handlers import RotatingFileHandler
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        handlers = [RotatingFileHandler(path, maxBytes=2_000_000, backupCount=2, encoding="utf-8")]
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(message)s")


def ask_password() -> str:
    while True:
        pw = getpass.getpass("New web login password (min 10 chars): ")
        if len(pw) < 10:
            print("Too short. Use a long passphrase - this protects full control of your computers.")
            continue
        if pw != getpass.getpass("Repeat: "):
            print("Passwords don't match.")
            continue
        return pw


def main(argv=None):
    ap = argparse.ArgumentParser(description="HomeDesk hub")
    ap.add_argument("--config", type=Path, default=Path(os.environ.get("HOMEDESK_HUB_CONFIG", DEFAULT_CONFIG)))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create config and set the login password")
    sub.add_parser("set-password", help="change the login password")
    sub.add_parser("logout-all", help="invalidate every logged-in browser")
    a = sub.add_parser("add-device", help="register a computer, prints its agent token")
    a.add_argument("name")
    r = sub.add_parser("remove-device", help="revoke a computer's token")
    r.add_argument("id")
    sub.add_parser("list-devices")
    run = sub.add_parser("run", help="start the hub server")
    run.add_argument("--host", default="0.0.0.0")
    run.add_argument("--port", type=int, default=8765)
    run.add_argument("--cert", help="TLS certificate (PEM) to serve HTTPS directly")
    run.add_argument("--key", help="TLS private key (PEM)")
    run.add_argument("--trust-proxy", action="store_true",
                     help="trust X-Forwarded-For (only when behind your own reverse proxy)")
    run.add_argument("--allow-origin", action="append", default=[],
                     help="extra browser origin allowed to log in, e.g. https://desk.example.com")
    run.add_argument("--log", help="write the log to this file instead of the console")
    run.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    cfg = Config(args.config)
    if args.cmd in ("init", "set-password"):
        if args.cmd == "init" and cfg.data.get("password_hash"):
            print(f"Already initialised ({cfg.path}). Use set-password to change it.")
            return
        cfg.set_password(os.environ.get("HOMEDESK_PASSWORD") or ask_password())
        cfg.data["session_gen"] += 1
        cfg.save()
        print(f"Saved {cfg.path}")
    elif args.cmd == "logout-all":
        cfg.data["session_gen"] += 1
        cfg.save()
        print("All browser sessions invalidated.")
    elif args.cmd == "add-device":
        token = cfg.add_device(args.name)
        cfg.save()
        print(f"Registered '{args.name}'. Agent token (shown once, keep it secret):\n\n  {token}\n")
    elif args.cmd == "remove-device":
        if cfg.data["devices"].pop(args.id, None):
            cfg.save()
            print("Removed. If it is online, the hub disconnects it within a few seconds.")
        else:
            print("No such device.")
    elif args.cmd == "list-devices":
        for i, d in cfg.data["devices"].items():
            print(f"{i}  {d['name']}")
    elif args.cmd == "run":
        if not cfg.data.get("password_hash"):
            sys.exit("Run 'python hub.py init' first to set a password.")
        cfg.save()  # persist generated secret
        setup_logging(args.verbose, args.log)
        cfg.data["allowed_origins"] = sorted(set(cfg.data["allowed_origins"]) | set(args.allow_origin))
        logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
        ssl_ctx = None
        if args.cert:
            import ssl
            ssl_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            ssl_ctx.load_cert_chain(args.cert, args.key)
        log.info("HomeDesk hub %s on %s://%s:%d (%d devices registered)", VERSION,
                 "https" if ssl_ctx else "http", args.host, args.port, len(cfg.data["devices"]))
        web.run_app(make_app(cfg, args.trust_proxy), host=args.host, port=args.port,
                    ssl_context=ssl_ctx, print=None)


if __name__ == "__main__":
    main()
