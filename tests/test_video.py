"""Tests for the decisions behind smooth video (no screen or network needed)."""
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import video  # noqa: E402


class Clock:
    def __init__(self, test):
        self.now = 100.0
        p = mock.patch.object(video.time, "monotonic", lambda: self.now)
        p.start()
        test.addCleanup(p.stop)


class MotionTest(unittest.TestCase):
    def run_areas(self, areas, step):
        clock, m = Clock(self), video.Motion()
        for a in areas:
            clock.now += step
            if m.should_start(a):
                return True
        return False

    def test_film_starts_video_even_on_a_slow_line(self):
        for step in (1 / 30, 1 / 20, 0.27, 0.6):
            self.assertTrue(self.run_areas([0.4] * 6, step), step)

    def test_ordinary_work_does_not(self):
        self.assertFalse(self.run_areas([0.002] * 200, 0.05), "typing")
        self.assertFalse(self.run_areas([1.0, 0, 0, 0, 0] * 20, 0.05), "opening windows now and then")

    def test_stops_when_the_picture_is_still(self):
        clock, m = Clock(self), video.Motion()
        rng = np.random.default_rng(0)
        for _ in range(60):
            clock.now += 1 / 30
            self.assertFalse(m.should_stop(rng.integers(0, 255, (480, 640, 4), np.uint8)))
        still, stopped = np.zeros((480, 640, 4), np.uint8), 0
        for i in range(60):
            clock.now += 1 / 30
            stopped = stopped or (m.should_stop(still) and i)
        self.assertAlmostEqual(stopped / 30, 1.0, delta=0.2)


class RateTest(unittest.TestCase):
    def test_follows_the_connection(self):
        clock, r = Clock(self), video.RateControl(6_000_000)

        def seconds(n, line):             # a simple line: what doesn't fit queues up
            queue = 0.0
            for _ in range(n * 30):
                clock.now += 1 / 30
                queue = max(0.0, queue + (r.bitrate - line) / 30 / line)
                r.acked(0.08 + min(queue, 1.0))
        seconds(15, 20_000_000)
        self.assertEqual(r.bitrate, 6_000_000)
        seconds(10, 1_500_000)
        self.assertLess(r.bitrate, 1_800_000)
        seconds(20, 20_000_000)
        self.assertEqual(r.bitrate, 6_000_000)
        seconds(20, 1000)
        self.assertEqual(r.bitrate, video.MIN_BITRATE)


@unittest.skipUnless(video.available(), "needs PyAV with libx264")
class EncoderTest(unittest.TestCase):
    def test_stream_decodes_and_keeps_colours(self):
        import av
        enc = video.VideoEncoder(1281, 721, 1920, 1200, 30, 4_000_000)       # odd sizes exist, too
        self.assertEqual([n % 2 for n in enc.size], [0, 0])
        dec = av.CodecContext.create("h264", "r")
        screen = np.zeros((721, 1281, 4), np.uint8)
        screen[:, :, :3], screen[200:500, 300:900, :3] = (40, 160, 220), (200, 60, 30)
        shown, keys = [], []
        for i in range(30):
            if i == 15:
                enc.set_bitrate(500_000)
            data = enc.encode(screen, key=i in (0, 20))
            keys.append(b"\0\0\1\x67" in data[:8] or b"\0\0\0\1\x67" in data[:8])
            shown += dec.decode(av.Packet(data))
        self.assertEqual([i for i, k in enumerate(keys) if k], [0, 20])
        self.assertGreaterEqual(len(shown), 28)
        rgb = shown[-1].reformat(format="bgr24", src_colorspace="ITU709").to_ndarray()
        self.assertLess(np.abs(rgb[50, 50].astype(int) - (40, 160, 220)).max(), 6)
        self.assertLess(np.abs(rgb[350, 600].astype(int) - (200, 60, 30)).max(), 6)


if __name__ == "__main__":
    unittest.main()
