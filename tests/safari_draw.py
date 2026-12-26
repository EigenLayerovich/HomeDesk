"""Temporary: which ways of drawing work in Safari on this machine? Each in a fresh Safari."""
import asyncio
import json
import subprocess
import sys

import aiohttp

from safari import film

RUN = """
const [packets, way] = arguments; const r = window.R = { step: 'start', fed: 0, drawn: 0 };
(async () => {
  const c = document.createElement('canvas'); c.width = 640; c.height = 360; document.body.appendChild(c);
  const gl = way === 'webgl' && c.getContext('webgl');
  const g = !gl && c.getContext('2d', way === 'software canvas' ? { alpha: false, willReadFrequently: true } : { alpha: false });
  if (gl) { const sh = (t, s) => { const x = gl.createShader(t); gl.shaderSource(x, s); gl.compileShader(x); return x; }; const p = gl.createProgram();
    gl.attachShader(p, sh(gl.VERTEX_SHADER, 'attribute vec2 a;varying vec2 t;void main(){t=vec2(a.x,1.-a.y);gl_Position=vec4(a*2.-1.,0,1);}')); gl.attachShader(p, sh(gl.FRAGMENT_SHADER, 'precision mediump float;varying vec2 t;uniform sampler2D s;void main(){gl_FragColor=texture2D(s,t);}'));
    gl.linkProgram(p); gl.useProgram(p); gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0,0,1,0,0,1,1,1]), gl.STATIC_DRAW); gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0,2,gl.FLOAT,false,0,0);
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture()); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE); }
  if (way === 'control: ordinary pictures') {
    const o = document.createElement('canvas'); o.width = 640; o.height = 360; const h = o.getContext('2d'); 
    for (let i = 0; i < 60; i++) { h.fillStyle = `rgb(${i * 4},160,40)`; h.fillRect(0, 0, 640, 360); const blob = await new Promise(x => o.toBlob(x, 'image/jpeg')); const b = await createImageBitmap(blob); r.fed++; g.drawImage(b, 0, 0); b.close(); r.drawn++; await new Promise(x => setTimeout(x, 20)); }
    r.step = 'done'; return;
  }
  const dec = new VideoDecoder({ error: e => { r.error = String(e); }, output: async f => {
    r.format = f.format; r.at = 'draw ' + r.drawn;
    if (gl) { gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, f); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4); }
    else if (way === 'via ImageBitmap') { const b = await createImageBitmap(f); g.drawImage(b, 0, 0, 640, 360); b.close(); }
    else g.drawImage(f, 0, 0, 640, 360);
    f.close(); r.drawn++; r.at = ''; } });
  const bytes = packets.map(p => Uint8Array.from(atob(p), x => x.charCodeAt(0)));
  dec.configure({ codec: h264Codec(bytes[0]), optimizeForLatency: true }); r.step = 'decode';
  for (const data of bytes) { if (dec.state !== 'configured') break; dec.decode(new EncodedVideoChunk({ type: r.fed % 40 ? 'delta' : 'key', timestamp: r.fed++, data })); await new Promise(x => setTimeout(x, 33)); }
  await new Promise(x => setTimeout(x, 700)); if (g) r.corner = [...g.getImageData(20, 20, 1, 1).data].slice(0, 3); r.step = 'done';
})().catch(e => { r.failed = String(e); r.step = 'done'; });
"""


async def one(way, packets, port):
    subprocess.run(["killall", "-9", "Safari", "safaridriver"], capture_output=True)
    await asyncio.sleep(1)
    driver, r = subprocess.Popen(["safaridriver", "-p", "4444"], stderr=subprocess.DEVNULL), None
    try:
        async with aiohttp.ClientSession("http://127.0.0.1:4444", timeout=aiohttp.ClientTimeout(total=15)) as s:
            async def call(path, body):
                for _ in range(20):
                    try:
                        async with s.post(path, json=body) as x:
                            return (await x.json())["value"]
                    except aiohttp.ClientConnectorError:
                        await asyncio.sleep(0.5)
            sid = (await call("/session", {"capabilities": {}}))["sessionId"]
            await call(f"/session/{sid}/url", {"url": f"http://localhost:{port}/"})
            await asyncio.sleep(1.5)
            await call(f"/session/{sid}/execute/sync", {"script": RUN, "args": [packets, way]})
            for _ in range(12):
                await asyncio.sleep(1)
                r = await call(f"/session/{sid}/execute/sync", {"script": "return window.R || {step: 'page was reloaded'}", "args": []})
                if r.get("step") in ("done", "page was reloaded"):
                    return r
            return dict(r, step="never finished")
    except asyncio.TimeoutError:
        return {"step": "SAFARI HANGS", "last seen": r}
    except Exception as e:  # noqa: BLE001
        return {"step": "test problem", "error": repr(e), "last seen": r}
    finally:
        driver.kill()


async def main(port=8765):
    packets = film(640, 360)
    for way in ("control: ordinary pictures", "drawImage (as published)", "software canvas", "via ImageBitmap", "webgl", "drawImage (as published)"):
        print(f"{way}: {json.dumps(await one(way, packets, port))}", flush=True)


asyncio.run(main(*sys.argv[1:]))
