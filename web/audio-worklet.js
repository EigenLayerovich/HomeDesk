// HomeDesk audio player: a small jitter buffer that plays decoded PCM chunks.
// Chunks arrive as {l, r, rate} (Float32Array per channel). Playback starts after
// PREBUFFER seconds are queued; if latency builds up past MAX_LATENCY (e.g. after a
// network hiccup) the oldest audio is dropped so sound stays close to real time.
const PREBUFFER = 0.08;
const MAX_LATENCY = 0.35;
const TRIM_TO = 0.12;

class HDPlayer extends AudioWorkletProcessor {
  constructor() {
    super();
    this.q = [];          // {l, r, ratio, i}
    this.buffered = 0;    // output frames queued
    this.playing = false;
    this.port.onmessage = (e) => {
      const m = e.data;
      if (m.flush) { this.q = []; this.buffered = 0; this.playing = false; return; }
      const ratio = m.rate / sampleRate;            // input samples per output frame
      this.q.push({ l: m.l, r: m.r, ratio, i: 0 });
      this.buffered += m.l.length / ratio;
      if (this.buffered > MAX_LATENCY * sampleRate) {
        while (this.q.length > 1 && this.buffered > TRIM_TO * sampleRate) {
          const d = this.q.shift();
          this.buffered -= (d.l.length - d.i) / d.ratio;
        }
        this.port.postMessage({ trimmed: true });
      }
    };
  }

  process(_inputs, outputs) {
    const out = outputs[0];
    const L = out[0], R = out[1] || out[0];
    if (!this.playing) {
      if (this.buffered < PREBUFFER * sampleRate) return true;   // output silence
      this.playing = true;
    }
    for (let k = 0; k < L.length; k++) {
      let c = this.q[0];
      while (c && c.i >= c.l.length) { this.q.shift(); c = this.q[0]; }
      if (!c) { this.playing = false; this.buffered = 0; break; }   // underrun: re-buffer
      const i0 = c.i | 0, f = c.i - i0, n = c.l.length;
      if (f && i0 + 1 < n) {
        L[k] = c.l[i0] + (c.l[i0 + 1] - c.l[i0]) * f;
        R[k] = c.r[i0] + (c.r[i0 + 1] - c.r[i0]) * f;
      } else {
        L[k] = c.l[i0]; R[k] = c.r[i0];
      }
      c.i += c.ratio;
      this.buffered -= 1;
    }
    return true;
  }
}
registerProcessor('hd-player', HDPlayer);

// Microphone capture: resamples the input to `rate` (48 kHz for Opus, 16 kHz for PCM)
// and posts mono Float32Array chunks of 20 ms to the main thread.
class HDMic extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.rate = options.processorOptions.rate;
    this.ratio = sampleRate / this.rate;     // input samples per output sample
    this.pos = 0;                            // read position in the current block (-1 = last sample of previous block)
    this.prev = 0;
    this.frame = Math.round(this.rate * 0.02);
    this.buf = new Float32Array(this.frame);
    this.n = 0;
  }
  process(inputs) {
    const ch = inputs[0];
    if (!ch || !ch.length) return true;
    const x = ch[0], len = x.length;
    while (this.pos <= len - 1) {
      const i0 = Math.floor(this.pos), f = this.pos - i0;
      const a = i0 < 0 ? this.prev : x[i0];
      const b = i0 + 1 < len ? x[i0 + 1] : a;
      this.buf[this.n++] = a + (b - a) * f;
      if (this.n === this.frame) {
        this.port.postMessage(this.buf, [this.buf.buffer]);
        this.buf = new Float32Array(this.frame);
        this.n = 0;
      }
      this.pos += this.ratio;
    }
    this.pos -= len;
    this.prev = x[len - 1];
    return true;
  }
}
registerProcessor('hd-mic', HDMic);
