"""
HomeDesk agent: H.264 video for moving pictures.

A mostly still desktop is best sent as sharp JPEG patches of what changed. Once a good
part of the screen keeps moving (a film, scrolling, dragging a window), real video is far
smaller and smoother. `Motion` decides when to switch, `VideoEncoder` makes the stream and
`RateControl` fits its bitrate to the connection.
"""
from __future__ import annotations

import time
from collections import deque

import numpy as np

try:
    import av
except ImportError:          # everything else keeps working without PyAV
    av = None

# max width, max height, frames per second, max bits per second
VIDEO = {"low": (1280, 800, 24, 1_200_000), "balanced": (1920, 1200, 30, 6_000_000),
         "high": (2560, 1600, 60, 16_000_000)}
MIN_BITRATE = 300_000


def available() -> bool:
    if av is None:
        return False
    try:
        av.codec.Codec("libx264", "w")
        return True
    except Exception:  # noqa: BLE001
        return False


class Motion:
    """Tells film-like motion from ordinary desktop activity."""

    START_AREA, STOP_AREA = 0.02, 0.008     # part of the screen that changed
    START_FRAMES, OF_LAST, WITHIN = 4, 5, 3.0   # moving pictures, among the last ones, in seconds
    STOP_AFTER = 1.0

    def __init__(self):
        self.recent: deque[tuple[float, bool]] = deque(maxlen=self.OF_LAST)
        self.last_move = 0.0
        self.prev: np.ndarray | None = None

    def should_start(self, area: float) -> bool:
        """Call for every picture taken. Counts pictures, not time: on a slow line they are far apart."""
        now = time.monotonic()
        self.recent.append((now, area >= self.START_AREA))
        if sum(moving and now - t < self.WITHIN for t, moving in self.recent) < self.START_FRAMES:
            return False
        self.recent.clear()
        self.last_move, self.prev = now, None
        return True

    def should_stop(self, screen: np.ndarray) -> bool:
        """`screen`: BGRA pixels. Looks at a coarse sample only, so it costs next to nothing."""
        now = time.monotonic()
        sample = screen[::6, ::6, 1].astype(np.int16)
        if self.prev is None or self.prev.shape != sample.shape:
            self.last_move = now
        else:
            h, w = (n // 8 * 8 for n in sample.shape)
            diff = np.abs(sample[:h, :w] - self.prev[:h, :w]) > 6
            if diff.reshape(h // 8, 8, w // 8, 8).any(axis=(1, 3)).mean() >= self.STOP_AREA:
                self.last_move = now
        self.prev = sample
        return now - self.last_move > self.STOP_AFTER


class RateControl:
    """Lowers the bitrate as soon as frames start queueing up on the way, and raises it again slowly."""

    def __init__(self, top: int):
        self.top = top
        self.bitrate = min(top, max(MIN_BITRATE, top // 2))
        self.delays: deque[tuple[float, float]] = deque()
        self.queueing = 0.0
        self.changed = 0.0
        self.held_back = 0.0             # when we last had to skip a frame

    @property
    def base(self) -> float:
        return min((d for _, d in self.delays), default=0.1)

    def acked(self, delay: float):
        """`delay`: from sending a frame until the phone has shown it."""
        now = time.monotonic()
        self.delays.append((now, delay))
        while now - self.delays[0][0] > 30:
            self.delays.popleft()
        self.queueing += 0.3 * (delay - self.base - self.queueing)
        if self.queueing > 0.12 and now - self.changed > 0.5:
            self.bitrate, self.changed = max(MIN_BITRATE, int(self.bitrate * 0.7)), now
        elif self.queueing < 0.04 and now - self.changed > 0.5 and now - self.held_back > 1:
            self.bitrate, self.changed = min(self.top, int(self.bitrate * 1.12)), now

    def may_send(self, waiting: int, oldest: float) -> bool:
        """`waiting`: frames under way, `oldest`: how long the first of them has been."""
        ok = waiting < 2 or (waiting < 20 and oldest < self.base + 0.25)
        if not ok:
            self.held_back = time.monotonic()
        return ok


class VideoEncoder:
    def __init__(self, width: int, height: int, max_w: int, max_h: int, fps: int, bitrate: int):
        k = min(1.0, max_w / width, max_h / height)
        self.source = (width, height)
        self.size = tuple(max(2, round(n * k / 2) * 2) for n in (width, height))    # must be even
        self.n = 0
        c = self.ctx = av.CodecContext.create("libx264", "w")
        c.width, c.height = self.size
        c.pix_fmt = "yuv420p"
        c.framerate = fps
        self.bitrate = 0
        self.set_bitrate(bitrate)
        c.color_range, c.colorspace, c.color_primaries, c.color_trc = 1, 1, 1, 1     # limited range, BT.709
        c.options = {
            "preset": "superfast", "tune": "zerolatency", "profile": "baseline", "forced-idr": "1",
            "x264-params": "keyint=infinite:scenecut=0:repeat-headers=1"}

    def set_bitrate(self, bitrate: int):
        """Works while streaming, too."""
        if abs(bitrate - self.bitrate) > self.bitrate * 0.05:
            self.bitrate = self.ctx.bit_rate = self.ctx.max_bit_rate = bitrate
            # No frame may take much longer to transmit than the others: at most 1/5 s worth of data.
            self.ctx.rc_buffer_size = max(bitrate // 5, 60_000)

    def encode(self, bgra: np.ndarray, key: bool = False) -> bytes:
        frame = av.VideoFrame.from_ndarray(bgra, format="bgra").reformat(
            *self.size, format="yuv420p", dst_colorspace="ITU709", dst_color_range="MPEG", interpolation="FAST_BILINEAR")
        frame.pts = self.n
        self.n += 1
        if key:
            frame.pict_type = av.video.frame.PictureType.I
        return b"".join(bytes(p) for p in self.ctx.encode(frame))
