"""
HomeDesk agent: automatic clipboard sync (text and images).

Watches this computer's clipboard and reports new content to the hub, and
applies content copied on other computers.

* Text up to 1 MB.
* Images (screenshots, "Copy image" in a browser, Preview/Photos, Snipping Tool...)
  travel as PNG, up to 25 MB. If the clipboard holds both text and an image (for
  example cells copied from Excel), the text wins.

Change detection is cheap on each platform:
  Windows : GetClipboardSequenceNumber
  macOS   : NSPasteboard.changeCount
  Linux   : XFixes selection-owner events (needs xclip for reading/writing)

Items that password managers mark as secret are never synced:
  Windows : "ExcludeClipboardContentFromMonitorProcessing" / "CanUploadToCloudClipboard" = 0
  macOS   : org.nspasteboard.ConcealedType / TransientType
"""
from __future__ import annotations

import hashlib
import io
import logging
import subprocess
import sys
import threading
import time
from typing import Callable

log = logging.getLogger("agent.clip")
IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform.startswith("win")
MAX_TEXT = 1_000_000
MAX_IMAGE = 25 * 1024 * 1024
POLL = 0.5  # seconds
PNG_SIG = b"\x89PNG\r\n\x1a\n"


def normalize(text: str) -> str:
    return text.replace("\r\n", "\n")


def text_hash(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8", "surrogatepass")).hexdigest()


def image_hash(im) -> str:
    """Fingerprint of the pixels, so re-encoded copies of the same image compare equal."""
    rgba = im.convert("RGBA")
    return "img:" + hashlib.sha256(repr(rgba.size).encode() + rgba.tobytes()).hexdigest()


def encode_png(im) -> bytes:
    buf = io.BytesIO()
    if im.mode not in ("RGB", "RGBA", "L", "LA", "P"):
        im = im.convert("RGBA")
    im.save(buf, "PNG", compress_level=3)
    return buf.getvalue()


def open_image(data: bytes):
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(data))
    im.load()
    return ImageOps.exif_transpose(im)  # phone photos: apply EXIF rotation


# --------------------------------------------------------------------------- #
# Platform clipboard access. read_image() returns encoded bytes, a PIL image or None.
# --------------------------------------------------------------------------- #
class _Clipboard:
    """Fallback: pyperclip, no change counter (compare contents instead)."""

    def counter(self):
        return None

    def secret(self) -> bool:
        return False

    def read(self) -> str | None:
        import pyperclip
        return pyperclip.paste()

    def write(self, text: str):
        import pyperclip
        pyperclip.copy(text)

    def read_image(self):
        return None

    def write_image(self, png: bytes, im):
        raise RuntimeError("image clipboard not supported here")


class _WinClipboard(_Clipboard):
    CF_DIB = 8

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ctypes, self.wt = ctypes, wintypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u, k = self.user32, self.k32
        u.GetClipboardSequenceNumber.restype = wintypes.DWORD
        u.RegisterClipboardFormatW.restype = wintypes.UINT
        u.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
        u.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        u.OpenClipboard.argtypes = [wintypes.HWND]
        u.GetClipboardData.restype = wintypes.HANDLE
        u.GetClipboardData.argtypes = [wintypes.UINT]
        u.SetClipboardData.restype = wintypes.HANDLE
        u.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        u.CreateWindowExW.restype = wintypes.HWND
        u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        u.DestroyWindow.argtypes = [wintypes.HWND]
        k.GlobalAlloc.restype = wintypes.HGLOBAL
        k.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        k.GlobalLock.restype = ctypes.c_void_p
        k.GlobalLock.argtypes = [wintypes.HGLOBAL]
        k.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        k.GlobalFree.argtypes = [wintypes.HGLOBAL]
        self.exclude = [u.RegisterClipboardFormatW(n) for n in (
            "ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore")]
        self.no_cloud = u.RegisterClipboardFormatW("CanUploadToCloudClipboard")
        self.png_fmt = u.RegisterClipboardFormatW("PNG")

    def counter(self):
        return int(self.user32.GetClipboardSequenceNumber())

    def _open(self, hwnd=None) -> bool:
        for _ in range(20):  # another app may hold the clipboard for a moment
            if self.user32.OpenClipboard(hwnd):
                return True
            time.sleep(0.05)
        return False

    def secret(self) -> bool:
        u = self.user32
        if any(u.IsClipboardFormatAvailable(f) for f in self.exclude):
            return True
        if not u.IsClipboardFormatAvailable(self.no_cloud) or not self._open():
            return False
        try:  # password managers set CanUploadToCloudClipboard = 0 (a DWORD)
            h = u.GetClipboardData(self.no_cloud)
            p = self.k32.GlobalLock(h) if h else None
            if not p:
                return False
            try:
                return self.ctypes.c_uint32.from_address(p).value == 0
            finally:
                self.k32.GlobalUnlock(h)
        finally:
            u.CloseClipboard()

    def write(self, text: str):
        import pyperclip
        pyperclip.copy(normalize(text).replace("\n", "\r\n"))

    def read_image(self):
        from PIL import ImageGrab
        u = self.user32
        if not (u.IsClipboardFormatAvailable(self.png_fmt) or u.IsClipboardFormatAvailable(self.CF_DIB)
                or u.IsClipboardFormatAvailable(17)):  # CF_DIBV5
            return None
        im = ImageGrab.grabclipboard()   # PNG format if present, else the DIB
        return im if hasattr(im, "size") else None   # a list means copied files: not synced

    def write_image(self, png: bytes, im):
        """Put the image on the clipboard as CF_DIB (every app) and PNG (keeps transparency)."""
        bmp = io.BytesIO()
        flat = im.convert("RGBA")
        from PIL import Image
        base = Image.new("RGB", flat.size, (255, 255, 255))
        base.paste(flat, mask=flat.getchannel("A"))
        base.save(bmp, "BMP")
        dib = bmp.getvalue()[14:]          # a DIB is a .bmp without its 14-byte file header
        u, k = self.user32, self.k32
        # The clipboard needs an owner window for SetClipboardData to stick.
        hwnd = u.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, None, None, None, None)
        try:
            if not self._open(hwnd):
                raise OSError("clipboard is busy")
            try:
                u.EmptyClipboard()
                for fmt, data in ((self.CF_DIB, dib), (self.png_fmt, png)):
                    h = k.GlobalAlloc(0x0002, len(data))   # GMEM_MOVEABLE
                    p = k.GlobalLock(h)
                    self.ctypes.memmove(p, data, len(data))
                    k.GlobalUnlock(h)
                    if not u.SetClipboardData(fmt, h):
                        k.GlobalFree(h)
                        raise OSError(f"SetClipboardData failed ({self.ctypes.get_last_error()})")
            finally:
                u.CloseClipboard()
        finally:
            if hwnd:
                u.DestroyWindow(hwnd)


class _MacClipboard(_Clipboard):
    SECRET_TYPES = ("org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType",
                    "org.nspasteboard.AutoGeneratedType")

    def __init__(self):
        import AppKit
        self.AppKit = AppKit
        self.pb = AppKit.NSPasteboard.generalPasteboard()

    def counter(self):
        return int(self.pb.changeCount())

    def secret(self) -> bool:
        types = set(str(t) for t in (self.pb.types() or []))
        return any(t in types for t in self.SECRET_TYPES)

    def read(self) -> str | None:
        s = self.pb.stringForType_(self.AppKit.NSPasteboardTypeString)
        return None if s is None else str(s)

    def write(self, text: str):
        self.pb.clearContents()
        self.pb.setString_forType_(normalize(text), self.AppKit.NSPasteboardTypeString)

    def read_image(self):
        A = self.AppKit
        for t in (A.NSPasteboardTypePNG, A.NSPasteboardTypeTIFF):
            data = self.pb.dataForType_(t)
            if data is not None and data.length() > 0:
                return bytes(data)
        return None

    def write_image(self, png: bytes, im):
        A = self.AppKit
        from Foundation import NSData
        ns_png = NSData.dataWithBytes_length_(png, len(png))
        tiff = A.NSImage.alloc().initWithData_(ns_png)
        tiff = tiff.TIFFRepresentation() if tiff is not None else None
        types = [A.NSPasteboardTypePNG] + ([A.NSPasteboardTypeTIFF] if tiff is not None else [])
        self.pb.declareTypes_owner_(types, None)   # clears the pasteboard
        self.pb.setData_forType_(ns_png, A.NSPasteboardTypePNG)
        if tiff is not None:                       # older apps only read TIFF
            self.pb.setData_forType_(tiff, A.NSPasteboardTypeTIFF)


class _X11Clipboard(_Clipboard):
    """Linux/X11: XFixes tells us when anything is copied; xclip moves the data."""

    def __init__(self):
        from Xlib import display
        from Xlib.ext import xfixes
        self.d = display.Display()
        if not self.d.has_extension("XFIXES"):
            raise RuntimeError("XFIXES extension missing")
        self.d.xfixes_query_version()
        self.d.xfixes_select_selection_input(self.d.screen().root, self.d.intern_atom("CLIPBOARD"),
                                             xfixes.XFixesSetSelectionOwnerNotifyMask)
        self.d.flush()
        self.count = 0

    def counter(self):
        while self.d.pending_events():
            self.d.next_event()
            self.count += 1
        return self.count

    def _xclip(self, *args, data: bytes | None = None, timeout=5) -> bytes:
        cmd = ["xclip", "-selection", "clipboard", *args]
        if data is None:
            return subprocess.run(cmd, capture_output=True, timeout=timeout).stdout
        # xclip forks to keep owning the selection: don't wait on its output pipes.
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        p.communicate(data, timeout=timeout)
        return b""

    def _targets(self) -> list[str]:
        return self._xclip("-t", "TARGETS", "-o").decode(errors="ignore").split()

    def read(self) -> str | None:
        # Ask for text explicitly: a plain read of an image-only clipboard returns the image bytes.
        targets = self._targets()
        for t in ("UTF8_STRING", "text/plain;charset=utf-8", "STRING", "TEXT", "text/plain"):
            if t in targets:
                return self._xclip("-t", t, "-o").decode("utf-8", errors="replace")
        return None

    def write(self, text: str):
        self._xclip("-t", "UTF8_STRING", "-i", data=normalize(text).encode("utf-8"))

    def read_image(self):
        targets = self._targets()
        for t in ("image/png", "image/jpeg", "image/bmp"):
            if t in targets:
                data = self._xclip("-t", t, "-o", timeout=10)
                return data or None
        return None

    def write_image(self, png: bytes, im):
        self._xclip("-t", "image/png", "-i", data=png)


def make_clipboard() -> _Clipboard:
    try:
        if IS_WIN:
            return _WinClipboard()
        if IS_MAC:
            return _MacClipboard()
        return _X11Clipboard()
    except Exception as e:  # noqa: BLE001
        log.warning("native clipboard access unavailable (%r); text only, by polling", e)
    return _Clipboard()


# --------------------------------------------------------------------------- #
Announce = Callable[[str, object], None]   # ("text", str) or ("image", (png bytes, header dict))


class ClipSync:
    """Runs a watcher thread while sync is on. Thread-safe."""

    def __init__(self, announce: Announce):
        self.announce = announce
        self.cb: _Clipboard | None = None
        self.lock = threading.Lock()      # serialises clipboard access and state
        self.last_hash: str | None = None
        self.last_raw: str | None = None  # hash of the encoded image bytes (cheap pre-check)
        self.last_counter = None
        self.running = False
        self.thread: threading.Thread | None = None
        self.warned = False

    def _clip(self) -> _Clipboard:
        if self.cb is None:
            self.cb = make_clipboard()
        return self.cb

    def start(self):
        if self.running:
            return
        self.running = True
        self.thread = threading.Thread(target=self._run, name="clipsync", daemon=True)
        self.thread.start()
        log.info("Clipboard sync on")

    def stop(self):
        if self.running:
            self.running = False
            log.info("Clipboard sync off")

    def _run(self):
        with self.lock:
            # Remember what's on the clipboard now, so it isn't broadcast when sync starts.
            try:
                self._read_current(initial=True)
            except Exception as e:  # noqa: BLE001
                log.warning("clipboard read failed: %r", e)
        while self.running:
            time.sleep(POLL)
            try:
                found = None
                with self.lock:
                    found = self._read_current()
                if found:
                    kind, payload = found
                    if kind == "text":
                        log.info("Clipboard text changed here (%d chars); sharing it", len(payload))
                    else:
                        hdr = payload[1]
                        log.info("Clipboard image changed here (%dx%d, %d KB); sharing it",
                                 hdr["w"], hdr["h"], len(payload[0]) // 1024)
                    self.announce(kind, payload)
            except Exception as e:  # noqa: BLE001
                if not self.warned:
                    self.warned = True
                    log.warning("clipboard check failed: %r", e)

    def _read_current(self, initial: bool = False):
        """With the lock held: return ("text"|"image", payload) if the clipboard has new content."""
        cb = self._clip()
        counter = cb.counter()
        if not initial and counter is not None and counter == self.last_counter:
            return None
        self.last_counter = counter
        if cb.secret():
            if not initial:
                log.info("Clipboard holds a concealed item (password manager); not syncing it")
            return None
        text = cb.read()
        if text:
            h = text_hash(text)
            if h == self.last_hash or len(text) > MAX_TEXT:
                self.last_hash = h
                return None
            self.last_hash = h
            return None if initial else ("text", text)
        raw = cb.read_image()
        if raw is None:
            return None
        if isinstance(raw, (bytes, bytearray)):
            raw_hash = hashlib.sha256(raw).hexdigest()
            if raw_hash == self.last_raw:
                return None
            self.last_raw = raw_hash
            im = open_image(bytes(raw))
            png = bytes(raw) if raw[:8] == PNG_SIG else encode_png(im)
        else:
            im = raw
            png = None
        h = image_hash(im)
        if h == self.last_hash:
            return None
        self.last_hash = h
        if initial:
            return None
        if png is None:
            png = encode_png(im)
        if len(png) > MAX_IMAGE:
            log.info("Clipboard image is %d MB; too big to sync", len(png) // 2 ** 20)
            return None
        return "image", (png, {"hash": h, "w": im.size[0], "h": im.size[1], "mime": "image/png"})

    def apply(self, text: str):
        """Put text from another computer on this clipboard (any thread)."""
        if len(text) > MAX_TEXT:
            return
        h = text_hash(text)
        with self.lock:
            if h == self.last_hash:
                return
            cb = self._clip()
            cb.write(text)
            self.last_hash = h
            self.last_counter = cb.counter()
        log.info("Clipboard text updated from another computer (%d chars)", len(text))

    def apply_image(self, data: bytes):
        """Put an image from another computer (PNG or JPEG bytes) on this clipboard (any thread)."""
        if len(data) > MAX_IMAGE:
            return
        im = open_image(data)
        h = image_hash(im)
        with self.lock:
            if h == self.last_hash:
                return
            png = data if data[:8] == PNG_SIG else encode_png(im)
            cb = self._clip()
            cb.write_image(png, im)
            self.last_hash = h
            self.last_raw = hashlib.sha256(png).hexdigest()
            self.last_counter = cb.counter()
        log.info("Clipboard image updated from another computer (%dx%d)", im.size[0], im.size[1])
