"""
HomeDesk agent: system-audio capture and encoding.

What you hear on the computer is captured, encoded as Opus (20 ms packets,
32-128 kbit/s) and sent to the phone, which decodes it with WebCodecs.
Browsers without WebCodecs get 16-bit PCM at 24 kHz instead.

Capture backends
  Windows : WASAPI loopback of the default output device   (soundcard)
  macOS   : ScreenCaptureKit system audio, macOS 13+       (pyobjc)
            or, as a fallback, a "BlackHole" virtual input  (soundcard)
  Linux   : PulseAudio/PipeWire monitor of the default sink (soundcard)
  test    : HOMEDESK_AUDIO_TEST=1 plays a tone (no audio hardware needed)
"""
from __future__ import annotations

import importlib
import logging
import os
import queue
import sys
import threading
import time
from typing import Callable

import numpy as np

log = logging.getLogger("agent.audio")
IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform.startswith("win")

RATE = 48000          # capture and Opus sample rate
FRAME = 960           # 20 ms
PCM_RATE = 24000      # fallback PCM rate (halved to save bandwidth)

Emit = Callable[[int, bytes], None]   # (subscriber id, payload) -> None, called from the capture thread


# --------------------------------------------------------------------------- #
# Capture backends. Each calls push(float32 array of shape (n, 2) at 48 kHz).
# --------------------------------------------------------------------------- #
class _ThreadBackend:
    name = "?"

    def __init__(self, push, on_error):
        self.push, self.on_error = push, on_error
        self.running = False
        self.thread: threading.Thread | None = None

    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self._run_guarded, name=f"audio-{self.name}", daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False

    def _run_guarded(self):
        failures = 0
        while self.running:
            try:
                self.run()
                failures = 0
            except Exception as e:  # noqa: BLE001
                failures += 1
                log.warning("audio capture (%s) failed: %r", self.name, e)
                if failures == 1:
                    self.on_error(f"Audio capture problem: {e}")
                time.sleep(min(2 * failures, 10))

    def run(self):
        raise NotImplementedError


class ToneBackend(_ThreadBackend):
    """Synthetic source for testing: a soft two-note chime, in real time."""
    name = "test tone"

    def run(self):
        n = 0
        t_next = time.perf_counter()
        while self.running:
            t = (np.arange(FRAME) + n) / RATE
            note = 440 if (n // RATE) % 2 == 0 else 660
            mono = 0.2 * np.sin(2 * np.pi * note * t)
            self.push(np.stack([mono, mono], axis=1).astype(np.float32))
            n += FRAME
            t_next += FRAME / RATE
            time.sleep(max(0.0, t_next - time.perf_counter()))


class SoundcardBackend(_ThreadBackend):
    """WASAPI loopback (Windows), PulseAudio monitor (Linux) or a named input (BlackHole on macOS)."""

    def __init__(self, push, on_error, input_name: str | None = None):
        super().__init__(push, on_error)
        self.input_name = input_name
        self.name = f"input '{input_name}'" if input_name else "system loopback"

    def run(self):
        if IS_WIN:
            import ctypes
            ctypes.windll.ole32.CoInitializeEx(None, 0)  # COM for this thread (MTA)
        import soundcard as sc

        if self.input_name:
            mic = next(m for m in sc.all_microphones() if self.input_name.lower() in m.name.lower())
            device_key = mic.name
        else:
            spk = sc.default_speaker()
            mic = sc.get_microphone(id=str(spk.name), include_loopback=True)
            device_key = spk.name
        log.info("Capturing audio from %s", device_key)
        last_check = time.monotonic()
        with mic.recorder(samplerate=RATE, channels=2, blocksize=FRAME) as rec:
            while self.running:
                data = rec.record(numframes=FRAME)
                if data.ndim == 1:
                    data = data[:, None]
                if data.shape[1] == 1:
                    data = np.repeat(data, 2, axis=1)
                self.push(np.ascontiguousarray(data[:, :2], dtype=np.float32))
                # Follow the default output (e.g. headphones plugged in).
                if not self.input_name and time.monotonic() - last_check > 3:
                    last_check = time.monotonic()
                    if sc.default_speaker().name != device_key:
                        log.info("Default audio output changed; switching")
                        return


_mac_push = None          # the running ScreenCaptureKit backend's push function
_mac_output_class = None


def _mac_output():
    """Create (once) the Objective-C class that receives ScreenCaptureKit buffers."""
    global _mac_output_class
    if _mac_output_class is None:
        from Foundation import NSObject

        class HomeDeskAudioOutput(NSObject):
            def stream_didOutputSampleBuffer_ofType_(self, stream, sbuf, kind):
                if kind != 1 or _mac_push is None:   # 1 = SCStreamOutputTypeAudio
                    return
                try:
                    pcm = _sample_buffer_to_pcm(sbuf)
                except Exception as e:  # noqa: BLE001
                    log.debug("audio buffer conversion failed: %r", e)
                    return
                if pcm is not None:
                    _mac_push(pcm)

        _mac_output_class = HomeDeskAudioOutput
    return _mac_output_class.alloc().init()


def _sample_buffer_to_pcm(sbuf):
    import CoreMedia as CM

    if CM.CMSampleBufferGetNumSamples(sbuf) <= 0:
        return None
    asbd = CM.CMAudioFormatDescriptionGetStreamBasicDescription(CM.CMSampleBufferGetFormatDescription(sbuf))
    channels = int(asbd.mChannelsPerFrame) or 2
    block = CM.CMSampleBufferGetDataBuffer(sbuf)
    length = CM.CMBlockBufferGetDataLength(block)
    buf = bytearray(length)
    res = CM.CMBlockBufferCopyDataBytes(block, 0, length, buf)
    status, data = (res if isinstance(res, tuple) else (res, None))
    if status != 0:
        return None
    raw = bytes(data) if isinstance(data, (bytes, bytearray, memoryview)) else bytes(buf)
    flags, bits = int(asbd.mFormatFlags), int(asbd.mBitsPerChannel)
    if flags & 1 and bits == 32:                       # kAudioFormatFlagIsFloat
        arr = np.frombuffer(raw, dtype="<f4")
    elif bits == 16:
        arr = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    else:
        return None
    if flags & 32:                                     # kAudioFormatFlagIsNonInterleaved (planar)
        arr = arr.reshape(channels, -1).T
    else:
        arr = arr.reshape(-1, channels)
    arr = arr[:, :2] if channels >= 2 else np.repeat(arr, 2, axis=1)
    rate = float(asbd.mSampleRate)
    if rate and abs(rate - RATE) > 1:
        n_out = int(round(len(arr) * RATE / rate))
        x = np.linspace(0, len(arr) - 1, n_out)
        arr = np.stack([np.interp(x, np.arange(len(arr)), arr[:, c]) for c in (0, 1)], axis=1)
    return np.ascontiguousarray(arr, dtype=np.float32)


class MacBackend:
    """System audio through ScreenCaptureKit (macOS 13+, uses the Screen Recording permission)."""
    name = "ScreenCaptureKit"

    def __init__(self, push, on_error):
        self.push, self.on_error = push, on_error
        self.stream = None
        self.output = None

    def start(self):
        global _mac_push
        import CoreMedia as CM
        import ScreenCaptureKit as SCK

        box: dict = {}
        got = threading.Event()

        def on_content(content, error):
            box["content"], box["error"] = content, error
            got.set()
        SCK.SCShareableContent.getShareableContentWithCompletionHandler_(on_content)
        if not got.wait(10):
            raise RuntimeError("ScreenCaptureKit did not respond")
        if box.get("error") is not None or box.get("content") is None:
            raise RuntimeError("Screen Recording permission is required for audio "
                               f"({box.get('error')})")
        displays = box["content"].displays()
        if not displays:
            raise RuntimeError("no display found")
        filt = SCK.SCContentFilter.alloc().initWithDisplay_excludingWindows_(displays[0], [])
        cfg = SCK.SCStreamConfiguration.alloc().init()
        cfg.setCapturesAudio_(True)
        cfg.setExcludesCurrentProcessAudio_(True)
        cfg.setSampleRate_(RATE)
        cfg.setChannelCount_(2)
        # We only want audio; keep the (mandatory) video part as cheap as possible.
        cfg.setWidth_(2)
        cfg.setHeight_(2)
        cfg.setMinimumFrameInterval_(CM.CMTimeMake(1, 1))
        _mac_push = self.push
        self.output = _mac_output()
        self.stream = SCK.SCStream.alloc().initWithFilter_configuration_delegate_(filt, cfg, None)
        for kind in (SCK.SCStreamOutputTypeAudio, SCK.SCStreamOutputTypeScreen):
            res = self.stream.addStreamOutput_type_sampleHandlerQueue_error_(self.output, kind, None, None)
            ok = res[0] if isinstance(res, tuple) else res
            if not ok:
                raise RuntimeError(f"could not add stream output: {res}")
        started = threading.Event()

        def on_start(error):
            box["start_error"] = error
            started.set()
        self.stream.startCaptureWithCompletionHandler_(on_start)
        if not started.wait(10):
            raise RuntimeError("audio capture did not start")
        if box.get("start_error") is not None:
            raise RuntimeError(f"audio capture failed to start: {box['start_error']}")
        log.info("Capturing system audio with ScreenCaptureKit")

    def stop(self):
        global _mac_push
        _mac_push = None
        if self.stream is not None:
            try:
                self.stream.stopCaptureWithCompletionHandler_(None)
            except Exception:  # noqa: BLE001
                pass
            self.stream = None


def _blackhole_name() -> str | None:
    try:
        import soundcard as sc
        for m in sc.all_microphones():
            if "blackhole" in m.name.lower():
                return m.name
    except Exception:  # noqa: BLE001
        pass
    return None


def probe() -> tuple[bool, str]:
    """Cheap check whether audio can work on this machine, without starting capture."""
    try:
        importlib.import_module("av")
    except ImportError:
        return False, "Audio needs PyAV on the computer: pip install av"
    if os.environ.get("HOMEDESK_AUDIO_TEST"):
        return True, ToneBackend.name
    if IS_MAC:
        try:
            importlib.import_module("ScreenCaptureKit")
            return True, MacBackend.name
        except ImportError:
            pass
        if _blackhole_name():
            return True, "BlackHole"
        return False, ("Audio needs macOS 13+ with pyobjc-framework-ScreenCaptureKit installed, "
                       "or the BlackHole virtual audio device")
    try:
        importlib.import_module("soundcard")  # on Linux this also checks for a PulseAudio server
        return True, "system loopback"
    except Exception as e:  # noqa: BLE001
        return False, f"No audio capture available: {e}"


# --------------------------------------------------------------------------- #
# Encoding and fan-out
# --------------------------------------------------------------------------- #
class _OpusEncoder:
    def __init__(self, bitrate: int):
        import av
        self.av = av
        self.ctx = av.CodecContext.create("libopus", "w")
        self.ctx.sample_rate = RATE
        self.ctx.layout = "stereo"
        self.ctx.format = "flt"
        self.ctx.bit_rate = bitrate
        self.ctx.options = {"application": "audio", "frame_duration": "20"}
        self.pts = 0

    def encode(self, frame: np.ndarray) -> list[bytes]:
        f = self.av.AudioFrame.from_ndarray(frame.reshape(1, -1), format="flt", layout="stereo")
        f.sample_rate = RATE
        f.pts = self.pts
        self.pts += len(frame)
        return [bytes(p) for p in self.ctx.encode(f)]


class AudioHub:
    """Runs one capture backend while anyone listens and encodes for each listener."""

    def __init__(self, emit: Emit, on_error: Callable[[str], None]):
        self.emit = emit
        self.on_error = on_error
        self.lock = threading.Lock()          # guards subs / encoders / buffer
        self.start_lock = threading.Lock()    # serialises backend start/stop
        self.subs: dict[int, tuple[str, int]] = {}   # id -> (codec, bitrate)
        self.encoders: dict[int, _OpusEncoder] = {}
        self.buf = np.zeros((0, 2), dtype=np.float32)
        self.backend = None
        self.backend_name = ""
        # While the phone's microphone plays through the same speakers we capture,
        # mute what we send back so you don't hear yourself with a delay.
        self.duck_until = 0.0

    # called from executor threads --------------------------------------- #
    def subscribe(self, sub: int, codec: str, bitrate: int) -> str | None:
        ok, why = probe()
        if not ok:
            return why
        codec = "pcm" if codec == "pcm" else "opus"
        bitrate = int(min(max(bitrate, 16000), 192000))
        with self.lock:
            self.subs[sub] = (codec, bitrate)
            if codec == "opus" and bitrate not in self.encoders:
                try:
                    self.encoders[bitrate] = _OpusEncoder(bitrate)
                except Exception as e:  # noqa: BLE001
                    del self.subs[sub]
                    return f"Opus encoder unavailable: {e}"
        with self.start_lock:
            if self.backend is None:
                err = self._start_backend()
                if err:
                    with self.lock:
                        self.subs.pop(sub, None)
                    return err
        return None

    def unsubscribe(self, sub: int):
        with self.lock:
            if self.subs.pop(sub, None) is None:
                return
            used = {b for c, b in self.subs.values() if c == "opus"}
            for b in list(self.encoders):
                if b not in used:
                    del self.encoders[b]
            idle = not self.subs
        if idle:
            with self.start_lock:
                if self.backend is not None and not self.subs:
                    log.info("Stopping audio capture")
                    self.backend.stop()
                    self.backend = None
                    self.buf = np.zeros((0, 2), dtype=np.float32)

    def _start_backend(self) -> str | None:
        candidates = []
        if os.environ.get("HOMEDESK_AUDIO_TEST"):
            candidates.append(lambda: ToneBackend(self.push, self.on_error))
        elif IS_MAC:
            candidates.append(lambda: MacBackend(self.push, self.on_error))
            bh = _blackhole_name()
            if bh:
                candidates.append(lambda: SoundcardBackend(self.push, self.on_error, bh))
        else:
            candidates.append(lambda: SoundcardBackend(self.push, self.on_error))
        errors = []
        for make in candidates:
            backend = make()
            try:
                backend.start()
            except Exception as e:  # noqa: BLE001
                log.warning("audio backend %s failed: %r", backend.name, e)
                errors.append(str(e))
                continue
            self.backend, self.backend_name = backend, backend.name
            log.info("Audio capture started (%s)", backend.name)
            return None
        return "; ".join(errors) or "no audio backend available"

    # called from the capture thread -------------------------------------- #
    def push(self, pcm: np.ndarray):
        with self.lock:
            if not self.subs:
                return
            self.buf = np.concatenate([self.buf, pcm]) if len(self.buf) else pcm
            if len(self.buf) > RATE:  # producer far ahead of us; drop the backlog
                self.buf = self.buf[-FRAME * 5:]
            out: list[tuple[int, bytes]] = []
            ducking = time.monotonic() < self.duck_until
            while len(self.buf) >= FRAME:
                frame, self.buf = self.buf[:FRAME], self.buf[FRAME:]
                if ducking:
                    frame = frame * 0.03
                packets = {b: enc.encode(frame) for b, enc in self.encoders.items()}
                pcm16 = None
                for sub, (codec, bitrate) in self.subs.items():
                    if codec == "opus":
                        out += [(sub, p) for p in packets.get(bitrate, [])]
                    else:
                        if pcm16 is None:
                            half = frame.reshape(-1, 2, 2).mean(axis=1)       # 48 kHz -> 24 kHz
                            pcm16 = (np.clip(half, -1, 1) * 32767).astype("<i2").tobytes()
                        out.append((sub, pcm16))
        for sub, payload in out:
            self.emit(sub, payload)


# --------------------------------------------------------------------------- #
# Microphone: phone -> computer
# --------------------------------------------------------------------------- #
VIRTUAL_HINTS = ("cable input", "vb-audio", "blackhole", "homedesk", "voicemeeter", "loopback audio")


def mic_targets() -> list[dict]:
    """Output devices the phone's microphone can be played into.

    "virtual" devices are audio cables (VB-CABLE, BlackHole...): whatever is played
    into them shows up as a microphone that Zoom/Teams/Discord can select.
    """
    import soundcard as sc
    default = sc.default_speaker().name
    out = []
    for spk in sc.all_speakers():
        virtual = any(h in spk.name.lower() for h in VIRTUAL_HINTS)
        if virtual or spk.name == default:
            out.append({"name": spk.name, "virtual": virtual, "default": spk.name == default})
    out.sort(key=lambda t: (not t["virtual"], t["name"].lower()))
    return out


class MicPlayer:
    """Plays one phone's microphone stream on an output device of this computer."""

    def __init__(self, target: str | None, codec: str, rate: int, hub: AudioHub | None):
        self.codec = "pcm" if codec == "pcm" else "opus"
        self.rate = int(rate) if self.codec == "pcm" else RATE
        self.hub = hub
        self.queue: queue.Queue = queue.Queue()
        self.running = True
        self.decoder = None
        if self.codec == "opus":
            import av
            self.av = av
            self.decoder = av.CodecContext.create("libopus", "r")
            self.decoder.sample_rate = RATE
            self.decoder.layout = "mono"
        if IS_WIN:
            import ctypes
            ctypes.windll.ole32.CoInitializeEx(None, 0)
        import soundcard as sc
        default = sc.default_speaker()
        # Default: a virtual cable if one is installed (so apps can use the phone as a
        # microphone), otherwise the speakers.
        cables = [s for s in sc.all_speakers() if any(h in s.name.lower() for h in VIRTUAL_HINTS)]
        self.speaker = cables[0] if cables else default
        if target:
            match = [s for s in sc.all_speakers() if s.name == target]
            if not match:
                raise RuntimeError(f"audio device '{target}' not found")
            self.speaker = match[0]
        self.virtual = any(h in self.speaker.name.lower() for h in VIRTUAL_HINTS)
        # Our own playback is only re-captured when it goes to the captured (default) speakers;
        # macOS ScreenCaptureKit already excludes this process's audio.
        self.echo_risk = not self.virtual and self.speaker.name == default.name and not IS_MAC
        self.thread = threading.Thread(target=self._run, name="mic-player", daemon=True)
        self.thread.start()
        log.info("Phone microphone -> %s", self.speaker.name)

    @property
    def target_name(self) -> str:
        return self.speaker.name

    def feed(self, payload: bytes):
        """Event loop: decode one packet and queue it for playback."""
        if self.codec == "opus":
            pcm = []
            for fr in self.decoder.decode(self.av.Packet(payload)):
                a = fr.to_ndarray().reshape(-1)
                pcm.append(a.astype(np.float32) / 32768.0 if a.dtype == np.int16 else a.astype(np.float32))
            if not pcm:
                return
            mono = np.concatenate(pcm)
        else:
            mono = np.frombuffer(payload, dtype="<i2").astype(np.float32) / 32768.0
            if self.rate != RATE and len(mono):
                n_out = int(round(len(mono) * RATE / self.rate))
                mono = np.interp(np.linspace(0, len(mono) - 1, n_out), np.arange(len(mono)), mono)
                mono = mono.astype(np.float32)
        if self.hub is not None and self.echo_risk and len(mono) and float(np.sqrt(np.mean(mono ** 2))) > 0.01:
            self.hub.duck_until = time.monotonic() + 0.4   # half-duplex while you talk
        if self.queue.qsize() > 10:        # ~200 ms behind: drop backlog to stay live
            while self.queue.qsize() > 2:
                try:
                    self.queue.get_nowait()
                except queue.Empty:
                    break
        self.queue.put_nowait(mono)

    def _run(self):
        try:
            if IS_WIN:
                import ctypes
                ctypes.windll.ole32.CoInitializeEx(None, 0)
            with self.speaker.player(samplerate=RATE, channels=2, blocksize=FRAME) as player:
                while self.running:
                    try:
                        mono = self.queue.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    player.play(np.repeat(mono[:, None], 2, axis=1))
        except Exception as e:  # noqa: BLE001
            log.warning("microphone playback failed: %r", e)

    def stop(self):
        self.running = False
        log.info("Phone microphone stopped")


__all__ = ["AudioHub", "MicPlayer", "mic_targets", "probe", "RATE", "PCM_RATE"]
