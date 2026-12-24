"""Prints how fast this computer captures and encodes its screen (for judging smooth video)."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import agent  # noqa: E402
import video  # noqa: E402

screen = agent.Screen()
screen.refresh_monitors(True)
raw = screen.grab_raw(screen.primary())
t = time.perf_counter()
for _ in range(30):
    raw = screen.grab_raw(screen.primary())
grab = (time.perf_counter() - t) / 30 * 1000
print(f"screen {raw.shape[1]}x{raw.shape[0]}: capture {grab:.1f} ms per picture (at most {1000 / grab:.0f}/s)")
if video.available():
    for name, (w, h, fps, rate) in video.VIDEO.items():
        enc = video.VideoEncoder(raw.shape[1], raw.shape[0], w, h, fps, rate)
        noisy = [raw, raw[::-1].copy()]
        t = time.perf_counter()
        for i in range(30):
            enc.encode(noisy[i % 2], i == 0)
        print(f"  {name}: {enc.size[0]}x{enc.size[1]}, encoding {(time.perf_counter() - t) / 30 * 1000:.1f} ms (time for each at {fps}/s: {1000 / fps:.0f} ms)")
else:
    print("  no video encoder available")
