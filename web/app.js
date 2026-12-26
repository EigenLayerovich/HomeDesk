'use strict';
/* HomeDesk web client: works on iPhone/iPad (Safari), Android (Chrome) and desktop browsers. */

const $ = (s, el = document) => el.querySelector(s);
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const svg = (body) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`;
const ICONS = {
  devices: svg('<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>'),
  layout: svg('<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M12 4v16"/>'),
  close: svg('<path d="M6 6l12 12M18 6L6 18"/>'),
  keyboard: svg('<rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10"/>'),
  keys: svg('<path d="M9 6a3 3 0 1 0-3 3h12a3 3 0 1 0-3-3v12a3 3 0 1 0 3-3H6a3 3 0 1 0 3 3z"/>'),
  trackpad: svg('<rect x="4" y="3" width="16" height="18" rx="3"/><path d="M4 15h16M12 15v6"/>'),
  direct: svg('<path d="M9 11V5a2 2 0 0 1 4 0v6M13 10a2 2 0 0 1 4 0v1M17 11a2 2 0 0 1 4 0v4a7 7 0 0 1-7 7h-1a7 7 0 0 1-6-3l-2.6-4.4a1.8 1.8 0 0 1 3-2L9 15"/>'),
  fit: svg('<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>'),
  clipboard: svg('<rect x="6" y="4" width="12" height="17" rx="2"/><path d="M9 3h6v3H9z"/>'),
  file: svg('<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M12 10v6M9.5 13.5 12 16l2.5-2.5"/>'),
  audioOn: svg('<path d="M4 9h4l5-4v14l-5-4H4z"/><path d="M16.5 8.5a5 5 0 0 1 0 7M19 6a8.5 8.5 0 0 1 0 12"/>'),
  audioOff: svg('<path d="M4 9h4l5-4v14l-5-4H4z"/><path d="M17 9.5l5 5M22 9.5l-5 5"/>'),
  micOn: svg('<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>'),
  micOff: svg('<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3M4 4l16 16"/>'),
  settings: svg('<path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/>'),
};
const CURSOR_SVG = '<svg class="cursor" viewBox="0 0 22 22"><path d="M3 1.5v16.2l4.3-4.1 3 6.9 2.7-1.2-3-6.8h6z" fill="#fff" stroke="#000" stroke-width="1.2" stroke-linejoin="round"/></svg>';

const IS_TOUCH = matchMedia('(pointer: coarse)').matches;
const LOCAL_MAC = /Mac|iPhone|iPad/.test(navigator.platform) || /Mac OS/.test(navigator.userAgent);

const prefs = Object.assign({ mode: 'trackpad', speed: 1.0, swap: false, quality: 'balanced', video: true },
  JSON.parse(localStorage.getItem('hd_prefs') || '{}'));
const savePrefs = () => localStorage.setItem('hd_prefs', JSON.stringify(prefs));

// --------------------------------------------------------------------------- UI helpers
let toastTimer;
function toast(msg, ms = 2200) {
  const t = $('#toast');
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, ms);
}
function showScreen(id) {
  for (const s of ['login', 'dash', 'session']) $('#' + s).hidden = s !== id;
}
let openSheetId = null;
function openSheet(id) {
  closeSheet();
  openSheetId = id;
  $('#sheet-backdrop').hidden = false;
  $('#' + id).hidden = false;
}
function closeSheet() {
  if (!openSheetId) return;
  $('#' + openSheetId).hidden = true;
  $('#sheet-backdrop').hidden = true;
  openSheetId = null;
}
async function api(path, opts = {}) {
  const r = await fetch(path, Object.assign({ credentials: 'same-origin' }, opts));
  if (r.status === 401 && !path.endsWith('/login')) { showLogin(); throw new Error('unauthorized'); }
  return r;
}
function platformOf(osLabel) {
  const s = (osLabel || '').toLowerCase();
  return s.includes('mac') || s.includes('darwin') ? 'mac' : s.includes('win') ? 'win' : 'linux';
}

// --------------------------------------------------------------------------- Sticky modifiers
const Mods = {
  state: { ctrl: 0, alt: 0, shift: 0, cmd: 0 }, // 0 off, 1 once, 2 locked
  lastTap: {},
  active() { return Object.keys(this.state).filter(k => this.state[k]); },
  tap(k) {
    const now = Date.now();
    if (this.state[k] === 1 && now - (this.lastTap[k] || 0) < 400) this.state[k] = 2;
    else this.state[k] = this.state[k] ? 0 : 1;
    this.lastTap[k] = now;
    renderKeybar();
  },
  consume() {
    let changed = false;
    for (const k in this.state) if (this.state[k] === 1) { this.state[k] = 0; changed = true; }
    if (changed) renderKeybar();
  },
};

// --------------------------------------------------------------------------- Session
class Session {
  constructor(dev) {
    this.dev = dev;
    this.id = dev.id;
    this.platform = platformOf(dev.os);
    this.monitors = dev.monitors || [];
    this.mon = null;
    this.W = 0; this.H = 0;
    this.zoom = 1; this.fit = 1; this.scale = 1; this.tx = 0; this.ty = 0;
    this.remote = { x: 0.5, y: 0.5 };
    this.local = { x: 0.5, y: 0.5 };
    this.localAt = 0;
    this.status = 'connecting';
    this.closed = false;
    this.paused = false;
    this.failures = 0;
    this.gotFrame = false;
    this.chain = Promise.resolve();
    this.vpending = new Map();               // video frames being decoded: seq -> size
    this.vframes = this.vgood = 0;
    this.held = new Set();

    const pane = document.createElement('div');
    pane.className = 'pane';
    pane.tabIndex = 0;
    pane.innerHTML = `<div class="stage"><canvas></canvas></div>${CURSOR_SVG}
      <div class="pane-label"></div><div class="overlay"><div class="spinner"></div><div class="msg">Connecting…</div></div>`;
    this.pane = pane;
    this.stage = $('.stage', pane);
    this.canvas = $('canvas', pane);
    this.ctx = this.canvas.getContext('2d', { alpha: false });
    this.cursorEl = $('.cursor', pane);
    this.overlay = $('.overlay', pane);
    $('.pane-label', pane).textContent = dev.name;
    new ResizeObserver(() => this.layout()).observe(pane);
    attachPointerInput(this);
    this.connect();
  }

  setOverlay(msg, spin = true) {
    if (msg === null) { this.overlay.hidden = true; return; }
    this.overlay.hidden = false;
    $('.msg', this.overlay).textContent = msg;
    $('.spinner', this.overlay).hidden = !spin;
  }

  connect() {
    if (this.closed) return;
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = new WebSocket(`${proto}://${location.host}/ws/view/${encodeURIComponent(this.id)}`);
    ws.binaryType = 'arraybuffer';
    this.ws = ws;
    this.gotFrame = false;
    ws.onopen = () => {
      this.failures = 0;
      this.resetVideo();
      this.send(viewConfig());
      if (this.mon) this.send({ t: 'mon', i: this.mon });
      if (this.paused) this.send({ t: 'pause' });
      if (this.audioWanted) this.send(AudioOut.request(true));
      if (this.micWanted) this.send(MicIn.request(this, true));
    };
    ws.onmessage = (e) => {
      if (typeof e.data === 'string') this.onMessage(JSON.parse(e.data));
      else {
        const kind = new Uint8Array(e.data, 0, 1)[0];
        if (kind === 1) this.onFrame(e.data);
        else if (kind === 8) this.onVideo(e.data);
        else if (kind === 5) AudioOut.feed(this, e.data);
      }
    };
    ws.onclose = () => {
      if (this.ws !== ws || this.closed) return;
      this.failures++;
      if (this.status !== 'offline') this.status = 'reconnecting';
      this.setOverlay(this.status === 'offline' ? `${this.dev.name} is offline. Waiting for it to come back…`
        : 'Connection lost. Reconnecting…');
      App.renderTabs();
      if (this.failures === 3) api('/api/me').then(r => r.json()).then(j => { if (!j.authed) showLogin(); }).catch(() => {});
      setTimeout(() => this.connect(), Math.min(1000 * 2 ** Math.min(this.failures - 1, 3), 8000));
    };
  }

  send(obj) {
    if (this.ws && this.ws.readyState === 1) this.ws.send(JSON.stringify(obj));
  }

  onMessage(m) {
    switch (m.t) {
      case 'hello':
        Object.assign(this.dev, m.device);
        this.platform = platformOf(m.device.os);
        this.monitors = m.device.monitors || [];
        this.status = 'online';
        this.setOverlay(this.gotFrame ? null : 'Waiting for picture…');
        App.renderTabs();
        if (App.activeSession() === this) renderKeybar();
        break;
      case 'state':
        if (m.mon) this.mon = m.mon;
        if (m.audio) this.audioInfo = m.audio;
        if (m.platform) this.platform = m.platform === 'darwin' ? 'mac' : m.platform.startsWith('win') ? 'win' : 'linux';
        if (openSheetId === 'sheet-settings' && App.activeSession() === this) renderSettings();
        break;
      case 'monitors':
        this.monitors = m.monitors || [];
        if (openSheetId === 'sheet-settings' && App.activeSession() === this) renderSettings();
        break;
      case 'cursor':
        this.remote = { x: m.x, y: m.y };
        if (Date.now() - this.localAt > 700) this.local = { x: clamp(m.x, 0, 1), y: clamp(m.y, 0, 1) };
        this.drawCursor();
        break;
      case 'offline':
        this.status = 'offline';
        break;
      case 'toast':
        toast(`${this.dev.name}: ${m.msg}`);
        break;
      case 'audio':
        if (m.state === 'error') {
          toast(`${this.dev.name}: no audio. ${m.msg}`, 5000);
          if (App.activeSession() === this) { AudioOut.on = false; updateToolbar(); App.syncAudio(); }
        } else if (m.state === 'on' && App.activeSession() === this) {
          toast(`Sound on · ${this.dev.name}`);
        }
        break;
      case 'mic':
        if (m.state === 'error') {
          toast(`${this.dev.name}: microphone failed. ${m.msg}`, 5000);
          if (App.activeSession() === this) MicIn.stop();
        } else if (m.state === 'on' && App.activeSession() === this) {
          toast(`Microphone → ${m.target}${m.virtual ? ' (apps can use it as a mic)' : ''}`, 3500);
        }
        break;
      case 'mic_targets':
        this.micTargets = m.targets || [];
        if (openSheetId === 'sheet-settings' && App.activeSession() === this) renderSettings();
        break;
      case 'ls':
        if (m.req === Files.req) Files.render(this, m);
        break;
      case 'clip':
        $('#clip-text').value = m.text;
        toast(m.text ? `Got clipboard from ${this.dev.name}` : 'Remote clipboard is empty');
        break;
    }
  }

  onFrame(buf) {
    const ws = this.ws;
    this.chain = this.chain.then(() => this.drawFrame(buf, ws)).catch((e) => console.warn('frame', e));
  }

  async drawFrame(buf, ws) {
    const dv = new DataView(buf);
    const W = dv.getUint16(1), H = dv.getUint16(3), n = dv.getUint16(5);
    let off = 7;
    const rects = [];
    for (let i = 0; i < n; i++) {
      const x = dv.getUint16(off), y = dv.getUint16(off + 2), len = dv.getUint32(off + 8);
      off += 12;
      rects.push({ x, y, blob: new Blob([new Uint8Array(buf, off, len)], { type: 'image/jpeg' }) });
      off += len;
    }
    const images = await Promise.all(rects.map(r => decodeImage(r.blob)));
    await this.videoDrained();                // a patch belongs on top of the video frames before it
    if (W !== this.W || H !== this.H) {
      this.canvas.width = W; this.canvas.height = H;
      this.W = W; this.H = H;
      this.layout();
    }
    images.forEach((img, i) => {
      this.ctx.drawImage(img, rects[i].x, rects[i].y);
      if (img.close) img.close();
    });
    if (ws === this.ws) this.send({ t: 'ack' });
    this.pictureArrived();
  }
  pictureArrived() {
    if (!this.gotFrame) {
      this.gotFrame = true;
      this.status = 'online';
      this.setOverlay(null);
      App.renderTabs();
    }
  }

  // ---- H.264 video (while something is moving) ----
  // Packet: [8][key u8][width u16][height u16][seq u32][H.264, Annex B]. Width and height are those
  // of the canvas; the video itself may be smaller. Every packet is confirmed once, in order.
  onVideo(buf) {
    const ws = this.ws;
    this.chain = this.chain.then(() => this.feedVideo(buf, ws)).catch((e) => console.warn('video', e));
  }
  feedVideo(buf, ws) {
    if (ws !== this.ws) return;
    const dv = new DataView(buf);
    const key = dv.getUint8(1) === 1, W = dv.getUint16(2), H = dv.getUint16(4), seq = dv.getUint32(6);
    const data = new Uint8Array(buf, 10);
    if (key) {
      const codec = h264Codec(data);
      if (!this.vdec || this.vdec.state !== 'configured' || this.vcodec !== codec) this.openVideo(codec);
    }
    if (!this.vdec || this.vdec.state !== 'configured') {      // can't start in the middle of a stream
      this.send({ t: 'ack', seq });
      this.askKeyframe();
      return;
    }
    this.vpending.set(seq, { W, H });
    this.watchVideo();
    try {
      this.vdec.decode(new EncodedVideoChunk({ type: key ? 'key' : 'delta', timestamp: seq, data }));
    } catch (e) { this.videoFailed(e); }
  }
  openVideo(codec) {
    this.resetVideo();
    const dec = new VideoDecoder({
      output: (frame) => { if (dec === this.vdec) this.showVideo(frame); else frame.close(); },
      error: (e) => { if (dec === this.vdec) this.videoFailed(e); },
    });
    this.vdec = dec;
    this.vcodec = codec;
    dec.configure({ codec, optimizeForLatency: true });
  }
  showVideo(frame) {
    const seq = frame.timestamp, info = this.vpending.get(seq);
    if (info) {                                               // else: it came too late, a patch covers it
      if (info.W !== this.W || info.H !== this.H) {
        this.canvas.width = this.W = info.W;
        this.canvas.height = this.H = info.H;
        this.layout();
      }
      this.ctx.drawImage(frame, 0, 0, this.W, this.H);
      this.vframes++;
      this.vshown = performance.now();
      if (++this.vgood > 1800) this.vfailures = 0;           // a minute without trouble
      this.confirmVideo(seq);
      this.pictureArrived();
    }
    frame.close();
  }
  // Some decoders neither deliver a picture nor report an error. Don't let the screen freeze on them.
  watchVideo() {
    if (this.vtimer) return;
    const since = performance.now(), dec = this.vdec;
    this.vtimer = setTimeout(() => {
      this.vtimer = null;
      if (dec !== this.vdec || !this.vpending.size) return;
      if ((this.vshown || 0) < since) this.videoFailed(new Error('no picture for 2 seconds'));
      else this.watchVideo();
    }, 2000);
  }
  confirmVideo(seq) {
    this.vpending.delete(seq);
    this.send({ t: 'ack', seq });
    if (!this.vpending.size && this.vdrain) { this.vdrain(); this.vdrain = null; }
  }
  videoDrained() {
    if (!this.vpending.size) return undefined;
    return new Promise((resolve) => {
      this.vdrain = resolve;
      setTimeout(() => {
        [...this.vpending.keys()].forEach(s => this.confirmVideo(s));
        resolve();
      }, 400);
    });
  }
  askKeyframe() {
    if (Date.now() - (this.vasked || 0) < 1000) return;
    this.vasked = Date.now();
    this.send({ t: 'keyframe' });
  }
  videoFailed(e) {
    console.warn('video decoder', e);
    const waiting = [...this.vpending.keys()];
    this.resetVideo();
    waiting.forEach(seq => this.send({ t: 'ack', seq }));
    this.vfailures = (this.vfailures || 0) + 1;
    this.vgood = 0;
    if (this.vfailures >= 3) this.send({ t: 'cfg', video: false });  // this phone can't play it: pictures only
    else { this.vasked = 0; this.askKeyframe(); }
  }
  resetVideo() {
    if (this.vdec && this.vdec.state !== 'closed') { try { this.vdec.close(); } catch (_) { /* ignore */ } }
    this.vdec = null;
    clearTimeout(this.vtimer);
    this.vtimer = null;
    this.vpending = new Map();
    if (this.vdrain) { this.vdrain(); this.vdrain = null; }
  }

  // ---- view transform ----
  layout() {
    const pw = this.pane.clientWidth, ph = this.pane.clientHeight;
    if (!this.W || !pw || !ph) return;
    this.fit = Math.min(pw / this.W, ph / this.H);
    this.scale = this.fit * this.zoom;
    this.clampPan();
    this.apply();
  }
  clampPan() {
    const pw = this.pane.clientWidth, ph = this.pane.clientHeight;
    const sw = this.W * this.scale, sh = this.H * this.scale;
    this.tx = sw <= pw ? (pw - sw) / 2 : clamp(this.tx, pw - sw, 0);
    this.ty = sh <= ph ? (ph - sh) / 2 : clamp(this.ty, ph - sh, 0);
  }
  apply() {
    this.stage.style.width = this.W + 'px';
    this.stage.style.height = this.H + 'px';
    this.stage.style.transform = `translate(${this.tx}px,${this.ty}px) scale(${this.scale})`;
    this.drawCursor();
  }
  zoomAt(z, cx, cy) {
    z = clamp(z, 1, 6);
    const rx = (cx - this.tx) / this.scale, ry = (cy - this.ty) / this.scale;
    this.zoom = z;
    this.scale = this.fit * z;
    this.tx = cx - rx * this.scale;
    this.ty = cy - ry * this.scale;
    this.clampPan();
    this.apply();
  }
  resetZoom() { this.zoom = 1; this.layout(); }
  cursorPos() {
    const useLocal = prefs.mode === 'trackpad' && IS_TOUCH;
    const c = useLocal ? this.local : this.remote;
    return { x: this.tx + c.x * this.W * this.scale, y: this.ty + c.y * this.H * this.scale };
  }
  drawCursor() {
    const p = this.cursorPos();
    const visible = this.W && this.remote.x >= 0 && this.remote.x <= 1 && this.remote.y >= 0 && this.remote.y <= 1;
    this.cursorEl.style.display = visible || prefs.mode === 'trackpad' ? '' : 'none';
    this.cursorEl.style.transform = `translate(${p.x}px,${p.y}px)`;
  }
  followCursor() {
    if (this.zoom <= 1) return;
    const p = this.cursorPos(), m = 50;
    const pw = this.pane.clientWidth, ph = this.pane.clientHeight;
    if (p.x < m) this.tx += m - p.x; else if (p.x > pw - m) this.tx -= p.x - (pw - m);
    if (p.y < m) this.ty += m - p.y; else if (p.y > ph - m) this.ty -= p.y - (ph - m);
    this.clampPan();
    this.apply();
  }
  toRemote(clientX, clientY) {
    const r = this.pane.getBoundingClientRect();
    return {
      x: clamp((clientX - r.left - this.tx) / (this.W * this.scale), 0, 1),
      y: clamp((clientY - r.top - this.ty) / (this.H * this.scale), 0, 1),
    };
  }

  // ---- input helpers ----
  queueMove(x, y) {
    this.pendingMove = { x: +x.toFixed(5), y: +y.toFixed(5) };
    if (!this.moveRaf) this.moveRaf = requestAnimationFrame(() => { this.moveRaf = 0; this.flushMove(); });
  }
  flushMove() {
    if (this.pendingMove) { this.send({ t: 'move', ...this.pendingMove }); this.pendingMove = null; }
  }
  // Run a mouse action with sticky modifiers (e.g. Cmd+click) held down.
  withMods(fn) {
    const mods = Mods.active();
    mods.forEach(k => this.send({ t: 'key', k, a: 'down' }));
    fn();
    mods.reverse().forEach(k => this.send({ t: 'key', k, a: 'up' }));
    if (mods.length) Mods.consume();
  }
  click(b = 'left', pos = null) {
    this.flushMove();
    this.withMods(() => this.send(Object.assign({ t: 'click', b }, pos || {})));
  }
  pressKey(k) {
    const mods = Mods.active();
    if (mods.length) { this.send({ t: 'combo', keys: [...mods, k] }); Mods.consume(); }
    else this.send({ t: 'key', k, a: 'press' });
  }
  typeText(text) {
    const mods = Mods.active();
    if (mods.length && text.length === 1 && text !== '\n') {
      this.send({ t: 'combo', keys: [...mods, text.toLowerCase()] });
      Mods.consume();
    } else if (text) {
      this.send({ t: 'type', text });
    }
  }

  pause() { if (!this.paused) { this.paused = true; this.send({ t: 'pause' }); } }
  resume() { if (this.paused) { this.paused = false; this.resetVideo(); this.send({ t: 'resume' }); } }
  close() {
    this.closed = true;
    this.send({ t: 'release' });
    this.resetVideo();
    if (this.ws) this.ws.close();
    this.pane.remove();
  }
}

// Can this browser play the video stream? (Needs HTTPS or localhost.) Known a moment after start.
let videoSupported = false;
const viewConfig = () => ({ t: 'cfg', preset: prefs.quality, video: videoSupported && prefs.video });
(async () => {
  if (!window.VideoDecoder) return;
  try {
    videoSupported = (await VideoDecoder.isConfigSupported({ codec: 'avc1.42C028', optimizeForLatency: true })).supported;
  } catch (_) { return; }
  if (videoSupported) App.sessions.forEach(s => s.send(viewConfig()));
})();
// Codec name with profile and level, from the stream's own header (NAL unit type 7).
function h264Codec(d) {
  for (let i = 0; i + 7 < d.length && i < 200; i++) {
    if (d[i] === 0 && d[i + 1] === 0 && d[i + 2] === 1 && (d[i + 3] & 31) === 7) {
      return 'avc1.' + [d[i + 4], d[i + 5], d[i + 6]].map(b => b.toString(16).padStart(2, '0')).join('').toUpperCase();
    }
  }
  return 'avc1.42C028';
}

function decodeImage(blob) {
  if (window.createImageBitmap) return createImageBitmap(blob);
  return new Promise((res, rej) => {
    const img = new Image();
    const url = URL.createObjectURL(blob);
    img.onload = () => { URL.revokeObjectURL(url); res(img); };
    img.onerror = rej;
    img.src = url;
  });
}

// --------------------------------------------------------------------------- Pointer input
function attachPointerInput(s) {
  const pane = s.pane;
  let g = null;          // current touch gesture
  let lastTapEnd = 0, lastTapPos = null;

  const local = (t) => { const r = pane.getBoundingClientRect(); return { x: t.clientX - r.left, y: t.clientY - r.top }; };
  const center = (ts) => ({ x: (ts[0].clientX + ts[1].clientX) / 2, y: (ts[0].clientY + ts[1].clientY) / 2 });
  const dist = (ts) => Math.hypot(ts[0].clientX - ts[1].clientX, ts[0].clientY - ts[1].clientY);
  const isActive = () => App.activeSession() === s;

  pane.addEventListener('touchstart', (e) => {
    e.preventDefault();
    if (!isActive()) { App.setActive(s.id); g = { ignore: true }; return; }
    const ts = e.touches;
    if (!g || g.ignore && ts.length === e.changedTouches.length) {
      const t = ts[0];
      const now = Date.now();
      const p = { x: t.clientX, y: t.clientY };
      g = { start: now, n: 1, maxN: ts.length, moved: false, p0: p, last: p, dragging: false,
            armed: lastTapPos && now - lastTapEnd < 300 && Math.hypot(p.x - lastTapPos.x, p.y - lastTapPos.y) < 40 };
      g.longTimer = setTimeout(() => {
        if (g && g.n === 1 && !g.moved && !g.dragging) {
          g.consumed = true;
          if (navigator.vibrate) navigator.vibrate(12);
          if (prefs.mode === 'direct') s.click('right', s.toRemote(p.x, p.y));
          else s.click('right');
        }
      }, 550);
    }
    g.maxN = Math.max(g.maxN, ts.length);
    g.n = ts.length;
    if (ts.length === 2) {
      clearTimeout(g.longTimer);
      if (g.dragging) { s.flushMove(); s.send({ t: 'up', b: 'left' }); g.dragging = false; }
      g.two = { d0: dist(ts), c0: center(ts), clast: center(ts), z0: s.zoom, mode: null };
    }
  }, { passive: false });

  pane.addEventListener('touchmove', (e) => {
    e.preventDefault();
    if (!g || g.ignore) return;
    const ts = e.touches;
    if (ts.length === 1 && g.maxN === 1) {
      const t = ts[0];
      const p = { x: t.clientX, y: t.clientY };
      const dx = p.x - g.last.x, dy = p.y - g.last.y;
      if (!g.moved && Math.hypot(p.x - g.p0.x, p.y - g.p0.y) < 8) return;
      if (!g.moved) {
        g.moved = true;
        clearTimeout(g.longTimer);
        if (g.consumed) return;
        if (prefs.mode === 'direct') {
          const r = s.toRemote(g.p0.x, g.p0.y);
          s.send({ t: 'move', ...r });
          s.send({ t: 'down', b: 'left' });
          g.dragging = true;
        } else if (g.armed) {
          s.flushMove();
          s.send({ t: 'down', b: 'left' });
          g.dragging = true;
        }
      }
      g.last = p;
      if (g.consumed) return;
      if (prefs.mode === 'direct') {
        const r = s.toRemote(p.x, p.y);
        s.queueMove(r.x, r.y);
      } else {
        const d = Math.hypot(dx, dy);
        const k = prefs.speed * (1 + Math.min(d / 10, 1.8)) / s.scale;
        s.local.x = clamp(s.local.x + dx * k / s.W, 0, 1);
        s.local.y = clamp(s.local.y + dy * k / s.H, 0, 1);
        s.localAt = Date.now();
        s.queueMove(s.local.x, s.local.y);
        s.drawCursor();
        s.followCursor();
      }
    } else if (ts.length === 2 && g.two) {
      const c = center(ts), d = dist(ts), tw = g.two;
      if (!tw.mode) {
        if (Math.abs(d - tw.d0) > 35) tw.mode = 'zoom';
        else if (Math.hypot(c.x - tw.c0.x, c.y - tw.c0.y) > 10) tw.mode = 'scroll';
      }
      if (tw.mode === 'zoom') {
        const r = pane.getBoundingClientRect();
        // keep the point under the fingers fixed while zooming / panning
        const z = clamp(tw.z0 * d / tw.d0, 1, 6);
        const lc = { x: c.x - r.left, y: c.y - r.top };
        const pc = { x: tw.clast.x - r.left, y: tw.clast.y - r.top };
        s.tx += lc.x - pc.x; s.ty += lc.y - pc.y;
        s.zoomAt(z, lc.x, lc.y);
      } else if (tw.mode === 'scroll') {
        const dx = c.x - tw.clast.x, dy = c.y - tw.clast.y;
        if (dx || dy) s.send({ t: 'scroll', dx: -dx * 2, dy: -dy * 2 });
      }
      tw.clast = c;
    }
  }, { passive: false });

  const end = (e) => {
    e.preventDefault();
    if (!g) return;
    if (e.touches.length > 0) { g.n = e.touches.length; return; }
    const gg = g; g = null;
    clearTimeout(gg.longTimer);
    if (gg.ignore) return;
    const dur = Date.now() - gg.start;
    if (gg.dragging) { s.flushMove(); s.send({ t: 'up', b: 'left' }); return; }
    if (gg.consumed) return;
    if (gg.maxN === 1 && !gg.moved && dur < 350) {
      if (prefs.mode === 'direct') {
        const r = s.toRemote(gg.p0.x, gg.p0.y);
        s.remote = r;
        s.click('left', r);
      } else {
        s.click('left');
      }
      lastTapEnd = Date.now();
      lastTapPos = gg.p0;
    } else if (gg.maxN === 2 && gg.two && !gg.two.mode && dur < 400) {
      s.click('right');
    } else if (gg.maxN === 3 && dur < 450) {
      toggleKeyboard();
    }
  };
  pane.addEventListener('touchend', end, { passive: false });
  pane.addEventListener('touchcancel', end, { passive: false });

  // ---- Mouse (desktop browsers) ----
  const btn = (b) => ['left', 'middle', 'right'][b] || 'left';
  if (matchMedia('(hover: hover)').matches) {  // real mouse: the local pointer replaces the overlay
    pane.addEventListener('mouseenter', () => pane.classList.add('mouse-hover'));
    pane.addEventListener('mouseleave', () => pane.classList.remove('mouse-hover'));
  }
  pane.addEventListener('mousemove', (e) => {
    if (!isActive() || IS_TOUCH && e.sourceCapabilities && e.sourceCapabilities.firesTouchEvents) return;
    const r = s.toRemote(e.clientX, e.clientY);
    s.remote = r;
    s.queueMove(r.x, r.y);
  });
  pane.addEventListener('mousedown', (e) => {
    e.preventDefault();
    pane.focus();
    if (!isActive()) { App.setActive(s.id); return; }
    const r = s.toRemote(e.clientX, e.clientY);
    s.flushMove();
    s.send({ t: 'down', b: btn(e.button), ...r });
    s.held.add(btn(e.button));
  });
  window.addEventListener('mouseup', (e) => {
    const b = btn(e.button);
    if (s.held.has(b)) { s.held.delete(b); s.flushMove(); s.send({ t: 'up', b }); }
  });
  pane.addEventListener('wheel', (e) => {
    e.preventDefault();
    if (!isActive()) return;
    if (e.ctrlKey && !e.deltaMode && Math.abs(e.deltaY) < 50) {  // trackpad pinch on desktop → zoom view
      const r = pane.getBoundingClientRect();
      s.zoomAt(s.zoom * Math.exp(-e.deltaY / 100), e.clientX - r.left, e.clientY - r.top);
      return;
    }
    const k = e.deltaMode === 1 ? 40 : e.deltaMode === 2 ? 800 : 1;
    s.send({ t: 'scroll', dx: e.deltaX * k, dy: e.deltaY * k });
  }, { passive: false });
  pane.addEventListener('contextmenu', (e) => e.preventDefault());
}

// --------------------------------------------------------------------------- Keyboard
const MOD_KEYS = { Shift: 'shift', Control: 'ctrl', Alt: 'alt', Meta: 'cmd' };
function swapKey(k) {
  if (!prefs.swap) return k;
  return k === 'ctrl' ? 'cmd' : k === 'cmd' ? 'ctrl' : k;
}
function baseChar(e) {
  if (/^Key[A-Z]$/.test(e.code)) return e.code.slice(3).toLowerCase();
  if (/^Digit\d$/.test(e.code)) return e.code.slice(5);
  return e.key.length === 1 ? e.key.toLowerCase() : e.key;
}
function physicalKeyAllowed(e) {
  if ($('#session').hidden || openSheetId) return false;
  const t = e.target;
  if (t && t.id !== 'kbd' && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return false;
  return true;
}
document.addEventListener('keydown', (e) => {
  if (e.target && e.target.id === 'kbd') return; // handled by the soft-keyboard bridge
  if (!physicalKeyAllowed(e)) return;
  const s = App.activeSession();
  if (!s) return;
  e.preventDefault();
  if (MOD_KEYS[e.key]) {
    s.send({ t: 'key', k: swapKey(MOD_KEYS[e.key]), a: 'down' });
    return;
  }
  const ctrl = prefs.swap ? e.metaKey : e.ctrlKey, meta = prefs.swap ? e.ctrlKey : e.metaKey;
  if (e.key.length === 1 && !(ctrl || meta || e.altKey)) {
    s.typeText(e.key);
  } else if (e.key.length === 1) {
    s.send({ t: 'key', k: baseChar(e), a: 'press' });
  } else if (e.key !== 'Unidentified' && e.key !== 'Dead') {
    s.send({ t: 'key', k: e.key, a: 'down' });
  }
});
document.addEventListener('keyup', (e) => {
  if (e.target && e.target.id === 'kbd') return;
  if (!physicalKeyAllowed(e)) return;
  const s = App.activeSession();
  if (!s) return;
  e.preventDefault();
  if (MOD_KEYS[e.key]) s.send({ t: 'key', k: swapKey(MOD_KEYS[e.key]), a: 'up' });
  else if (e.key.length > 1 && e.key !== 'Unidentified' && e.key !== 'Dead') s.send({ t: 'key', k: e.key, a: 'up' });
});
window.addEventListener('blur', () => { for (const s of App.sessions.values()) s.send({ t: 'release' }); });

// Soft keyboard bridge (phones): an invisible textarea; we diff its contents so that
// autocorrect, predictive text and Android IME composition all come out right.
const kbd = $('#kbd');
const SENTINEL = ' '.repeat(8);
let kbdPrev = SENTINEL, composing = false;
function resetKbd() {
  kbd.value = SENTINEL;
  kbdPrev = SENTINEL;
  try { kbd.setSelectionRange(SENTINEL.length, SENTINEL.length); } catch (_) { /* ignore */ }
}
function toggleKeyboard() {
  if (document.activeElement === kbd) { kbd.blur(); return; }
  resetKbd();
  kbd.focus();
  $('#keybar').hidden = false;
  renderKeybar();
  updateToolbar();
}
kbd.addEventListener('compositionstart', () => { composing = true; });
kbd.addEventListener('compositionend', () => { composing = false; });
kbd.addEventListener('input', () => {
  const s = App.activeSession();
  const v = kbd.value, p = kbdPrev;
  let i = 0;
  while (i < v.length && i < p.length && v[i] === p[i]) i++;
  const del = p.length - i, ins = v.slice(i);
  kbdPrev = v;
  if (s) {
    for (let k = 0; k < del; k++) s.send({ t: 'key', k: 'Backspace', a: 'press' });
    if (ins) s.typeText(ins);
  }
  if (!composing && (v.length < 4 || v.length > 200 || v.endsWith('\n'))) resetKbd();
});
kbd.addEventListener('keydown', (e) => {
  const s = App.activeSession();
  if (!s || e.isComposing || e.keyCode === 229) return;
  const named = e.key.length > 1 && !['Unidentified', 'Process', 'Backspace', 'Enter', 'Shift', 'Dead'].includes(e.key);
  if (named || (e.key.length === 1 && (e.ctrlKey || e.metaKey || e.altKey))) {
    e.preventDefault();
    if (e.key.length === 1) {
      const mods = [];
      if (e.ctrlKey) mods.push(swapKey('ctrl'));
      if (e.metaKey) mods.push(swapKey('cmd'));
      if (e.altKey) mods.push('alt');
      if (e.shiftKey) mods.push('shift');
      s.send({ t: 'combo', keys: [...mods, baseChar(e)] });
    } else if (!MOD_KEYS[e.key]) {
      s.pressKey(e.key);
    }
  }
});
kbd.addEventListener('blur', () => { setTimeout(updateToolbar, 50); });

// --------------------------------------------------------------------------- Special-keys bar
function keybarSpec(platform) {
  const mac = platform === 'mac';
  const k = (label, key) => ({ label, key });
  const m = (label, mod) => ({ label, mod });
  const c = (label, keys) => ({ label, keys });
  return [
    k('Esc', 'Escape'), k('Tab', 'Tab'),
    m('Ctrl', 'ctrl'), m(mac ? '⌥' : 'Alt', 'alt'), m('⇧', 'shift'), m(mac ? '⌘' : '⊞', 'cmd'),
    { sep: true },
    k('←', 'ArrowLeft'), k('↑', 'ArrowUp'), k('↓', 'ArrowDown'), k('→', 'ArrowRight'),
    k('⌫', 'Backspace'), k('Del', 'Delete'), k('↵', 'Enter'),
    k('Home', 'Home'), k('End', 'End'), k('PgUp', 'PageUp'), k('PgDn', 'PageDown'),
    { sep: true },
    c('Copy', [mac ? 'cmd' : 'ctrl', 'c']), c('Paste', [mac ? 'cmd' : 'ctrl', 'v']),
    c('Undo', [mac ? 'cmd' : 'ctrl', 'z']), c('Select all', [mac ? 'cmd' : 'ctrl', 'a']),
    c(mac ? '⌘Tab' : 'Alt+Tab', [mac ? 'cmd' : 'alt', 'Tab']),
    ...(mac ? [c('Spotlight', ['cmd', 'space']), c('Mission Ctrl', ['ctrl', 'ArrowUp']),
      c('Lock', ['ctrl', 'cmd', 'q'])]
      : [c('Start', ['cmd']), c('Desktop', ['cmd', 'd']), c('Task Mgr', ['ctrl', 'shift', 'Escape']),
        c('Lock', ['cmd', 'l'])]),
    { sep: true },
    ...Array.from({ length: 12 }, (_, i) => k('F' + (i + 1), 'F' + (i + 1))),
  ];
}
function renderKeybar() {
  const bar = $('#keybar');
  const s = App.activeSession();
  bar.innerHTML = '';
  for (const item of keybarSpec(s ? s.platform : 'win')) {
    const b = document.createElement('button');
    b.className = 'key';
    if (item.sep) { b.className = 'key sep'; b.disabled = true; bar.appendChild(b); continue; }
    b.textContent = item.label;
    if (item.mod) {
      const st = Mods.state[item.mod];
      if (st) b.classList.add('on');
      if (st === 2) b.classList.add('locked');
    }
    // Keep the soft keyboard open: don't let the button steal focus.
    b.addEventListener('pointerdown', (e) => e.preventDefault());
    b.addEventListener('click', () => {
      const cur = App.activeSession();
      if (!cur) return;
      if (item.mod) Mods.tap(item.mod);
      else if (item.keys) {
        if (item.keys.length === 1) cur.send({ t: 'key', k: item.keys[0], a: 'press' });
        else cur.send({ t: 'combo', keys: item.keys });
      } else cur.pressKey(item.key);
    });
    bar.appendChild(b);
  }
}

// --------------------------------------------------------------------------- Toolbar & sheets
function updateToolbar() {
  const tb = $('#toolbar');
  tb.querySelector('[data-act=mode]').innerHTML = ICONS[prefs.mode === 'direct' ? 'direct' : 'trackpad'];
  tb.querySelector('[data-act=keyboard]').classList.toggle('on', document.activeElement === kbd);
  const mb = tb.querySelector('[data-act=mic]');
  mb.innerHTML = ICONS[MicIn.on ? 'micOn' : 'micOff'];
  mb.classList.toggle('live', MicIn.on);
  const ab = tb.querySelector('[data-act=audio]');
  ab.innerHTML = ICONS[AudioOut.on ? 'audioOn' : 'audioOff'];
  ab.classList.toggle('on', AudioOut.on);
  tb.querySelector('[data-act=keys]').classList.toggle('on', !$('#keybar').hidden);
  $('#topbar [data-act=layout]').classList.toggle('on', App.layout === 'grid');
}
function renderSettings() {
  const s = App.activeSession();
  const segSel = (id, v) => $('#' + id).querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.v === v));
  segSel('seg-quality', prefs.quality);
  segSel('seg-mode', prefs.mode);
  const mon = $('#seg-monitor');
  mon.innerHTML = '';
  for (const m of (s && s.monitors) || []) {
    const b = document.createElement('button');
    b.dataset.v = String(m.i);
    b.textContent = `${m.primary ? '★ ' : ''}${m.i}: ${m.width}×${m.height}`;
    b.classList.toggle('on', s.mon === m.i);
    mon.appendChild(b);
  }
  if (!mon.children.length) mon.innerHTML = '<button disabled>—</button>';
  const mt = $('#seg-mictarget');
  mt.innerHTML = '';
  const chosen = s ? ((prefs.micTarget || {})[s.id] || '') : '';
  const opts = [{ name: '', label: 'Automatic' }].concat(((s && s.micTargets) || []).map(t => ({
    name: t.name, label: `${t.virtual ? '🎙 ' : '🔊 '}${t.name}${t.virtual ? ' (as microphone)' : ''}` })));
  for (const o of opts) {
    const b = document.createElement('button');
    b.dataset.v = o.name;
    b.textContent = o.label;
    b.classList.toggle('on', o.name === chosen);
    mt.appendChild(b);
  }
  $('#speed').value = prefs.speed;
  $('#speed-val').textContent = `(${prefs.speed.toFixed(1)}×)`;
  $('#swap-cmd').checked = prefs.swap;
  $('#smooth-video').checked = prefs.video && videoSupported;
  $('#smooth-video').disabled = !videoSupported;
  $('#video-hint').hidden = videoSupported;
}
function setupChrome() {
  document.querySelectorAll('[data-act]').forEach(b => {
    const ic = { devices: 'devices', layout: 'layout', close: 'close', keyboard: 'keyboard', keys: 'keys',
      mode: 'trackpad', fit: 'fit', clipboard: 'clipboard', file: 'file', settings: 'settings' }[b.dataset.act];
    if (ic) b.innerHTML = ICONS[ic];
    b.addEventListener('pointerdown', e => e.preventDefault()); // keep the soft keyboard open
    b.addEventListener('click', () => onAction(b.dataset.act));
  });
  $('#sheet-backdrop').addEventListener('click', closeSheet);
  document.querySelectorAll('[data-close]').forEach(b => b.addEventListener('click', closeSheet));

  $('#seg-quality').addEventListener('click', (e) => {
    const v = e.target.dataset.v; if (!v) return;
    prefs.quality = v; savePrefs();
    for (const s of App.sessions.values()) {
      s.send(viewConfig());
      if (s.audioWanted) s.send(AudioOut.request(true));
    }
    renderSettings();
  });
  $('#seg-mode').addEventListener('click', (e) => {
    const v = e.target.dataset.v; if (!v) return;
    prefs.mode = v; savePrefs(); renderSettings(); updateToolbar();
    App.sessions.forEach(s => s.drawCursor());
  });
  $('#seg-monitor').addEventListener('click', (e) => {
    const v = +e.target.dataset.v; const s = App.activeSession();
    if (!v || !s) return;
    s.mon = v; s.send({ t: 'mon', i: v }); s.resetZoom(); renderSettings();
  });
  $('#seg-mictarget').addEventListener('click', (e) => {
    const b = e.target.closest('button'); const s = App.activeSession();
    if (!b || !s) return;
    prefs.micTarget = Object.assign({}, prefs.micTarget, { [s.id]: b.dataset.v });
    savePrefs(); renderSettings();
    if (s.micWanted) s.send(MicIn.request(s, true));
  });
  $('#speed').addEventListener('input', (e) => { prefs.speed = +e.target.value; savePrefs(); renderSettings(); });
  $('#smooth-video').addEventListener('change', (e) => {
    prefs.video = e.target.checked; savePrefs();
    App.sessions.forEach(s => s.send(viewConfig()));
  });
  $('#swap-cmd').addEventListener('change', (e) => { prefs.swap = e.target.checked; savePrefs(); });

  const clipSend = (fn) => () => { const s = App.activeSession(); if (s) fn(s, $('#clip-text').value); };
  $('#clip-paste').addEventListener('click', clipSend((s, t) => s.send({ t: 'clip_set', text: t, paste: true })));
  $('#clip-set').addEventListener('click', clipSend((s, t) => s.send({ t: 'clip_set', text: t })));
  $('#clip-type').addEventListener('click', clipSend((s, t) => { s.send({ t: 'type', text: t }); toast('Typing…'); }));
  $('#clip-get').addEventListener('click', clipSend((s) => s.send({ t: 'clip_get' })));
  $('#clip-copy').addEventListener('click', async () => {
    const text = $('#clip-text').value;
    try { await navigator.clipboard.writeText(text); toast('Copied'); }
    catch (_) { $('#clip-text').select(); document.execCommand('copy'); toast('Copied'); }
  });

  $('#file-input').addEventListener('change', async (e) => {
    const s = App.activeSession();
    const files = [...e.target.files];
    e.target.value = '';
    if (!s || !files.length) return;
    for (const f of files) {
      try {
        const res = await uploadFile(s, f);
        $('#file-status').textContent = res.ok ? `Saved: ${res.path}` : `Failed: ${res.error}`;
      } catch (err) {
        $('#file-status').textContent = `Failed: ${err.message || err}`;
      }
    }
  });
}
function uploadFile(s, file) {
  return new Promise((resolve, reject) => {
    const bar = $('#file-progress');
    bar.hidden = false;
    $('#file-status').textContent = `Sending ${file.name}…`;
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `/api/devices/${encodeURIComponent(s.id)}/upload?name=${encodeURIComponent(file.name)}`);
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) bar.firstElementChild.style.width = `${100 * e.loaded / e.total}%`; };
    xhr.onload = () => {
      bar.hidden = true; bar.firstElementChild.style.width = '0';
      try { resolve(JSON.parse(xhr.responseText)); } catch (_) { reject(new Error(`HTTP ${xhr.status}`)); }
    };
    xhr.onerror = () => { bar.hidden = true; reject(new Error('network error')); };
    xhr.send(file);
  });
}
function onAction(act) {
  const s = App.activeSession();
  switch (act) {
    case 'devices': showDash(); break;
    case 'layout': App.setLayout(App.layout === 'grid' ? 'single' : 'grid'); break;
    case 'close': if (s) App.closeSession(s.id); break;
    case 'keyboard': toggleKeyboard(); break;
    case 'keys': $('#keybar').hidden = !$('#keybar').hidden; renderKeybar(); updateToolbar(); break;
    case 'mode':
      prefs.mode = prefs.mode === 'trackpad' ? 'direct' : 'trackpad'; savePrefs(); updateToolbar();
      App.sessions.forEach(x => x.drawCursor());
      toast(prefs.mode === 'trackpad' ? 'Trackpad mode: drag to move the pointer, tap to click' : 'Direct touch: tap where you want to click');
      break;
    case 'fit': if (s) s.resetZoom(); break;
    case 'audio': AudioOut.toggle(); break;
    case 'mic': MicIn.toggle(); break;
    case 'clipboard':
      openSheet('sheet-clipboard');
      api('/api/devices').then(r => r.json()).then(j => {
        sharedClip = j.clipboard || null;
        const on = !!(sharedClip && sharedClip.sync);
        $('#clip-all').disabled = !on;
        $('#clip-shared').disabled = !on || (!sharedClip.length && !['image', 'files'].includes(sharedClip.kind));
        $('#clip-sync-help').textContent = on
          ? 'Clipboard sync is on: anything you copy on one computer is ready to paste on the others.'
          : 'Tip: turn on clipboard sync on the device list to share copies between computers automatically.';
      }).catch(() => {});
      break;
    case 'file':
      if (s) Files.open(s);
      break;
    case 'settings':
      if (s) s.send({ t: 'mic_targets' });
      renderSettings(); openSheet('sheet-settings'); break;
  }
}

// --------------------------------------------------------------------------- Audio (computer -> phone)
const AUDIO_KBPS = { low: 32, balanced: 64, high: 128 };
const AudioOut = {
  on: false,
  ctx: null,
  node: null,
  ready: null,
  decoder: null,
  codec: 'opus',
  session: null,
  ts: 0,
  request(on) { return { t: 'audio', on, codec: this.codec, kbps: AUDIO_KBPS[prefs.quality] || 64 }; },

  // Must run inside a tap/click: browsers only allow sound to start from a user gesture.
  async toggle() {
    if (this.on) { this.on = false; updateToolbar(); App.syncAudio(); toast('Sound off'); return; }
    const s = App.activeSession();
    if (s && s.audioInfo && !s.audioInfo.ok) { toast(`${s.dev.name}: ${s.audioInfo.why}`, 5000); return; }
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC || !window.AudioWorkletNode) { toast('This browser cannot play streamed audio'); return; }
    if (!this.ctx) {
      try { if (navigator.audioSession) navigator.audioSession.type = 'playback'; } catch (_) { /* iOS: ignore mute switch */ }
      this.ctx = new AC({ latencyHint: 'interactive' });
      this.ready = this.ctx.audioWorklet.addModule('audio-worklet.js').then(() => {
        this.node = new AudioWorkletNode(this.ctx, 'hd-player', { numberOfInputs: 0, outputChannelCount: [2] });
        this.node.connect(this.ctx.destination);
      });
    }
    this.ctx.resume();
    try {
      await this.ready;
      this.codec = await this.pickCodec();
    } catch (err) {
      toast(`Audio unavailable: ${err.message || err}`);
      return;
    }
    this.on = true;
    updateToolbar();
    App.syncAudio();
  },
  async pickCodec() {
    if (!window.AudioDecoder) return 'pcm';
    try {
      const r = await AudioDecoder.isConfigSupported({ codec: 'opus', sampleRate: 48000, numberOfChannels: 2 });
      return r.supported ? 'opus' : 'pcm';
    } catch (_) { return 'pcm'; }
  },
  // Called when the session whose sound we play changes (or sound is switched off).
  switchTo(s) {
    this.session = s;
    if (this.node) this.node.port.postMessage({ flush: true });
    if (this.decoder && this.decoder.state !== 'closed') { try { this.decoder.close(); } catch (_) { /* ignore */ } }
    this.decoder = null;
    this.ts = 0;
  },
  makeDecoder() {
    this.decoder = new AudioDecoder({
      output: (ad) => this.playAudioData(ad),
      error: (e) => { console.warn('audio decoder', e); this.decoder = null; },
    });
    this.decoder.configure({ codec: 'opus', sampleRate: 48000, numberOfChannels: 2 });
  },
  playAudioData(ad) {
    const n = ad.numberOfFrames, ch = ad.numberOfChannels;
    const l = new Float32Array(n), r = new Float32Array(n);
    try {
      ad.copyTo(l, { planeIndex: 0, format: 'f32-planar' });
      ad.copyTo(r, { planeIndex: ch > 1 ? 1 : 0, format: 'f32-planar' });
    } catch (_) {
      // Browser can't convert: read its native interleaved float layout instead.
      const all = new Float32Array(n * ch);
      ad.copyTo(all, { planeIndex: 0 });
      for (let i = 0; i < n; i++) { l[i] = all[i * ch]; r[i] = all[i * ch + (ch > 1 ? 1 : 0)]; }
    }
    const rate = ad.sampleRate;
    ad.close();
    this.post(l, r, rate);
  },
  post(l, r, rate) {
    if (this.node) this.node.port.postMessage({ l, r, rate }, [l.buffer, r.buffer]);
  },
  feed(s, buf) {
    if (!this.on || s !== this.session || !this.node) return;
    const payload = buf.slice(1);
    if (this.codec === 'opus') {
      if (!this.decoder || this.decoder.state === 'closed') this.makeDecoder();
      if (this.decoder.decodeQueueSize > 25) return;  // decoder is behind: skip rather than lag
      this.decoder.decode(new EncodedAudioChunk({ type: 'key', timestamp: this.ts, data: payload }));
      this.ts += 20000;
    } else {
      const pcm = new Int16Array(payload), n = pcm.length >> 1;
      const l = new Float32Array(n), r = new Float32Array(n);
      for (let i = 0; i < n; i++) { l[i] = pcm[2 * i] / 32768; r[i] = pcm[2 * i + 1] / 32768; }
      this.post(l, r, 24000);
    }
  },
};
// iOS may suspend audio when the app goes to the background; resume on the next touch.
document.addEventListener('pointerdown', () => {
  if (AudioOut.on && AudioOut.ctx && AudioOut.ctx.state !== 'running') AudioOut.ctx.resume();
}, true);

// --------------------------------------------------------------------------- Microphone (phone -> computer)
const MicIn = {
  on: false,
  ctx: null,
  stream: null,
  node: null,
  encoder: null,
  codec: 'opus',
  session: null,
  ts: 0,
  request(s, on) {
    const target = (prefs.micTarget || {})[s.id] || null;
    return { t: 'mic', on, codec: this.codec, rate: this.codec === 'opus' ? 48000 : 16000, target };
  },
  setAudioSession(type) {
    try { if (navigator.audioSession) navigator.audioSession.type = type; } catch (_) { /* unsupported */ }
  },
  // Must start from a tap: the permission prompt and audio both need a user gesture.
  async toggle() {
    if (this.on) { this.stop(); toast('Microphone off'); return; }
    if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      toast('The microphone needs the hub opened over HTTPS (for example via Tailscale serve)', 5000);
      return;
    }
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC || !window.AudioWorkletNode) { toast('This browser cannot capture audio'); return; }
    this.setAudioSession('play-and-record');
    this.ctx = new AC({ latencyHint: 'interactive' });
    this.ctx.resume();
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
      await this.ctx.audioWorklet.addModule('audio-worklet.js');
      this.codec = await this.pickCodec();
      const src = this.ctx.createMediaStreamSource(this.stream);
      this.node = new AudioWorkletNode(this.ctx, 'hd-mic', {
        numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1],
        processorOptions: { rate: this.codec === 'opus' ? 48000 : 16000 },
      });
      this.node.port.onmessage = (e) => this.onChunk(e.data);
      src.connect(this.node);
      this.node.connect(this.ctx.destination);   // outputs silence; keeps the graph running
      const track = this.stream.getAudioTracks()[0];
      track.addEventListener('ended', () => { if (this.on) { this.stop(); toast('Microphone stopped'); } });
    } catch (err) {
      this.cleanup();
      toast(err && err.name === 'NotAllowedError' ? 'Microphone permission was denied'
        : `Microphone unavailable: ${(err && err.message) || err}`, 4000);
      return;
    }
    this.on = true;
    updateToolbar();
    App.syncMic();
  },
  async pickCodec() {
    if (!window.AudioEncoder) return 'pcm';
    try {
      const r = await AudioEncoder.isConfigSupported({ codec: 'opus', sampleRate: 48000, numberOfChannels: 1, bitrate: 32000 });
      return r.supported ? 'opus' : 'pcm';
    } catch (_) { return 'pcm'; }
  },
  makeEncoder() {
    this.encoder = new AudioEncoder({
      output: (chunk) => {
        const b = new Uint8Array(chunk.byteLength + 1);
        b[0] = 6;
        chunk.copyTo(b.subarray(1));
        this.sendBin(b.buffer);
      },
      error: (e) => { console.warn('mic encoder', e); this.encoder = null; },
    });
    this.encoder.configure({ codec: 'opus', sampleRate: 48000, numberOfChannels: 1, bitrate: 32000 });
  },
  onChunk(f32) {
    if (!this.on || !this.session) return;
    if (this.codec === 'opus') {
      if (!this.encoder || this.encoder.state === 'closed') this.makeEncoder();
      if (this.encoder.encodeQueueSize > 10) return;
      const ad = new AudioData({ format: 'f32', sampleRate: 48000, numberOfFrames: f32.length,
        numberOfChannels: 1, timestamp: this.ts, data: f32 });
      this.encoder.encode(ad);
      ad.close();
      this.ts += 20000;
    } else {
      const b = new Int16Array(f32.length + 1);   // first 2 bytes: header byte + padding byte
      const bytes = new Uint8Array(b.buffer);
      for (let i = 0; i < f32.length; i++) b[i + 1] = Math.max(-32768, Math.min(32767, f32[i] * 32768));
      bytes[1] = 6;
      this.sendBin(b.buffer.slice(1));
    }
  },
  sendBin(buf) {
    const ws = this.session && this.session.ws;
    if (ws && ws.readyState === 1 && ws.bufferedAmount < 65536) ws.send(buf);
  },
  cleanup() {
    if (this.stream) this.stream.getTracks().forEach(t => t.stop());
    if (this.encoder && this.encoder.state !== 'closed') { try { this.encoder.close(); } catch (_) { /* ignore */ } }
    if (this.ctx) this.ctx.close().catch(() => {});
    this.stream = this.node = this.encoder = this.ctx = null;
    this.setAudioSession('playback');
  },
  stop() {
    this.on = false;
    this.cleanup();
    updateToolbar();
    App.syncMic();
  },
};

// --------------------------------------------------------------------------- Files (browse + download)
const CAN_SHARE_FILES = (() => {
  try { return !!(navigator.canShare && navigator.canShare({ files: [new File(['x'], 'x.txt', { type: 'text/plain' })] })); }
  catch (_) { return false; }
})();
const SHARE_LIMIT = 200 * 1024 * 1024; // files are held in memory before sharing
function fmtSize(n) {
  if (n == null) return '';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n < 10 && i ? n.toFixed(1) : Math.round(n)} ${u[i]}`;
}
const Files = {
  req: 0,
  tab: 'get',
  listing: null,
  pending: null,
  session: null,
  open(s) {
    this.session = s;
    $('#file-target').textContent = s.dev.name;
    $('#file-status').textContent = '';
    this.setTab(this.tab);
    openSheet('sheet-file');
    if (this.tab === 'get') this.load(s.fbPath || '');
  },
  setTab(t) {
    this.tab = t;
    $('#seg-files').querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.v === t));
    $('#files-get').hidden = t !== 'get';
    $('#files-send').hidden = t !== 'send';
  },
  load(path) {
    const s = this.session;
    if (!s) return;
    this.req++;
    $('#fb-list').innerHTML = '<div class="fb-empty">Loading…</div>';
    s.send({ t: 'ls', path, hidden: $('#fb-hidden').checked, req: this.req });
    clearTimeout(this.timer);
    const req = this.req;
    this.timer = setTimeout(() => {
      if (req === this.req && $('#fb-list').textContent === 'Loading…') {
        $('#fb-list').innerHTML = '<div class="fb-empty">No answer from the computer. Is it online?</div>';
      }
    }, 8000);
  },
  url(path, zip) {
    return `/api/devices/${encodeURIComponent(this.session.id)}/download?path=${encodeURIComponent(path)}${zip ? '&zip=1' : ''}`;
  },
  join(dir, name, sep) { return dir.endsWith(sep) ? dir + name : dir + sep + name; },
  render(s, m) {
    if (s !== this.session) return;
    this.listing = m;
    const places = $('#fb-places');
    places.innerHTML = '';
    for (const p of m.places || []) {
      const b = document.createElement('button');
      b.textContent = p.name;
      b.addEventListener('click', () => this.load(p.path));
      places.appendChild(b);
    }
    $('#fb-path').innerHTML = '<bdi></bdi>';  // isolate so right-aligned truncation keeps "/" in place
    $('#fb-path bdi').textContent = m.path || '';
    $('#fb-path').title = m.path || '';
    $('#fb-up').disabled = !m.parent;
    $('#fb-zip').disabled = !!m.error;
    const list = $('#fb-list');
    list.innerHTML = '';
    list.scrollTop = 0;
    if (m.error) { list.innerHTML = `<div class="fb-empty"></div>`; list.firstChild.textContent = `Can't open this folder: ${m.error}`; return; }
    s.fbPath = m.path;
    if (!m.entries.length) { list.innerHTML = '<div class="fb-empty">Empty folder</div>'; return; }
    for (const e of m.entries) {
      const row = document.createElement('div');
      row.className = 'fb-row';
      const full = this.join(m.path, e.name, m.sep || '/');
      const date = new Date(e.mtime * 1000).toLocaleDateString();
      row.innerHTML = `<span class="fb-ico">${e.dir ? '📁' : '📄'}</span><span class="fb-name"></span>
        <span class="fb-meta">${e.dir ? date : `${fmtSize(e.size)} · ${date}`}</span>`;
      $('.fb-name', row).textContent = e.name;
      if (!e.dir && CAN_SHARE_FILES && e.size <= SHARE_LIMIT) {
        const sh = document.createElement('button');
        sh.className = 'fb-share';
        sh.textContent = '⇪';
        sh.title = 'Share / Save to Files';
        sh.addEventListener('click', (ev) => { ev.stopPropagation(); this.prepareShare(full, e); });
        row.appendChild(sh);
      }
      row.addEventListener('click', () => {
        if (e.dir) this.load(full);
        else this.download(this.url(full), e.name);
      });
      list.appendChild(row);
    }
    if (m.truncated) {
      const more = document.createElement('div');
      more.className = 'fb-empty';
      more.textContent = 'Showing the first 3000 items.';
      list.appendChild(more);
    }
  },
  download(url, name) {
    const a = document.createElement('a');
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    toast(`Downloading ${name}…`);
  },
  async prepareShare(path, entry) {
    const bar = $('#fb-progress');
    $('#fb-share').hidden = true;
    bar.hidden = false;
    bar.firstElementChild.style.width = '0';
    try {
      const r = await fetch(this.url(path), { credentials: 'same-origin' });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`);
      const total = +r.headers.get('Content-Length') || entry.size || 0;
      const reader = r.body.getReader();
      const chunks = [];
      let got = 0;
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        chunks.push(value);
        got += value.length;
        if (total) bar.firstElementChild.style.width = `${100 * got / total}%`;
      }
      this.pending = new File(chunks, entry.name, { type: r.headers.get('Content-Type') || 'application/octet-stream' });
      $('#fb-share-name').textContent = `${entry.name} (${fmtSize(got)})`;
      $('#fb-share').hidden = false;
    } catch (err) {
      toast(`Couldn't get ${entry.name}: ${err.message || err}`);
    } finally {
      bar.hidden = true;
    }
  },
  async share() {
    if (!this.pending) return;
    try {
      await navigator.share({ files: [this.pending] });
      $('#fb-share').hidden = true;
      this.pending = null;
    } catch (err) {
      if (err.name !== 'AbortError') toast(`Sharing failed: ${err.message || err}`);
    }
  },
  setup() {
    if (!CAN_SHARE_FILES) document.querySelectorAll('.share-hint').forEach(e => { e.hidden = true; });
    $('#seg-files').addEventListener('click', (e) => {
      const v = e.target.dataset.v;
      if (!v) return;
      this.setTab(v);
      if (v === 'get' && this.session) this.load(this.session.fbPath || '');
    });
    $('#fb-up').addEventListener('click', () => { if (this.listing && this.listing.parent) this.load(this.listing.parent); });
    $('#fb-zip').addEventListener('click', () => {
      const m = this.listing;
      if (!m || m.error) return;
      const base = m.path.split(/[\\/]/).filter(Boolean).pop() || 'drive';
      this.download(this.url(m.path, true), `${base.replace(':', '')}.zip`);
    });
    $('#fb-hidden').addEventListener('change', () => this.load(this.listing ? this.listing.path : ''));
    $('#fb-share-btn').addEventListener('click', () => this.share());
  },
};

// --------------------------------------------------------------------------- App / layout
const App = {
  sessions: new Map(),
  order: [],
  activeId: null,
  layout: 'single',
  activeSession() { return this.sessions.get(this.activeId) || null; },

  open(dev, { activate = true } = {}) {
    if (!this.sessions.has(dev.id)) {
      this.sessions.set(dev.id, new Session(dev));
      this.order.push(dev.id);
    }
    if (activate || !this.activeId) this.activeId = dev.id;
  },
  closeSession(id) {
    const s = this.sessions.get(id);
    if (!s) return;
    if (AudioOut.session === s) AudioOut.switchTo(null);
    if (MicIn.session === s) MicIn.session = null;
    s.close();
    this.sessions.delete(id);
    this.order = this.order.filter(x => x !== id);
    if (this.activeId === id) this.activeId = this.order[this.order.length - 1] || null;
    if (!this.sessions.size) { this.layout = 'single'; showDash(); } else this.render();
  },
  setActive(id) {
    this.activeId = id;
    if (this.layout === 'single') this.render();
    else { this.renderPanesState(); this.renderTabs(); renderKeybar(); this.syncAudio(); this.syncMic(); }
  },
  setLayout(l) {
    this.layout = this.sessions.size > 1 ? l : 'single';
    if (l === 'grid' && this.sessions.size < 2) toast('Open another device to use split view');
    this.render();
  },
  visibleIds() {
    if (this.layout === 'single') return this.activeId ? [this.activeId] : [];
    let ids = this.order.slice(0, 4);
    if (this.activeId && !ids.includes(this.activeId)) ids = [...ids.slice(0, 3), this.activeId];
    return ids;
  },
  render() {
    const panes = $('#panes');
    const vis = this.visibleIds();
    panes.className = `panes n${vis.length}${vis.length > 1 ? ' multi' : ''}`;
    [...panes.children].forEach(c => { if (!vis.some(id => this.sessions.get(id).pane === c)) c.remove(); });
    vis.forEach(id => panes.appendChild(this.sessions.get(id).pane));
    const onSessionScreen = !$('#session').hidden && document.visibilityState === 'visible';
    for (const [id, s] of this.sessions) {
      if (vis.includes(id) && onSessionScreen) s.resume(); else s.pause();
    }
    this.renderPanesState();
    this.renderTabs();
    renderKeybar();
    updateToolbar();
    this.syncAudio();
    this.syncMic();
    requestAnimationFrame(() => vis.forEach(id => this.sessions.get(id).layout()));
  },
  // Only the active computer's sound plays; the others are asked to stop sending it.
  syncAudio() {
    const want = AudioOut.on && !$('#session').hidden && document.visibilityState === 'visible'
      ? this.activeSession() : null;
    for (const s of this.sessions.values()) {
      const w = s === want;
      if (w !== !!s.audioWanted) { s.audioWanted = w; s.send(AudioOut.request(w)); }
    }
    if (AudioOut.session !== want) AudioOut.switchTo(want);
  },
  // The microphone goes to the active computer only (like sound).
  syncMic() {
    const want = MicIn.on && !$('#session').hidden && document.visibilityState === 'visible'
      ? this.activeSession() : null;
    for (const s of this.sessions.values()) {
      const w = s === want;
      if (w !== !!s.micWanted) { s.micWanted = w; s.send(MicIn.request(s, w)); }
    }
    MicIn.session = want;
  },
  renderPanesState() {
    for (const [id, s] of this.sessions) s.pane.classList.toggle('active', id === this.activeId);
  },
  renderTabs() {
    const tabs = $('#tabs');
    tabs.innerHTML = '';
    for (const id of this.order) {
      const s = this.sessions.get(id);
      const b = document.createElement('button');
      b.className = 'tab' + (id === this.activeId ? ' active' : '');
      b.innerHTML = `<span class="dot ${s.status === 'online' ? 'on' : ''}"></span>`;
      b.appendChild(document.createTextNode(s.dev.name));
      b.addEventListener('click', () => this.setActive(id));
      tabs.appendChild(b);
    }
  },
};

// --------------------------------------------------------------------------- Screens
let dashTimer = null, thumbTimer = null, devices = [];
function showLogin() {
  stopDash();
  showScreen('login');
  $('#password').focus();
}
function showSession() {
  stopDash();
  showScreen('session');
  App.render();
}
async function showDash() {
  showScreen('dash');
  for (const s of App.sessions.values()) s.pause();
  $('#btn-back-session').hidden = !App.sessions.size;
  await refreshDevices();
  stopDash();
  dashTimer = setInterval(refreshDevices, 4000);
  refreshThumbs();
  thumbTimer = setInterval(refreshThumbs, 8000);
}
function stopDash() { clearInterval(dashTimer); clearInterval(thumbTimer); dashTimer = thumbTimer = null; }

let sharedClip = null, fileSync = null;
async function refreshDevices() {
  try {
    const r = await api('/api/devices');
    const j = await r.json();
    devices = j.devices;
    sharedClip = j.clipboard || null;
    fileSync = j.filesync || null;
  } catch (_) { return; }
  renderClipCard();
  renderSyncCard();
  const list = $('#device-list');
  const onHub = ['localhost', '127.0.0.1'].includes(location.hostname);
  $('#phone-hint').hidden = !onHub;
  $('#serve-cmd').textContent = `tailscale serve --bg ${location.port || 80}`;
  if (openSheetId === 'sheet-add') renderAddList();
  const online = devices.filter(d => d.online);
  $('#btn-control-all').hidden = online.length < 2;
  const seen = new Set();
  for (const d of devices) {
    seen.add(d.id);
    let card = list.querySelector(`[data-id="${CSS.escape(d.id)}"]`);
    if (!card) {
      card = document.createElement('div');
      card.className = 'card device';
      card.dataset.id = d.id;
      card.innerHTML = `<div class="thumb"></div><div class="meta"><span class="dot"></span>
        <div><div class="name"></div><div class="sub"></div></div><span class="open-badge"></span></div>`;
      card.addEventListener('click', () => {
        const dev = devices.find(x => x.id === d.id);
        if (!dev) return;
        if (!dev.online && !App.sessions.has(dev.id)) { toast(`${dev.name} is offline`); return; }
        App.open(dev);
        showSession();
      });
      list.insertBefore(card, $('#phone-hint'));
    }
    card.classList.toggle('offline', !d.online);
    $('.dot', card).classList.toggle('on', d.online);
    $('.name', card).textContent = d.name;
    $('.sub', card).textContent = d.online
      ? [d.os, d.monitors.length > 1 ? `${d.monitors.length} displays` : ''].filter(Boolean).join(' · ')
      : `Offline${d.last_seen ? ' · last seen ' + ago(d.last_seen) : ''}`;
    $('.open-badge', card).textContent = App.sessions.has(d.id) ? 'Open' : '';
    const th = $('.thumb', card);
    if (!d.online && !th.style.backgroundImage) th.textContent = 'Offline';
  }
  list.querySelectorAll('.device').forEach(c => { if (!seen.has(c.dataset.id)) c.remove(); });
}
// --------------------------------------------------------------------------- Shared clipboard
function renderClipCard() {
  const card = $('#clip-card');
  const c = sharedClip;
  card.hidden = !c || devices.length === 0;
  if (!c) return;
  const sw = $('#clip-sync');
  if (document.activeElement !== sw) sw.checked = c.sync;
  $('#clip-actions').hidden = !c.sync;
  const isImg = c.sync && c.kind === 'image';
  $('#clip-preview').textContent = c.sync && !isImg && c.length ? c.preview + (c.length > c.preview.length ? '…' : '') : '';
  const img = $('#clip-img');
  img.hidden = !isImg;
  if (isImg && img.dataset.hash !== c.hash) {       // only reload when the image changed
    img.dataset.hash = c.hash;
    img.src = `/api/clipboard/image?h=${encodeURIComponent(c.hash)}`;
  }
  const where = c.from === 'phone' ? 'this phone' : c.from;
  const isFiles = c.sync && c.kind === 'files';
  $('#clip-dash-copy').hidden = isFiles;
  renderCopiedFiles(isFiles ? c : null);
  $('#clip-info').textContent = !c.sync ? 'Off. Turn on to copy on one computer and paste on the others.'
    : isFiles ? `${c.count} item${c.count === 1 ? '' : 's'} copied on ${where} · ${ago(c.at)}${c.error ? '' : ` · ${fmtSize(c.size)}`}`
    : isImg ? `Image ${c.w ? `${c.w}×${c.h} ` : ''}copied on ${where} · ${ago(c.at)} · ${fmtSize(c.size)}`
      : c.length ? `Last copied on ${where} · ${ago(c.at)} · ${c.length} characters`
        : 'On. Copy text, images or files on any computer and it is ready to paste on the others.';
}
// Files copied in Finder/Explorer: tap one to save it on the phone; below, which computers can paste them.
function renderCopiedFiles(c) {
  const list = $('#clip-files'), state = $('#clip-files-state');
  list.hidden = state.hidden = !c;
  $('#clip-files-send').hidden = !c || !c.held;
  if (!c) return;
  const key = JSON.stringify([c.id, c.source_online, c.error]);
  if (list.dataset.key !== key) {                    // keep the scroll position between refreshes
    list.dataset.key = key;
    list.textContent = '';
    for (const t of c.top) {
      const b = document.createElement('button');
      b.textContent = `${t.dir ? '📁' : '📄'} ${t.name}`;
      b.disabled = !c.source_online || !t.path;
      b.title = 'Save on this phone';
      b.addEventListener('click', () => Files.download(
        `/api/devices/${encodeURIComponent(c.source)}/download?path=${encodeURIComponent(t.path)}${t.dir ? '&zip=1' : ''}`,
        t.name + (t.dir ? '.zip' : '')));
      list.appendChild(b);
    }
    if (c.count > c.top.length) list.append(`…and ${c.count - c.top.length} more`);
  }
  const say = (s) => (!s.online && s.state !== 'ready' ? 'offline'
    : { offered: 'waiting', loading: `receiving ${Math.floor(100 * (s.done || 0) / Math.max(1, c.size))}%`,
      ready: 'ready to paste', skipped: 'not replaced, something else was copied there', failed: `failed: ${s.msg}` }[s.state]);
  state.textContent = c.error ? `Not shared: ${c.error}`
    : c.held ? 'Not sent automatically because it is large. If you want to paste it on another computer:'
      : c.states.length ? c.states.map(s => `${s.name}: ${say(s)}`).join(' · ') : 'No other computer is online';
}
// Clipboard images must be PNG; convert anything else (JPEG, HEIC, WebP...) with a canvas.
async function toPngBlob(blob, maxSide = 0) {
  if (blob.type === 'image/png' && !maxSide) return blob;
  const bmp = await createImageBitmap(blob);
  let w = bmp.width, h = bmp.height;
  if (maxSide && Math.max(w, h) > maxSide) { const k = maxSide / Math.max(w, h); w = Math.round(w * k); h = Math.round(h * k); }
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  c.getContext('2d').drawImage(bmp, 0, 0, w, h);
  bmp.close && bmp.close();
  return new Promise((res, rej) => c.toBlob(b => (b ? res(b) : rej(new Error('PNG conversion failed'))), 'image/png'));
}
async function sendImageToAllComputers(blob) {
  let body = blob;
  if (!['image/png', 'image/jpeg'].includes(blob.type)) body = await toPngBlob(blob);
  if (body.size > 25 * 1024 * 1024) body = await toPngBlob(blob, 4096);
  let w = 0, h = 0;
  try { const b = await createImageBitmap(body); w = b.width; h = b.height; b.close && b.close(); } catch (_) { /* size unknown */ }
  toast('Sending image…');
  const r = await api(`/api/clipboard/image?w=${w}&h=${h}`, { method: 'POST', headers: { 'Content-Type': body.type }, body });
  const j = await r.json().catch(() => ({}));
  if (j.ok) toast(`Image is on the clipboard of ${j.computers} computer${j.computers === 1 ? '' : 's'}`);
  else toast(j.error || 'Sending failed');
  refreshDevices();
}
async function fullSharedClip() {
  if (sharedClip && sharedClip.text != null) return sharedClip.text;
  const r = await api('/api/clipboard');
  return (await r.json()).text || '';
}
async function copySharedToPhone() {
  try {
    if (sharedClip && sharedClip.kind === 'image') {
      // The image download runs inside the tap's ClipboardItem promise (needed by Safari).
      await navigator.clipboard.write([new ClipboardItem({
        'image/png': fetch('/api/clipboard/image', { credentials: 'same-origin' })
          .then(r => r.blob()).then(b => toPngBlob(b)),
      })]);
      toast('Image copied to this phone');
      return;
    }
    if (sharedClip && sharedClip.text != null) {
      await navigator.clipboard.writeText(sharedClip.text);   // synchronous within the tap
    } else {
      // Large text: let Safari/Chrome wait for the download inside the same user gesture.
      await navigator.clipboard.write([new ClipboardItem({
        'text/plain': fetch('/api/clipboard', { credentials: 'same-origin' })
          .then(r => r.json()).then(j => new Blob([j.text || ''], { type: 'text/plain' })),
      })]);
    }
    toast('Copied to this phone');
  } catch (err) {
    toast(`Couldn't copy: ${err.message || err}`);
  }
}
async function sendToAllComputers(text) {
  if (!text) { toast('Nothing to send'); return; }
  const r = await api('/api/clipboard', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text }),
  });
  const j = await r.json().catch(() => ({}));
  if (j.ok) toast(`Sent to ${j.computers} computer${j.computers === 1 ? '' : 's'}`);
  else toast(j.error || 'Sending failed');
  refreshDevices();
}
// --------------------------------------------------------------------------- Add or remove a computer
const MAC_INSTALL = '/bin/bash -c "$(curl -fsSL https://github.com/EigenLayerovich/HomeDesk/releases/latest/download/install-macos.sh)"';
function renderAddList() {
  const list = $('#add-list');
  list.textContent = devices.length ? '' : 'None yet.';
  for (const d of devices) {
    const row = document.createElement('div');
    row.className = 'sync-row';
    row.innerHTML = '<div class="who"><div class="name"></div><div class="state"></div></div><button class="btn small">Remove</button>';
    $('.name', row).textContent = d.name;
    $('.state', row).textContent = d.online ? 'Online' : d.last_seen ? `Offline · last seen ${ago(d.last_seen)}` : 'Not connected yet';
    $('button', row).addEventListener('click', async () => {
      if (!confirm(`Remove ${d.name}? It can no longer connect. Its files and settings stay on it.`)) return;
      App.closeSession(d.id);
      await api(`/api/devices/${encodeURIComponent(d.id)}`, { method: 'DELETE' });
      await refreshDevices();
    });
    list.appendChild(row);
  }
}
async function copyFrom(field) {
  try { await navigator.clipboard.writeText(field.value); }
  catch (_) { field.select(); document.execCommand('copy'); }
  toast('Copied');
}
function setupAddComputer() {
  $('#add-mac').value = MAC_INSTALL;
  $('#btn-add').addEventListener('click', () => {
    $('#add-result').hidden = true;
    $('#add-code').value = $('#add-name').value = '';
    $('#add-local').hidden = !['localhost', '127.0.0.1'].includes(location.hostname);
    renderAddList();
    openSheet('sheet-add');
  });
  $('#add-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const r = await api('/api/devices', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: $('#add-name').value }),
    });
    const j = await r.json().catch(() => ({}));
    if (!j.ok) { toast(j.error || 'That did not work'); return; }
    $('#add-code').value = `${location.origin}#${j.token}`;
    $('#add-result').hidden = false;
    $('#add-name').value = '';
    $('#add-name').blur();
    refreshDevices();
  });
  $('#add-copy').addEventListener('click', () => copyFrom($('#add-code')));
  $('#add-copy-mac').addEventListener('click', () => copyFrom($('#add-mac')));
}

// --------------------------------------------------------------------------- Synced folder
function syncState(c) {
  const s = c.status;
  if (c.paused) return ['Paused, also for copied files'];
  if (!c.online) return ['Offline. Catches up when it is back'];
  if (!s) return ['Starting… (if this stays, update HomeDesk on this computer)'];
  if (s.state === 'error') return [s.error, true];
  if (s.state === 'ok') return [s.problem_count ? 'Up to date, except for the files below' : 'Up to date'];
  const parts = [];
  if (s.down) parts.push(`${s.down} to receive (${fmtSize(s.down_bytes)})`);
  if (s.up) parts.push(`${s.up} to share`);
  if (s.state === 'waiting') return [`Waiting: ${parts.join(', ')}. No online computer has these files`];
  return [`Syncing: ${parts.join(', ')}`];
}
function renderSyncCard() {
  const f = fileSync;
  $('#sync-card').hidden = !f || !devices.length;
  if (!f) return;
  const sw = $('#file-sync');
  if (document.activeElement !== sw) sw.checked = f.on;
  $('#sync-info').textContent = !f.on ? 'Off. Turn on to keep the "HomeDesk Sync" folder the same on all your computers.'
    : f.files ? `${f.files} file${f.files === 1 ? '' : 's'} · ${fmtSize(f.bytes)}`
      : 'On. Put files in "HomeDesk Sync" in your home folder on any computer and they appear on the others.';
  const list = $('#sync-computers'), problems = $('#sync-problems'), recent = $('#sync-recent');
  list.textContent = problems.textContent = recent.textContent = '';
  if (!f.on) return;
  for (const c of f.computers) {
    const [text, bad] = syncState(c);
    const row = document.createElement('div');
    row.className = 'sync-row';
    row.innerHTML = '<div class="who"><div class="name"></div><div class="state"></div></div><button class="btn small"></button>';
    $('.name', row).textContent = c.name;
    $('.state', row).textContent = text;
    $('.state', row).classList.toggle('bad', !!bad);
    const b = $('button', row);
    b.textContent = c.paused ? 'Resume' : 'Pause';
    b.addEventListener('click', () => { b.disabled = true; saveSetting({ file_sync_pause: { id: c.id, paused: !c.paused } }); });
    list.appendChild(row);
    for (const p of (c.status && c.status.problems) || []) {
      const d = document.createElement('div');
      d.textContent = `${c.name}: ${p.path}: ${p.msg}`;
      problems.appendChild(d);
    }
    const more = c.status ? c.status.problem_count - c.status.problems.length : 0;
    if (more > 0) problems.append(`…and ${more} more on ${c.name}`);
  }
  for (const r of f.recent.slice(0, 3)) {
    const d = document.createElement('div');
    d.textContent = `${{ added: 'New', updated: 'Changed', deleted: 'Deleted' }[r.what]}: ${r.path} · ${r.from} · ${ago(r.at)}`;
    recent.appendChild(d);
  }
}
async function saveSetting(body) {
  try {
    const r = await api('/api/settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
  } catch (err) { toast(`Couldn't save: ${err.message || err}`); }
  await refreshDevices();
}
function setupFileSync() {
  $('#file-sync').addEventListener('change', async (e) => {
    const on = e.target.checked;
    e.target.blur();
    await saveSetting({ file_sync: on });
    toast(fileSync && fileSync.on ? 'Folder sync on' : 'Folder sync off. Files stay where they are');
  });
}

function setupClipboardSync() {
  $('#clip-sync').addEventListener('change', async (e) => {
    const on = e.target.checked;
    await api('/api/settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ clipboard_sync: on }),
    });
    toast(on ? 'Clipboard sync on' : 'Clipboard sync off');
    refreshDevices();
  });
  $('#clip-dash-copy').addEventListener('click', copySharedToPhone);
  $('#clip-dash-send').addEventListener('click', async () => {
    let text = '';
    if (navigator.clipboard && navigator.clipboard.read) {
      try {
        for (const item of await navigator.clipboard.read()) {
          const imgType = item.types.find(t => t.startsWith('image/'));
          if (imgType) { await sendImageToAllComputers(await item.getType(imgType)); return; }
          if (item.types.includes('text/plain')) { text = await (await item.getType('text/plain')).text(); break; }
        }
      } catch (_) { /* permission denied or unsupported: fall back to text */ }
    }
    if (!text) try { text = await navigator.clipboard.readText(); } catch (_) { /* permission or unsupported */ }
    if (!text) text = prompt('Text to put on all computers\' clipboards:') || '';
    sendToAllComputers(text);
  });
  $('#clip-files-send').addEventListener('click', async () => {
    const r = await api('/api/clipboard/files', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: sharedClip.id }),
    });
    const j = await r.json().catch(() => ({}));
    toast(!j.ok ? j.error || 'Sending failed' : j.computers ? 'Sending…' : 'No other computer is online');
    refreshDevices();
  });
  $('#clip-dash-photo').addEventListener('click', () => $('#clip-photo-input').click());
  $('#clip-photo-input').addEventListener('change', async (e) => {
    const f = e.target.files[0];
    e.target.value = '';
    if (f) {
      try { await sendImageToAllComputers(f); } catch (err) { toast(`Couldn't send the photo: ${err.message || err}`); }
    }
  });
  $('#clip-all').addEventListener('click', () => sendToAllComputers($('#clip-text').value));
  $('#clip-shared').addEventListener('click', async () => {
    if (sharedClip && sharedClip.kind === 'image') {
      toast('The shared clipboard holds an image. It is already on every computer: just paste');
      return;
    }
    if (sharedClip && sharedClip.kind === 'files') { toast('The shared clipboard holds files. See the device list'); return; }
    try { $('#clip-text').value = await fullSharedClip(); } catch (_) { /* ignore */ }
    if (!$('#clip-text').value) toast('The shared clipboard is empty');
  });
}

function refreshThumbs() {
  for (const d of devices.filter(x => x.online)) {
    const img = new Image();
    img.onload = () => {
      const th = document.querySelector(`.device[data-id="${CSS.escape(d.id)}"] .thumb`);
      if (th) { th.style.backgroundImage = `url(${img.src})`; th.textContent = ''; }
    };
    img.src = `/api/devices/${encodeURIComponent(d.id)}/thumb?t=${Date.now()}`;
  }
}
function ago(ts) {
  const s = Date.now() / 1000 - ts;
  if (s < 90) return 'just now';
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

// --------------------------------------------------------------------------- Boot
function fixViewport() {
  const vv = window.visualViewport;
  const h = vv ? vv.height : window.innerHeight;
  document.documentElement.style.setProperty('--vvh', `${h}px`);
  $('#app').style.top = `${vv ? vv.offsetTop : 0}px`;
}
async function boot() {
  setupChrome();
  Files.setup();
  setupClipboardSync();
  setupFileSync();
  setupAddComputer();
  updateToolbar();
  fixViewport();
  if (window.visualViewport) {
    visualViewport.addEventListener('resize', fixViewport);
    visualViewport.addEventListener('scroll', fixViewport);
  }
  window.addEventListener('resize', fixViewport);
  document.addEventListener('gesturestart', e => e.preventDefault());
  document.addEventListener('visibilitychange', () => {
    if (!$('#session').hidden) App.render();
  });

  $('#login-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const err = $('#login-error');
    err.hidden = true;
    const r = await api('/api/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: $('#password').value }),
    });
    const j = await r.json().catch(() => ({}));
    if (j.ok) { $('#password').value = ''; showDash(); }
    else { err.textContent = j.error || 'Sign-in failed'; err.hidden = false; }
  });
  $('#btn-logout').addEventListener('click', async () => {
    for (const id of [...App.order]) App.closeSession(id);
    await api('/api/logout', { method: 'POST' });
    showLogin();
  });
  $('#btn-back-session').addEventListener('click', showSession);
  $('#btn-control-all').addEventListener('click', () => {
    devices.filter(d => d.online).forEach(d => App.open(d, { activate: false }));
    App.layout = 'grid';
    showSession();
  });

  if ('serviceWorker' in navigator && window.isSecureContext) {
    navigator.serviceWorker.register('sw.js').catch(() => {});
  }
  try {
    const me = await (await fetch('/api/me', { credentials: 'same-origin' })).json();
    if (me.authed) showDash(); else showLogin();
  } catch (_) {
    showLogin();
  }
}
boot();
