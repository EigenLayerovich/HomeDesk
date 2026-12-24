#!/usr/bin/env python3
"""
HomeDesk agent: runs on each computer you want to control (macOS, Windows, Linux/X11).

It connects OUT to your hub, so it works from any network without port
forwarding. It streams the screen (only the regions that changed, as JPEG) and
injects mouse/keyboard input sent by the web app.

    python agent.py setup          # asks for hub URL + device token, saves them
    python agent.py                # run (uses saved config)
    python agent.py --hub URL --token TOKEN
"""
from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import io
import json
import logging
import math
import os
import platform
import re
import socket
import ssl
import struct
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import zipfile
from pathlib import Path

VERSION = "1.1.0"
log = logging.getLogger("agent")
IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform.startswith("win")
CONFIG = Path(os.environ.get("HOMEDESK_AGENT_CONFIG", Path.home() / ".homedesk" / "agent.json"))

if IS_WIN:
    # Must happen before any capture/input so screen and mouse coordinates
    # agree on high-DPI (scaled) displays.
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:  # noqa: BLE001
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass

import aiohttp  # noqa: E402
import mss  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audio  # noqa: E402
import clipfiles  # noqa: E402
import clipsync  # noqa: E402
import filesync  # noqa: E402
import video  # noqa: E402

B_FRAME, B_THUMB, B_FILE, B_DOWN, B_AUDIO, B_MIC, B_CLIP_IMG, B_VIDEO = 1, 2, 3, 4, 5, 6, 7, 8
DOWN_CHUNK = 256 * 1024   # file download chunk size
DOWN_WINDOW = 16          # chunks in flight before waiting for the hub (4 MiB)
MAX_INFLIGHT = 2          # frames sent but not yet drawn by the viewer
TILE = 32                 # change-detection granularity (pixels, after scaling)
IDLE_FPS = 4              # capture rate when nothing is happening
REFINE_AFTER = 0.8        # seconds of stillness before sending a crisp frame
DOWNLOAD_DIR = Path.home() / "Downloads" / "HomeDesk"


# --------------------------------------------------------------------------- #
# Screen capture (runs on one dedicated thread; mss is not thread-safe)
# --------------------------------------------------------------------------- #
class Screen:
    def __init__(self):
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="capture")
        self._local = threading.local()
        self.monitors: list[dict] = []
        self._refresh_at = 0.0

    def _sct(self):
        if getattr(self._local, "sct", None) is None:
            self._local.sct = (getattr(mss, "MSS", None) or mss.mss)()
        return self._local.sct

    def refresh_monitors(self, force: bool = False) -> bool:
        """Re-enumerate displays (e.g. MacBook plugged into a monitor). Thread: capture."""
        now = time.time()
        if not force and now - self._refresh_at < 10:
            return False
        self._refresh_at = now
        old = getattr(self._local, "sct", None)
        if old is not None:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass
            self._local.sct = None
        mons = []
        for i, m in enumerate(self._sct().monitors[1:], start=1):
            mons.append({"i": i, "left": m["left"], "top": m["top"], "width": m["width"],
                         "height": m["height"], "primary": bool(m.get("is_primary"))})
        if mons and not any(m["primary"] for m in mons):
            # Prefer the monitor at the origin as "primary".
            (next((m for m in mons if m["left"] == 0 and m["top"] == 0), mons[0]))["primary"] = True
        changed = mons != self.monitors
        self.monitors = mons
        return changed

    def primary(self) -> int:
        return next((m["i"] for m in self.monitors if m["primary"]), 1)

    def monitor(self, i: int) -> dict:
        for m in self.monitors:
            if m["i"] == i:
                return m
        return self.monitors[0]

    def grab_raw(self, i: int) -> np.ndarray:
        """The screen as it is: BGRA pixels, shape (height, width, 4)."""
        m = self.monitor(i)
        shot = self._sct().grab({k: m[k] for k in ("left", "top", "width", "height")})
        w, h = shot.size
        return np.frombuffer(shot.bgra, np.uint8).reshape(h, w, 4)

    @staticmethod
    def reduction(w: int, h: int, max_w: int, max_h: int) -> int:
        """Downscale by a whole factor (box filter): several times faster than
        arbitrary resampling and crisp for text. Retina 2880px -> 1440px etc."""
        return max(1, math.ceil(max(w / max_w, h / max_h) - 0.02))

    def grab(self, i: int, max_w: int, max_h: int) -> np.ndarray:
        raw = self.grab_raw(i)
        h, w = raw.shape[:2]
        img = Image.frombuffer("RGB", (w, h), raw, "raw", "BGRX", 0, 1)
        k = self.reduction(w, h, max_w, max_h)
        return np.asarray(img.reduce(k) if k > 1 else img)


def changed_rects(prev: np.ndarray, cur: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Return rectangles (x, y, w, h) covering pixels that differ."""
    if np.array_equal(prev, cur):
        return []
    h, w = cur.shape[:2]
    ty, tx = -(-h // TILE), -(-w // TILE)
    pad = np.zeros((ty * TILE, tx * TILE * 3), dtype=bool)
    pad[:h, :w * 3] = (prev != cur).reshape(h, w * 3)
    tiles = pad.reshape(ty, TILE, tx, TILE * 3).any(axis=(1, 3))
    if not tiles.any():
        return []
    if tiles.mean() > 0.45:
        return [(0, 0, w, h)]

    def runs(row):
        cols = np.flatnonzero(row)
        out, start, last = [], None, None
        for c in cols:
            if start is None:
                start = last = c
            elif c - last <= 2:      # bridge small gaps: fewer, larger rects
                last = c
            else:
                out.append((start, last))
                start = last = c
        if start is not None:
            out.append((start, last))
        return out

    rects, open_ = [], {}
    for r in range(ty):
        nxt = {}
        for run in runs(tiles[r]):
            nxt[run] = (open_[run][0], r) if run in open_ else (r, r)
        for run, (r0, r1) in open_.items():
            if run not in nxt:
                rects.append((run, r0, r1))
        open_ = nxt
    rects += [(run, r0, r1) for run, (r0, r1) in open_.items()]

    if len(rects) > 24:
        ys, xs = np.nonzero(tiles)
        rects = [((xs.min(), xs.max()), ys.min(), ys.max())]
    out = []
    for (c0, c1), r0, r1 in rects:
        x, y = c0 * TILE, r0 * TILE
        out.append((x, y, min(w, (c1 + 1) * TILE) - x, min(h, (r1 + 1) * TILE) - y))
    return out


def encode_jpeg(arr: np.ndarray, quality: int) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, "JPEG", quality=quality, subsampling=2 if quality < 85 else 0)
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# Input injection
# --------------------------------------------------------------------------- #
class Input:
    SPECIAL = {
        "enter": "enter", "backspace": "backspace", "tab": "tab", "escape": "esc", "esc": "esc",
        " ": "space", "space": "space", "spacebar": "space",
        "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
        "up": "up", "down": "down", "left": "left", "right": "right",
        "delete": "delete", "home": "home", "end": "end", "pageup": "page_up", "pagedown": "page_down",
        "shift": "shift", "control": "ctrl", "ctrl": "ctrl", "alt": "alt", "option": "alt",
        "altgraph": "alt_gr", "meta": "cmd", "os": "cmd", "cmd": "cmd", "win": "cmd", "super": "cmd",
        "capslock": "caps_lock", "insert": "insert", "printscreen": "print_screen",
        "contextmenu": "menu", "pause": "pause", "numlock": "num_lock", "scrolllock": "scroll_lock",
        "audiovolumeup": "media_volume_up", "audiovolumedown": "media_volume_down",
        "audiovolumemute": "media_volume_mute", "mediaplaypause": "media_play_pause",
        "mediatracknext": "media_next", "mediatrackprevious": "media_previous",
        **{f"f{i}": f"f{i}" for i in range(1, 21)},
    }

    def __init__(self, screen: Screen):
        from pynput import keyboard, mouse  # imported late: needs a display session

        self.kb_mod, self.mouse_mod = keyboard, mouse
        self.kb = keyboard.Controller()
        self.mouse = mouse.Controller()
        self.screen = screen
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="input")
        self.held_keys: set = set()
        self.held_buttons: set = set()
        self._acc_x = self._acc_y = 0.0
        # Browser wheel pixels per native scroll unit.
        self.px_per_unit = 10.0 if IS_MAC else 100.0
        self.fractional = IS_WIN  # Windows accepts sub-notch (smooth) wheel deltas
        self.xdisplay = None
        if not (IS_MAC or IS_WIN):
            # On X11 pynput sends characters as synthetic events that many apps
            # ignore; XTest input is indistinguishable from a real keyboard.
            try:
                import Xlib.display
                self.xdisplay = Xlib.display.Display()
            except Exception:  # noqa: BLE001
                self.xdisplay = None

    def submit(self, fn, *a):
        fut = self.pool.submit(fn, *a)
        fut.add_done_callback(lambda f: f.exception() and log.warning("input error: %r", f.exception()))

    def to_abs(self, mon: int, x: float, y: float) -> tuple[int, int]:
        m = self.screen.monitor(mon)
        x = min(max(float(x), 0.0), 0.9999)
        y = min(max(float(y), 0.0), 0.9999)
        return int(m["left"] + x * m["width"]), int(m["top"] + y * m["height"])

    def cursor(self, mon: int):
        try:
            px, py = self.mouse.position
        except Exception:  # noqa: BLE001
            return None
        m = self.screen.monitor(mon)
        return (round((px - m["left"]) / m["width"], 5), round((py - m["top"]) / m["height"], 5))

    def key(self, name: str):
        if not name:
            return None
        if len(name) == 1:
            return self.kb_mod.KeyCode.from_char(name)
        attr = self.SPECIAL.get(name.lower())
        return getattr(self.kb_mod.Key, attr, None) if attr else None

    def button(self, b: str):
        return getattr(self.mouse_mod.Button, b if b in ("left", "right", "middle") else "left")

    # Each method below runs on the input thread, in arrival order.
    def move(self, mon, x, y):
        self.mouse.position = self.to_abs(mon, x, y)

    def press(self, b, down: bool):
        btn = self.button(b)
        if down:
            self.mouse.press(btn)
            self.held_buttons.add(btn)
        else:
            self.mouse.release(btn)
            self.held_buttons.discard(btn)

    def click(self, b, n):
        self.mouse.click(self.button(b), max(1, min(int(n), 3)))

    def scroll(self, dx, dy):
        # Browser convention: +dy = scroll content down. pynput: +dy = up.
        self._acc_x += float(dx) / self.px_per_unit
        self._acc_y += -float(dy) / self.px_per_unit
        if self.fractional:
            sx, sy = self._acc_x, self._acc_y
        else:
            sx, sy = int(self._acc_x), int(self._acc_y)
        if sx or sy:
            self._acc_x -= sx
            self._acc_y -= sy
            self.mouse.scroll(sx, sy)

    def _xtest_key(self, k, down: bool) -> bool:
        """X11 only: send a character key through XTest. Returns False if not possible."""
        if self.xdisplay is None or not isinstance(k, self.kb_mod.KeyCode) or not k.char:
            return False
        from Xlib import X, XK
        from Xlib.ext import xtest
        try:
            mapping = self.kb.keyboard_mapping.get(self.kb._keysym(k))
        except Exception:  # noqa: BLE001
            mapping = None
        if not mapping or mapping[1] & ~1:  # unmapped, or needs AltGr etc.
            return False
        keycode, shift = mapping
        shift_kc = self.xdisplay.keysym_to_keycode(XK.XK_Shift_L)
        if down:
            if shift & 1:
                xtest.fake_input(self.xdisplay, X.KeyPress, shift_kc)
            xtest.fake_input(self.xdisplay, X.KeyPress, keycode)
        else:
            xtest.fake_input(self.xdisplay, X.KeyRelease, keycode)
            if shift & 1:
                xtest.fake_input(self.xdisplay, X.KeyRelease, shift_kc)
        self.xdisplay.sync()
        return True

    def _press(self, k):
        if not self._xtest_key(k, True):
            self.kb.press(k)

    def _release(self, k):
        if not self._xtest_key(k, False):
            self.kb.release(k)

    def key_action(self, name, action):
        k = self.key(name)
        if k is None:
            log.debug("unmapped key %r", name)
            return
        if action in ("down", "press"):
            self._press(k)
            self.held_keys.add(k)
        if action in ("up", "press"):
            self._release(k)
            self.held_keys.discard(k)

    def combo(self, names):
        keys = [k for k in (self.key(n) for n in names[:6]) if k is not None]
        for k in keys:
            self._press(k)
            time.sleep(0.01)
        for k in reversed(keys):
            self._release(k)

    def type_text(self, text: str):
        for i, part in enumerate(text.split("\n")):
            if i:
                self.kb.press(self.kb_mod.Key.enter)
                self.kb.release(self.kb_mod.Key.enter)
            if not part:
                continue
            if self.xdisplay is None:
                self.kb.type(part)
                continue
            for ch in part:
                k = self.kb_mod.KeyCode.from_char(ch)
                if self._xtest_key(k, True):
                    self._xtest_key(k, False)
                else:
                    self.kb.type(ch)

    def release_all(self):
        for k in list(self.held_keys):
            try:
                self._release(k)
            except Exception:  # noqa: BLE001
                pass
        for b in list(self.held_buttons):
            try:
                self.mouse.release(b)
            except Exception:  # noqa: BLE001
                pass
        self.held_keys.clear()
        self.held_buttons.clear()


def clipboard_get() -> str:
    import pyperclip
    return pyperclip.paste() or ""


def clipboard_set(text: str) -> None:
    import pyperclip
    pyperclip.copy(text)


def safe_filename(name: str) -> str:
    name = re.split(r"[\\/]", name)[-1]
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "_", name).strip().lstrip(".")
    return name[:180] or "upload.bin"


# --------------------------------------------------------------------------- #
# File browsing and downloads (computer -> phone)
# --------------------------------------------------------------------------- #
def sync_folder(cfg: dict | None = None) -> Path:
    """The synced folder: HOMEDESK_SYNC_DIR, "sync_dir" in agent.json, or ~/HomeDesk Sync."""
    if cfg is None:
        cfg = json.loads(CONFIG.read_text("utf-8")) if CONFIG.exists() else {}
    p = Path(os.environ.get("HOMEDESK_SYNC_DIR") or cfg.get("sync_dir") or filesync.DEFAULT_DIR).expanduser()
    p = Path(os.path.abspath(p))
    if p == Path.home() or p == p.parent or p in Path.home().parents:
        sys.exit(f"Refusing to sync {p}: choose a separate folder, not your whole home folder or disk.")
    return p


def quick_places() -> list[dict]:
    home = Path.home()
    out = [{"name": "Home", "path": str(home)}]
    if sync_folder().is_dir():
        out.insert(0, {"name": "HomeDesk Sync", "path": str(sync_folder())})
    for sub in ("Desktop", "Documents", "Downloads", "Pictures"):
        if (home / sub).is_dir():
            out.append({"name": sub, "path": str(home / sub)})
    if IS_WIN:
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            if os.path.exists(f"{letter}:\\"):
                out.append({"name": f"{letter}:", "path": f"{letter}:\\"})
    elif IS_MAC:
        try:
            out += [{"name": e.name, "path": e.path} for e in os.scandir("/Volumes") if e.is_dir()]
        except OSError:
            pass
    else:
        out.append({"name": "/", "path": "/"})
    return out


def list_dir(path: str, hidden: bool = False) -> dict:
    p = (Path(path).expanduser() if path else Path.home()).resolve()
    entries = []
    with os.scandir(p) as it:
        for e in it:
            try:
                st = e.stat()
                is_dir = e.is_dir()
            except OSError:
                continue  # broken link, no permission...
            win_hidden = getattr(st, "st_file_attributes", 0) & 2
            if not hidden and (e.name.startswith(".") or win_hidden):
                continue
            entries.append({"name": e.name, "dir": is_dir, "size": None if is_dir else st.st_size,
                            "mtime": int(st.st_mtime)})
    entries.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    return {"path": str(p), "parent": str(p.parent) if p.parent != p else None, "sep": os.sep,
            "entries": entries[:3000], "truncated": len(entries) > 3000, "places": quick_places()}


class _Stopped(Exception):
    pass


class _ChunkWriter:
    """File-like object for ZipFile that hands out fixed-size chunks."""

    def __init__(self, put):
        self.put, self.buf = put, bytearray()

    def write(self, b) -> int:
        self.buf += b
        while len(self.buf) >= DOWN_CHUNK:
            self.put(bytes(self.buf[:DOWN_CHUNK]))
            del self.buf[:DOWN_CHUNK]
        return len(b)

    def flush(self):
        pass

    def close_out(self):
        if self.buf:
            self.put(bytes(self.buf))
            self.buf.clear()


class Download:
    """Streams one file, or a folder as a .zip, to the hub with flow control."""

    def __init__(self, agent: "Agent", tid: int, path: str, as_zip: bool):
        self.agent, self.tid = agent, tid
        self.credits = asyncio.Semaphore(DOWN_WINDOW)
        self.stopped = threading.Event()
        self.task = asyncio.create_task(self.run(path, as_zip))

    def produce(self, p: Path, as_zip: bool, size, q: asyncio.Queue, loop):
        """Thread: read the file / build the zip and queue chunks."""
        def put(item):
            fut = asyncio.run_coroutine_threadsafe(q.put(item), loop)
            while True:
                try:
                    return fut.result(timeout=1)
                except concurrent.futures.TimeoutError:
                    if self.stopped.is_set():
                        fut.cancel()
                        raise _Stopped()
        try:
            if as_zip:
                out = _ChunkWriter(put)
                with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
                    for root, dirs, files in os.walk(p):
                        dirs.sort()
                        for fn in sorted(files):
                            full = os.path.join(root, fn)
                            try:
                                zf.write(full, os.path.relpath(full, p.parent))
                            except OSError as e:
                                log.info("zip: skipped %s (%s)", full, e)
                            if self.stopped.is_set():
                                raise _Stopped()
                out.close_out()
            else:
                left = size
                with open(p, "rb") as f:
                    while left > 0:
                        chunk = f.read(min(DOWN_CHUNK, left))
                        if not chunk:
                            break
                        left -= len(chunk)
                        put(chunk)
            put(None)
        except _Stopped:
            pass
        except Exception as e:  # noqa: BLE001
            try:
                put(e)
            except _Stopped:
                pass

    async def run(self, path: str, as_zip: bool):
        loop = asyncio.get_running_loop()
        send = self.agent.send_json
        try:
            p = Path(path).expanduser().resolve()
            if as_zip:
                if not p.is_dir():
                    raise FileNotFoundError(f"Not a folder: {p}")
                name, size = (p.name or p.anchor.strip(":\\/") or "drive") + ".zip", None
            else:
                if not p.is_file():
                    raise FileNotFoundError(f"Not a file: {p}")
                name, size = p.name, p.stat().st_size
        except OSError as e:
            send({"type": "dl_error", "tid": self.tid, "error": str(e)})
            self.agent.downloads.pop(self.tid, None)
            return
        log.info("Sending %s to the phone", p)
        send({"type": "dl_start", "tid": self.tid, "name": name, "size": size})
        q: asyncio.Queue = asyncio.Queue(maxsize=4)
        loop.run_in_executor(None, self.produce, p, as_zip, size, q, loop)
        header = struct.pack(">BI", B_DOWN, self.tid)
        try:
            while True:
                item = await q.get()
                if item is None:
                    break
                if isinstance(item, Exception):
                    raise item
                await self.credits.acquire()
                self.agent.send_bytes(header + item)
            send({"type": "dl_end", "tid": self.tid})
        except asyncio.CancelledError:
            log.info("Download of %s cancelled", p)
        except Exception as e:  # noqa: BLE001
            log.warning("Download of %s failed: %r", p, e)
            send({"type": "dl_error", "tid": self.tid, "error": str(e)})
        finally:
            self.stopped.set()
            self.agent.downloads.pop(self.tid, None)


# --------------------------------------------------------------------------- #
# Viewer session (one per connected phone/browser tab)
# --------------------------------------------------------------------------- #
# (max width, max height, JPEG quality, max fps)
PRESETS = {"low": (1280, 800, 45, 12), "balanced": (1920, 1200, 60, 20), "high": (3840, 2400, 80, 30)}


class Viewer:
    def __init__(self, agent: "Agent", vid: int):
        self.agent, self.vid = agent, vid
        self.mon = agent.screen.primary()
        self.max_w, self.max_h, self.quality, self.fps = PRESETS["balanced"]
        self.inflight: deque = deque()     # (sequence number or None, time sent), oldest first
        self.preset = "balanced"
        self.wants_video = False            # the browser can play H.264 and it's switched on
        self.video_on = False
        self.video_key = True               # the next video frame must stand on its own
        self.video_scale = 1.0
        self.motion = video.Motion()
        self.rate: video.RateControl | None = None
        self.encoder: video.VideoEncoder | None = None
        self.encode_ms = 0.0
        self.seq = 0
        self.crisp = False
        self.paused = False
        self.prev: np.ndarray | None = None
        self.force_full = True
        self.last_change = 0.0
        self.last_input = time.time()
        self.last_sent = 0.0
        self.refined = True
        self.last_cursor = None
        self.closed = False
        self.mic: audio.MicPlayer | None = None
        self.task = asyncio.create_task(self.run())

    def send(self, msg: dict):
        self.agent.send_json({"type": "to_viewer", "vid": self.vid, "msg": msg})

    # -- sharp patches: for a desktop where little moves --------------------- #
    def capture(self) -> bytes | None:
        """Thread: capture. Returns a frame packet or None if nothing changed."""
        scr = self.agent.screen
        self._check_monitors()
        arr = scr.grab(self.mon, self.max_w, self.max_h)
        h, w = arr.shape[:2]
        now = time.time()
        quality = self.quality
        if self.force_full or self.prev is None or self.prev.shape != arr.shape:
            rects = [(0, 0, w, h)]
            if self.crisp:                          # the video has stopped: a sharp picture right away
                quality, self.crisp, self.refined = max(quality, 88), False, True
            self.force_full = False
        else:
            rects = changed_rects(self.prev, arr)
            if not rects:
                self.motion.should_start(0)
                if not self.refined and now - self.last_change > REFINE_AFTER:
                    # Screen went still: replace the compressed patches with a crisp copy.
                    self.refined = True
                    if self.quality < 85:
                        rects, quality = [(0, 0, w, h)], 88
                if not rects:
                    return None
            else:
                self.last_change = now
                self.refined = False
                if self.wants_video and self.motion.should_start(sum(r[2] * r[3] for r in rects) / (w * h)):
                    self.start_video()
                    return None
        self.prev = arr
        parts = [struct.pack(">BIHHH", B_FRAME, self.vid, w, h, len(rects))]
        for x, y, rw, rh in rects:
            data = encode_jpeg(arr[y:y + rh, x:x + rw], quality)
            parts.append(struct.pack(">HHHHI", x, y, rw, rh, len(data)))
            parts.append(data)
        return b"".join(parts)

    def _check_monitors(self):
        if self.agent.screen.refresh_monitors():
            self.agent.loop.call_soon_threadsafe(self.agent.monitors_changed)

    # -- video: while something is moving ------------------------------------- #
    def start_video(self):
        self.rate = self.rate or video.RateControl(video.VIDEO[self.preset][3])
        self.video_on, self.video_key, self.encode_ms = True, True, 0.0

    def stop_video(self):
        """Back to patches, beginning with a crisp picture of the whole screen."""
        self.video_on, self.encoder, self.motion = False, None, video.Motion()
        self.force_full = self.crisp = True

    def capture_video(self) -> np.ndarray | None:
        """Thread: capture."""
        self._check_monitors()
        raw = self.agent.screen.grab_raw(self.mon)
        if self.motion.should_stop(raw):
            return None
        self.last_change = time.time()
        return raw

    def encode_video(self, raw: np.ndarray) -> bytes:
        """Thread: encode."""
        t0 = time.perf_counter()
        h, w = raw.shape[:2]
        max_w, max_h, fps, _ = video.VIDEO[self.preset]
        enc = self.encoder
        if enc is None or enc.source != (w, h):
            enc = self.encoder = video.VideoEncoder(
                w, h, int(max_w * self.video_scale), int(max_h * self.video_scale), fps, self.rate.bitrate)
            self.video_key = True
        enc.set_bitrate(self.rate.bitrate)
        key, self.video_key = self.video_key, False
        data = enc.encode(raw, key)
        self.encode_ms += 0.1 * ((time.perf_counter() - t0) * 1000 - self.encode_ms)
        if self.encode_ms > 800 / fps and enc.n > 20 and self.video_scale > 0.5:
            self.video_scale *= 0.75               # this computer can't keep up: smaller picture, smooth motion
            self.encoder, self.encode_ms = None, 0.0
            log.info("Video is too much for this computer at full size; using %d%%", self.video_scale * 100)
        k = self.agent.screen.reduction(w, h, self.max_w, self.max_h)
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        return struct.pack(">BIBHHI", B_VIDEO, self.vid, int(key), -(-w // k), -(-h // k), self.seq) + data

    async def _send_video(self, raw: np.ndarray):
        try:
            packet = await asyncio.get_running_loop().run_in_executor(self.agent.encode_pool, self.encode_video, raw)
        except Exception as e:  # noqa: BLE001
            log.warning("video encoding failed, using pictures only: %r", e)
            self.wants_video = False
            self.stop_video()
            return
        self._sent(packet, self.seq)

    # -- both ------------------------------------------------------------------ #
    def _sent(self, packet: bytes, seq: int | None):
        self.inflight.append((seq, time.monotonic()))
        self.agent.send_bytes(packet)

    def acked(self, seq: int | None):
        """The phone has shown a frame. Patches have no number; they are confirmed in order."""
        if seq is None:
            for item in self.inflight:
                if item[0] is None:
                    self.inflight.remove(item)
                    return
            return
        while self.inflight and any(s == seq for s, _ in self.inflight):
            s, t = self.inflight.popleft()
            if s == seq and self.rate:
                self.rate.acked(time.monotonic() - t)

    def may_send(self) -> bool:
        if not self.inflight:
            return True
        oldest = time.monotonic() - self.inflight[0][1]
        if oldest > 5:                              # lost confirmations: start afresh
            self.inflight.clear()
            self.force_full = self.video_key = True
            return True
        return self.rate.may_send(len(self.inflight), oldest) if self.video_on else len(self.inflight) < MAX_INFLIGHT

    async def run(self):
        loop = asyncio.get_running_loop()
        next_t, encoding = 0.0, None
        try:
            while True:
                now = time.monotonic()
                if next_t > now:
                    await asyncio.sleep(next_t - now)
                active = time.time() - max(self.last_change, self.last_input) < 2
                fps = video.VIDEO[self.preset][2] if self.video_on else self.fps if active else IDLE_FPS
                # Steady rhythm for video; after a delay, don't try to catch up.
                next_t = max(next_t + 1.0 / fps, time.monotonic()) if self.video_on else time.monotonic() + 1.0 / fps
                if self.paused:
                    next_t = time.monotonic() + 0.25
                    continue
                self.update_cursor()
                if not self.may_send():
                    if self.video_on:
                        next_t = time.monotonic() + 0.005
                    continue
                try:
                    if self.video_on:
                        raw = await loop.run_in_executor(self.agent.screen.pool, self.capture_video)
                        if encoding:
                            await encoding           # one frame is encoded while the next is captured
                            encoding = None
                        if raw is None:
                            self.stop_video()
                        elif self.video_on:
                            encoding = asyncio.create_task(self._send_video(raw))
                        continue
                    packet = await loop.run_in_executor(self.agent.screen.pool, self.capture)
                except Exception as e:  # noqa: BLE001
                    log.warning("capture failed: %r", e)
                    await asyncio.sleep(1)
                    continue
                if packet:
                    self._sent(packet, None)
        except asyncio.CancelledError:
            pass

    def update_cursor(self):
        inp = self.agent.input
        if not inp:
            return
        pos = inp.cursor(self.mon)
        if pos and pos != self.last_cursor:
            self.last_cursor = pos
            self.send({"t": "cursor", "x": pos[0], "y": pos[1]})

    def handle(self, m: dict):
        t = m.get("t")
        inp = self.agent.input
        if t == "ack":
            self.acked(m.get("seq"))
            return
        if t in ("move", "down", "up", "click", "scroll", "key", "combo", "type"):
            self.last_input = time.time()
            if not inp:
                self.send({"t": "toast", "msg": "Input control is not available on this device."})
                return
            if t in ("down", "up", "click") and "x" in m:
                inp.submit(inp.move, self.mon, m["x"], m["y"])
            if t == "move":
                inp.submit(inp.move, self.mon, m["x"], m["y"])
            elif t in ("down", "up"):
                inp.submit(inp.press, m.get("b", "left"), t == "down")
            elif t == "click":
                inp.submit(inp.click, m.get("b", "left"), m.get("n", 1))
            elif t == "scroll":
                inp.submit(inp.scroll, m.get("dx", 0), m.get("dy", 0))
            elif t == "key":
                inp.submit(inp.key_action, str(m.get("k", "")), m.get("a", "press"))
            elif t == "combo":
                inp.submit(inp.combo, [str(k) for k in m.get("keys", [])])
            elif t == "type":
                inp.submit(inp.type_text, str(m.get("text", ""))[:20000])
        elif t == "cfg":
            preset = PRESETS.get(m.get("preset", ""), None)
            if preset:
                self.max_w, self.max_h, self.quality, self.fps = preset
                if m["preset"] != self.preset:
                    self.preset, self.rate, self.encoder, self.video_scale = m["preset"], None, None, 1.0
                    if self.video_on:
                        self.start_video()
            if "video" in m:
                self.wants_video = bool(m["video"]) and self.agent.can_video
                if self.video_on and not self.wants_video:
                    self.stop_video()
            self.max_w = int(min(max(m.get("max_w", self.max_w), 320), 3840))
            self.max_h = int(min(max(m.get("max_h", self.max_h), 240), 2400))
            self.quality = int(min(max(m.get("q", self.quality), 20), 95))
            self.fps = int(min(max(m.get("fps", self.fps), 1), 60))
            self.force_full = True
        elif t == "mon":
            if any(x["i"] == m.get("i") for x in self.agent.screen.monitors):
                self.mon = m["i"]
                self.force_full = True
                self.last_cursor = None
            self.send({"t": "state", "mon": self.mon})
        elif t == "refresh":
            self.force_full = True
        elif t == "keyframe":
            self.video_key = True
        elif t == "pause":
            self.paused = True
        elif t == "resume":
            self.paused = False
            self.force_full = self.video_key = True
            self.inflight.clear()
        elif t == "release":
            if inp:
                inp.submit(inp.release_all)
        elif t == "mic":
            asyncio.create_task(self._mic(bool(m.get("on")), str(m.get("codec", "opus")),
                                          int(m.get("rate", 48000)), m.get("target")))
        elif t == "mic_targets":
            asyncio.create_task(self._mic_targets())
        elif t == "audio":
            asyncio.create_task(self._audio(bool(m.get("on")), str(m.get("codec", "opus")), int(m.get("kbps", 64))))
        elif t == "ls":
            asyncio.create_task(self._ls(str(m.get("path") or ""), bool(m.get("hidden")), m.get("req")))
        elif t == "clip_get":
            asyncio.create_task(self._clip_get())
        elif t == "clip_set":
            asyncio.create_task(self._clip_set(str(m.get("text", ""))[:1_000_000], bool(m.get("paste"))))

    async def _audio(self, on: bool, codec: str, kbps: int):
        hub = self.agent.audio
        loop = asyncio.get_running_loop()
        if not on:
            await loop.run_in_executor(None, hub.unsubscribe, self.vid)
            self.send({"t": "audio", "state": "off"})
            return
        err = await loop.run_in_executor(None, hub.subscribe, self.vid, codec, kbps * 1000)
        if self.closed:
            await loop.run_in_executor(None, hub.unsubscribe, self.vid)
        elif err:
            self.send({"t": "audio", "state": "error", "msg": err})
        else:
            self.send({"t": "audio", "state": "on", "backend": hub.backend_name, "codec": codec})

    async def _mic_targets(self):
        try:
            targets = await asyncio.get_running_loop().run_in_executor(None, audio.mic_targets)
            self.send({"t": "mic_targets", "targets": targets})
        except Exception as e:  # noqa: BLE001
            self.send({"t": "mic_targets", "targets": [], "error": str(e)})

    async def _mic(self, on: bool, codec: str, rate: int, target):
        loop = asyncio.get_running_loop()
        if self.mic:
            self.mic.stop()
            self.mic = None
        if not on:
            self.send({"t": "mic", "state": "off"})
            return
        try:
            mic = await loop.run_in_executor(
                None, lambda: audio.MicPlayer(str(target) if target else None, codec, rate, self.agent.audio))
        except Exception as e:  # noqa: BLE001
            log.warning("microphone start failed: %r", e)
            self.send({"t": "mic", "state": "error", "msg": str(e)})
            return
        if self.closed:
            mic.stop()
            return
        self.mic = mic
        self.send({"t": "mic", "state": "on", "target": mic.target_name, "virtual": mic.virtual})

    def mic_packet(self, payload: bytes):
        if self.mic:
            try:
                self.mic.feed(payload)
            except Exception as e:  # noqa: BLE001
                log.debug("bad microphone packet: %r", e)

    async def _ls(self, path: str, hidden: bool, req):
        try:
            res = await asyncio.get_running_loop().run_in_executor(None, list_dir, path, hidden)
            self.send({"t": "ls", "req": req, **res})
        except OSError as e:
            self.send({"t": "ls", "req": req, "path": path, "error": e.strerror or str(e),
                       "places": quick_places()})

    async def _clip_get(self):
        try:
            text = await asyncio.get_running_loop().run_in_executor(None, clipboard_get)
            self.send({"t": "clip", "text": text[:1_000_000]})
        except Exception as e:  # noqa: BLE001
            self.send({"t": "toast", "msg": f"Couldn't read clipboard: {e}"})

    async def _clip_set(self, text: str, paste: bool):
        try:
            await asyncio.get_running_loop().run_in_executor(None, clipboard_set, text)
            inp = self.agent.input
            if paste and inp:
                inp.submit(inp.combo, ["cmd" if IS_MAC else "ctrl", "v"])
            self.send({"t": "toast", "msg": "Pasted on remote" if paste else "Remote clipboard updated"})
        except Exception as e:  # noqa: BLE001
            self.send({"t": "toast", "msg": f"Couldn't set clipboard: {e}"})

    def close(self):
        self.closed = True
        self.task.cancel()
        if self.mic:
            self.mic.stop()
            self.mic = None
        self.agent.loop.run_in_executor(None, self.agent.audio.unsubscribe, self.vid)


# --------------------------------------------------------------------------- #
# Agent connection
# --------------------------------------------------------------------------- #
class Agent:
    def __init__(self, hub: str, token: str, sync_dir: Path = filesync.DEFAULT_DIR):
        self.url = re.sub(r"^http", "ws", hub.rstrip("/")) + "/ws/agent"
        if not self.url.startswith("ws"):
            self.url = "wss://" + self.url
        self.token = token
        self.ssl = make_ssl_context()
        self.screen = Screen()
        self.encode_pool = ThreadPoolExecutor(1, thread_name_prefix="encode")
        self.can_video = video.available()
        self.input: Input | None = None
        self.viewers: dict[int, Viewer] = {}
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self.queue: asyncio.Queue = asyncio.Queue()
        self.files: dict[int, tuple] = {}
        self.downloads: dict[int, Download] = {}
        self.audio = audio.AudioHub(self._emit_audio, self._audio_error)
        self.clip = clipsync.ClipSync(self._announce_clip)
        hub_http = re.sub(r"^ws", "http", self.url)[:-len("/ws/agent")]
        self.sync = filesync.FileSync(hub_http, token, self.send_json, self.ssl, sync_dir)
        self.clipfiles = clipfiles.ClipFiles(hub_http, token, self.send_json, self.ssl, self.clip)
        self.name = "computer"
        self.loop: asyncio.AbstractEventLoop | None = None

    # outgoing ---------------------------------------------------------- #
    def send_json(self, obj: dict):
        self.queue.put_nowait(json.dumps(obj, separators=(",", ":")))

    def send_bytes(self, data: bytes):
        self.queue.put_nowait(data)

    async def _pump(self, ws):
        while True:
            item = await self.queue.get()
            if isinstance(item, bytes):
                await ws.send_bytes(item)
            else:
                await ws.send_str(item)

    def _emit_audio(self, vid: int, payload: bytes):
        """Capture thread -> event loop. Audio is dropped rather than queued when the link is backed up."""
        def send():
            if vid in self.viewers and self.queue.qsize() < 60:
                self.send_bytes(struct.pack(">BI", B_AUDIO, vid) + payload)
        self.loop.call_soon_threadsafe(send)

    def _announce_clip(self, kind: str, payload):
        """Watcher thread: this computer's clipboard has new content; share it via the hub."""
        if kind == "files":
            self.loop.call_soon_threadsafe(self.clipfiles.copied, payload)
            return
        self.loop.call_soon_threadsafe(self.clipfiles.superseded)
        if kind == "text":
            self.loop.call_soon_threadsafe(self.send_json, {"type": "clip_update", "text": payload})
        else:
            png, header = payload
            hdr = json.dumps(header).encode()
            self.loop.call_soon_threadsafe(self.send_bytes, struct.pack(">BI", B_CLIP_IMG, len(hdr)) + hdr + png)

    def _audio_error(self, msg: str):
        def send():
            for v in self.viewers.values():
                v.send({"t": "toast", "msg": msg})
        self.loop.call_soon_threadsafe(send)

    def monitors_changed(self):
        log.info("Displays changed: %s", self.screen.monitors)
        self.send_json({"type": "info", "monitors": self.screen.monitors})
        for v in self.viewers.values():
            if not any(m["i"] == v.mon for m in self.screen.monitors):
                v.mon = self.screen.primary()
            v.force_full = True

    # lifecycle ----------------------------------------------------------- #
    async def run_forever(self):
        self.loop = asyncio.get_running_loop()
        await self.loop.run_in_executor(self.screen.pool, self.screen.refresh_monitors, True)
        try:
            self.input = Input(self.screen)
        except Exception as e:  # noqa: BLE001
            log.error("Input control unavailable (%s). View-only mode.", e)
        delay = 1
        ctx = self.ssl
        while True:
            try:
                await self.session(ctx)
                delay = 1
            except PermissionError as e:
                log.error("%s", e)
                delay = 60
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
                log.warning("Hub connection failed: %s", e)
            except Exception:  # noqa: BLE001
                log.exception("Unexpected error")
            finally:
                for v in self.viewers.values():
                    v.close()
                self.viewers.clear()
                if self.input:
                    self.input.submit(self.input.release_all)
            log.info("Reconnecting in %ds", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)

    async def session(self, ctx):
        timeout = aiohttp.ClientTimeout(total=None, connect=15, sock_connect=15)
        async with aiohttp.ClientSession(timeout=timeout) as http:
            async with http.ws_connect(self.url, heartbeat=20, ssl=ctx,
                                       max_msg_size=64 * 1024 * 1024) as ws:
                await ws.send_json({
                    "type": "hello", "token": self.token, "version": VERSION,
                    "os": os_label(), "hostname": socket.gethostname(),
                    "monitors": self.screen.monitors,
                })
                first = await asyncio.wait_for(ws.receive(), 15)
                if first.type != aiohttp.WSMsgType.TEXT:
                    raise ConnectionError("hub closed the connection")
                msg = json.loads(first.data)
                if msg.get("type") != "welcome":
                    raise PermissionError(f"Hub refused this device: {msg.get('error')}. "
                                          "Check the token (python hub.py add-device ...).")
                self.name = msg.get("name") or socket.gethostname()
                log.info("Connected to hub as '%s'", self.name)
                self.queue = asyncio.Queue()
                pump = asyncio.create_task(self._pump(ws))
                self.clipfiles.start()
                try:
                    async for m in ws:
                        if m.type == aiohttp.WSMsgType.TEXT:
                            self.on_text(json.loads(m.data))
                        elif m.type == aiohttp.WSMsgType.BINARY:
                            self.on_binary(m.data)
                        elif m.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSED):
                            break
                finally:
                    pump.cancel()
                    for f in self.files.values():
                        f[0].close()
                    self.files.clear()
                    for dl in list(self.downloads.values()):
                        dl.task.cancel()
                    self.clip.stop()  # the hub re-enables these on reconnect
                    self.sync.stop()
                    self.clipfiles.stop()
                log.info("Disconnected from hub")

    # incoming ------------------------------------------------------------ #
    def on_text(self, m: dict):
        t = m.get("type")
        if t == "in":
            v = self.viewers.get(m.get("vid"))
            if v and isinstance(m.get("msg"), dict):
                v.handle(m["msg"])
        elif t == "viewer_join":
            log.info("Viewer %s connected", m["vid"])
            self.viewers[m["vid"]] = Viewer(self, m["vid"])
            ok, why = audio.probe()
            self.viewers[m["vid"]].send({"t": "state", "mon": self.viewers[m["vid"]].mon,
                                         "platform": sys.platform, "audio": {"ok": ok, "why": why}})
        elif t == "viewer_leave":
            v = self.viewers.pop(m["vid"], None)
            if v:
                log.info("Viewer %s left", m["vid"])
                v.close()
                if not self.viewers and self.input:
                    self.input.submit(self.input.release_all)
        elif t == "thumb":
            asyncio.create_task(self.send_thumb())
        elif t == "file_start":
            self.file_start(m)
        elif t == "file_end":
            self.file_end(m["tid"])
        elif t == "clip_sync":
            if m.get("on"):
                self.clip.start()
            else:
                self.clip.stop()
        elif t in ("clip_files_offer", "clip_files_send"):
            self.clipfiles.on_message(m)
        elif t == "sync_on":
            if m.get("on"):
                self.sync.start(self.name)
            else:
                self.sync.stop()
        elif t and t.startswith("sync_"):
            self.sync.on_message(m)
        elif t == "clip_set":
            text = m.get("text")
            self.clipfiles.superseded()
            if isinstance(text, str):
                fut = self.loop.run_in_executor(None, self.clip.apply, text)
                fut.add_done_callback(lambda f: f.exception() and log.warning(
                    "couldn't apply shared clipboard: %r", f.exception()))
        elif t == "dl_get":
            self.downloads[m["tid"]] = Download(self, m["tid"], str(m.get("path", "")), bool(m.get("zip")))
        elif t == "dl_ack":
            dl = self.downloads.get(m.get("tid"))
            if dl:
                dl.credits.release()
        elif t == "dl_cancel":
            dl = self.downloads.get(m.get("tid"))
            if dl:
                dl.task.cancel()

    def on_binary(self, data: bytes):
        if len(data) >= 5 and data[0] == B_CLIP_IMG:
            hlen = struct.unpack_from(">I", data, 1)[0]
            image = bytes(data[5 + hlen:])
            self.clipfiles.superseded()
            fut = self.loop.run_in_executor(None, self.clip.apply_image, image)
            fut.add_done_callback(lambda f: f.exception() and log.warning(
                "couldn't apply shared clipboard image: %r", f.exception()))
            return
        if len(data) >= 5 and data[0] == B_MIC:
            v = self.viewers.get(struct.unpack_from(">I", data, 1)[0])
            if v:
                v.mic_packet(data[5:])
            return
        if len(data) >= 5 and data[0] == B_FILE:
            tid = struct.unpack_from(">I", data, 1)[0]
            f = self.files.get(tid)
            if f:
                f[0].write(data[5:])

    async def send_thumb(self):
        def grab():
            self.screen.refresh_monitors()
            arr = self.screen.grab(self.screen.primary(), 480, 300)
            return encode_jpeg(arr, 55)
        try:
            data = await self.loop.run_in_executor(self.screen.pool, grab)
            self.send_bytes(struct.pack(">BI", B_THUMB, 0) + data)
        except Exception as e:  # noqa: BLE001
            log.warning("thumbnail failed: %r", e)

    def file_start(self, m: dict):
        DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
        name = safe_filename(str(m.get("name", "")))
        part = DOWNLOAD_DIR / f".{name}.{m['tid']}.part"
        self.files[m["tid"]] = (open(part, "wb"), part, name)
        log.info("Receiving file %s", name)

    def file_end(self, tid: int):
        entry = self.files.pop(tid, None)
        if not entry:
            self.send_json({"type": "file_error", "tid": tid, "error": "unknown transfer"})
            return
        fh, part, name = entry
        fh.close()
        stem, ext = os.path.splitext(name)
        dest, n = DOWNLOAD_DIR / name, 1
        while dest.exists():
            dest = DOWNLOAD_DIR / f"{stem} ({n}){ext}"
            n += 1
        os.replace(part, dest)
        log.info("Saved %s", dest)
        self.send_json({"type": "file_done", "tid": tid, "path": str(dest)})


# --------------------------------------------------------------------------- #
def os_label() -> str:
    if IS_MAC:
        return f"macOS {platform.mac_ver()[0]}"
    if IS_WIN:
        return f"Windows {platform.release()}"
    return f"{platform.system()} {platform.release()}"


def make_ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def check_mac_permissions():
    """macOS needs Screen Recording + Accessibility permission for this Python."""
    exe = os.path.realpath(sys.executable)
    try:
        import Quartz
        if not Quartz.CGPreflightScreenCaptureAccess():
            Quartz.CGRequestScreenCaptureAccess()
            log.warning("Screen Recording permission missing (you'll only see the wallpaper). Grant it in "
                        "System Settings > Privacy & Security > Screen & System Audio Recording for:\n  %s\n"
                        "then restart the agent.", exe)
    except Exception as e:  # noqa: BLE001
        log.debug("screen permission check skipped: %r", e)
    try:
        from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
        if not AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True}):
            log.warning("Accessibility permission missing (mouse/keyboard won't work). Grant it in "
                        "System Settings > Privacy & Security > Accessibility for:\n  %s", exe)
    except Exception as e:  # noqa: BLE001
        log.debug("accessibility check skipped: %r", e)


def parse_code(code: str) -> tuple[str, str] | None:
    """A connection code from "Add a computer" in the app: <hub address>#<device token>."""
    m = re.fullmatch(r"(https?://[^\s#/]+)/?#([0-9a-f]{8}\.[\w-]{20,})", re.sub(r"\s+", "", code))
    return (m[1], m[2]) if m else None


def main(argv=None):
    ap = argparse.ArgumentParser(description="HomeDesk agent")
    ap.add_argument("cmd", nargs="?", choices=["run", "setup"], default="run")
    ap.add_argument("--hub", help="hub URL, e.g. https://lenovo.tailnet.ts.net")
    ap.add_argument("--code", help="connection code from 'Add a computer' in the app (for setup)")
    ap.add_argument("--token", help="device token from 'hub.py add-device'")
    ap.add_argument("--log", help="write the log to this file instead of the console")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    handlers = None
    if args.log:
        from logging.handlers import RotatingFileHandler
        Path(args.log).parent.mkdir(parents=True, exist_ok=True)
        handlers = [RotatingFileHandler(args.log, maxBytes=2_000_000, backupCount=2, encoding="utf-8")]
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(message)s")
    cfg = json.loads(CONFIG.read_text("utf-8")) if CONFIG.exists() else {}

    if args.cmd == "setup":
        if args.hub and args.token:
            cfg["hub"], cfg["token"] = args.hub, args.token
        else:
            given = args.code or os.environ.get("HOMEDESK_CODE")
            while not (parsed := parse_code(given or input("Connection code: "))):
                print("That isn't a complete connection code. It looks like https://...#1a2b3c4d.xxxxxxxx")
                if given:
                    sys.exit(1)
            cfg["hub"], cfg["token"] = parsed
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(json.dumps(cfg, indent=2), "utf-8")
        try:
            os.chmod(CONFIG, 0o600)
        except OSError:
            pass
        print(f"Saved {CONFIG}")
        return

    hub = args.hub or os.environ.get("HOMEDESK_HUB") or cfg.get("hub")
    token = args.token or os.environ.get("HOMEDESK_TOKEN") or cfg.get("token")
    if not hub or not token:
        sys.exit("No hub/token configured. Run: python agent.py setup")
    if hub.startswith("http://") and not re.match(r"http://(localhost|127\.|\[::1\]|100\.|[\w-]+\.ts\.net)", hub):
        log.warning("Hub URL is plain http:// - use https:// (or Tailscale) outside your home network.")
    if IS_MAC:
        check_mac_permissions()
    log.info("HomeDesk agent %s on %s, hub %s", VERSION, os_label(), hub)
    try:
        asyncio.run(Agent(hub, token, sync_folder(cfg)).run_forever())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
