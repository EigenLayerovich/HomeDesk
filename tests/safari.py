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

PLAY = """
const [packets, done] = arguments;
(async () => {
  const r = { agent: navigator.userAgent.split(' ').slice(-2).join(' '), secure: isSecureContext, videoSupported,
    VideoDecoder: typeof VideoDecoder, AudioDecoder: typeof AudioDecoder, AudioEncoder: typeof AudioEncoder,
    AudioWorklet: typeof AudioWorkletNode, ClipboardItem: typeof ClipboardItem };
  if (typeof VideoDecoder === 'undefined') return done(r);
  try { r.opus = (await AudioDecoder.isConfigSupported({ codec: 'opus', sampleRate: 48000, numberOfChannels: 2 })).supported; } catch (e) { r.opus = String(e); }
  const c = document.createElement('canvas'); c.width = 640; c.height = 360; const g = c.getContext('2d');
  let shown = 0, fed = 0, held = 0; const delays = [], sent = {};
  const dec = new VideoDecoder({ error: e => { r.error = String(e); }, output: f => { shown++; delays.push(performance.now() - sent[f.timestamp]); g.drawImage(f, 0, 0, 640, 360); f.close(); } });
  const bytes = packets.map(p => Uint8Array.from(atob(p), x => x.charCodeAt(0)));
  r.codec = h264Codec(bytes[0]); dec.configure({ codec: r.codec, optimizeForLatency: true });
  for (const data of bytes) { sent[fed] = performance.now(); dec.decode(new EncodedVideoChunk({ type: fed === 0 || fed === 40 ? 'key' : 'delta', timestamp: fed++, data })); await new Promise(x => setTimeout(x, 33)); held = Math.max(held, fed - shown); }
  await new Promise(x => setTimeout(x, 500));
  delays.sort((a, b) => a - b);
  Object.assign(r, { fed, shown, mostHeldBack: held, delay: Math.round(delays[delays.length >> 1]) + ' ms', corner: [...g.getImageData(20, 20, 1, 1).data].slice(0, 3) });
  done(r);
})().catch(e => done({ failed: String(e) }));
"""


async def main(port=8765):
    enc, packets = video.VideoEncoder(1920, 1080, 1920, 1200, 30, 4_000_000), []
    rng = np.random.default_rng(1)
    noise = np.repeat(np.repeat(rng.integers(0, 255, (300, 480, 4), np.uint8), 4, 0), 4, 1)
    for i in range(60):
        screen = noise[i * 2:i * 2 + 1080].copy()
        screen[:200, :200, :3] = (40, 160, 220)              # BGR
        packets.append(base64.b64encode(enc.encode(screen, i in (0, 40))).decode())
    driver = subprocess.Popen(["safaridriver", "-p", "4444"])
    try:
        async with aiohttp.ClientSession("http://127.0.0.1:4444") as s:
            async def call(path, body=None, method="POST"):
                for _ in range(20):
                    try:
                        async with s.request(method, path, json=body) as r:
                            return (await r.json())["value"]
                    except aiohttp.ClientConnectorError:
                        await asyncio.sleep(0.5)
            session = (await call("/session", {"capabilities": {}}))["sessionId"]
            await call(f"/session/{session}/timeouts", {"script": 30000})
            await call(f"/session/{session}/url", {"url": f"http://localhost:{port}/"})
            await asyncio.sleep(2)
            r = await call(f"/session/{session}/execute/async", {"script": PLAY, "args": [packets]})
            print(json.dumps(r, indent=1))
            await call(f"/session/{session}", method="DELETE")
    finally:
        driver.terminate()
    assert r.get("shown") == r.get("fed") == 60, "Safari didn't show every frame"
    assert max(abs(a - b) for a, b in zip(r["corner"], (220, 160, 40))) < 8, "wrong colours"
    print("SAFARI PLAYS THE VIDEO")


asyncio.run(main(*sys.argv[1:]))
