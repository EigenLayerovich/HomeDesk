"""
Plays HomeDesk's video stream in the real Safari (macOS; `sudo safaridriver --enable` first):
    python safari.py [port of a running hub]
The iPhone uses the same engine.
"""
import asyncio
import base64
import json
import subprocess
import sys
from pathlib import Path

import aiohttp
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import video  # noqa: E402

ABOUT = """return { agent: navigator.userAgent.split(' ').slice(-2).join(' '), secure: isSecureContext, videoSupported,
  VideoDecoder: typeof VideoDecoder, AudioDecoder: typeof AudioDecoder, AudioEncoder: typeof AudioEncoder,
  AudioWorklet: typeof AudioWorkletNode, ClipboardItem: typeof ClipboardItem };"""

# GitHub's virtual Macs have no working graphics memory, so not even ordinary pictures can be drawn on a
# normal canvas there. willReadFrequently keeps this one in ordinary memory, which works everywhere.
# Starts in the background and leaves its progress in window.R, so a hang shows how far it got.
PLAY = """
const [packets, w, h, options] = arguments; const r = window.R = { step: 'start', fed: 0, shown: 0, mostHeldBack: 0 };
(async () => {
  const c = document.createElement('canvas'); c.width = 640; c.height = 360; const g = c.getContext('2d', { willReadFrequently: true }); const delays = [], sent = {};
  const dec = new VideoDecoder({ error: e => { r.error = String(e); }, output: f => { r.shown++; delays.push(performance.now() - sent[f.timestamp]);
    if (options.draw) g.drawImage(f, 0, 0, 640, 360); f.close(); } });
  const bytes = packets.map(p => Uint8Array.from(atob(p), x => x.charCodeAt(0)));
  r.codec = h264Codec(bytes[0]); r.step = 'configure'; dec.configure({ codec: r.codec, optimizeForLatency: true }); r.step = 'decode';
  for (const data of bytes) { if (dec.state !== 'configured') break; sent[r.fed] = performance.now(); dec.decode(new EncodedVideoChunk({ type: r.fed % 40 ? 'delta' : 'key', timestamp: r.fed++, data }));
    await new Promise(x => setTimeout(x, 33)); r.mostHeldBack = Math.max(r.mostHeldBack, r.fed - r.shown); }
  for (let i = 0; i < 80 && r.shown < r.fed; i++) await new Promise(x => setTimeout(x, 100));    // slow machines catch up
  delays.sort((a, b) => a - b);
  r.delay = Math.round(delays[delays.length >> 1]) + ' ms'; if (options.draw) r.corner = [...g.getImageData(20, 20, 1, 1).data].slice(0, 3); r.step = 'done';
})().catch(e => { r.failed = String(e); r.step = 'done'; });
"""


def film(w, h):
    enc, packets = video.VideoEncoder(w, h, w, h, 30, 4_000_000), []
    rng = np.random.default_rng(1)
    noise = np.repeat(np.repeat(rng.integers(0, 255, (h // 4 + 40, w // 4 + 1, 4), np.uint8), 4, 0), 4, 1)
    for i in range(60):
        screen = noise[i * 2:i * 2 + h, :w].copy()
        screen[:h // 5, :w // 5, :3] = (40, 160, 220)              # BGR
        packets.append(base64.b64encode(enc.encode(screen, i % 40 == 0)).decode())
    return packets


async def main(port=8765):
    driver = subprocess.Popen(["safaridriver", "-p", "4444"])
    results = {}
    try:
        async with aiohttp.ClientSession("http://127.0.0.1:4444", timeout=aiohttp.ClientTimeout(total=40)) as s:
            async def call(path, body=None, method="POST"):
                for _ in range(20):
                    try:
                        async with s.request(method, path, json=body) as r:
                            return (await r.json())["value"]
                    except aiohttp.ClientConnectorError:
                        await asyncio.sleep(0.5)

            async def js(script, *args):
                return await call(f"/session/{session}/execute/sync", {"script": script, "args": list(args)})
            session = (await call("/session", {"capabilities": {}}))["sessionId"]
            await call(f"/session/{session}/url", {"url": f"http://localhost:{port}/"})
            await asyncio.sleep(2)
            print(json.dumps(await js(ABOUT)))
            for name, size, options in (("small, not drawn", (640, 360), {"draw": False}), ("small", (640, 360), {"draw": True}),
                                        ("full HD", (1920, 1080), {"draw": True})):
                try:
                    await js(PLAY, film(*size), *size, options)
                    for _ in range(20):
                        await asyncio.sleep(1)
                        results[name] = await js("return window.R || { step: 'the page was reloaded' }")
                        if results[name]["step"] == "done":
                            break
                except asyncio.TimeoutError:
                    results[name] = {"step": "Safari stopped responding", "before": results.get(name)}
                print(f"{name}: {json.dumps(results[name])}", flush=True)
                if results[name]["step"] != "done":
                    break
    finally:
        driver.terminate()
    for name, r in results.items():
        assert r.get("step") == "done" and r["shown"] == r["fed"] == 60, f"{name}: Safari didn't show every frame"
        if "corner" in r:
            assert max(abs(a - b) for a, b in zip(r["corner"], (220, 160, 40))) < 8, f"{name}: wrong colours"
    print("SAFARI PLAYS THE VIDEO")


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
