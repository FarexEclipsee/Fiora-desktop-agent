import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
import wave
from datetime import datetime
import numpy as np
import sounddevice as sd

import math as _math
try:
    from scipy.signal import sosfilt as _sosfilt
except Exception:
    _sosfilt = None

_VCFG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fiora_config.json")
_VCFG_CACHE = {"ts": 0.0, "data": {}}
_SOS_CACHE = {}


def _get_voice_cfg():
    now = time.time()
    if now - _VCFG_CACHE["ts"] > 2.5:
        _VCFG_CACHE["ts"] = now
        try:
            with open(_VCFG_PATH, "r", encoding="utf-8") as f:
                _VCFG_CACHE["data"] = json.load(f).get("voice", {})
        except Exception:
            pass
    return _VCFG_CACHE["data"]


def _warmth_sos(fs):
    if fs in _SOS_CACHE:
        return _SOS_CACHE[fs]
    def _shelf(f0, gain_db, high=False):
        A = 10.0 ** (gain_db / 40.0)
        w0 = 2.0 * _math.pi * f0 / fs
        cw, sw = _math.cos(w0), _math.sin(w0)
        alpha = sw / _math.sqrt(2.0)
        two_sa = 2.0 * _math.sqrt(A) * alpha
        if not high:
            b0 = A * ((A + 1) - (A - 1) * cw + two_sa)
            b1 = 2 * A * ((A - 1) - (A + 1) * cw)
            b2 = A * ((A + 1) - (A - 1) * cw - two_sa)
            a0 = (A + 1) + (A - 1) * cw + two_sa
            a1 = -2 * ((A - 1) + (A + 1) * cw)
            a2 = (A + 1) + (A - 1) * cw - two_sa
        else:
            b0 = A * ((A + 1) + (A - 1) * cw + two_sa)
            b1 = -2 * A * ((A - 1) + (A + 1) * cw)
            b2 = A * ((A + 1) + (A - 1) * cw - two_sa)
            a0 = (A + 1) - (A - 1) * cw + two_sa
            a1 = 2 * ((A - 1) - (A + 1) * cw)
            a2 = (A + 1) - (A - 1) * cw - two_sa
        return [b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]
    sos = np.array([_shelf(310.0, 1.4, False), _shelf(4400.0, -1.6, True)], dtype=np.float64)
    _SOS_CACHE[fs] = sos
    return sos


def _shape_audio(arr, sr):
    vcfg = _get_voice_cfg()
    vol = float(vcfg.get("volume", 0.74))
    spd = float(vcfg.get("speed", 1.00))
    eq_on = bool(vcfg.get("warmth_eq", True))

    x = np.asarray(arr, dtype=np.float32).reshape(-1)
    if len(x) == 0:
        return x.reshape(-1, 1)

    if abs(spd - 1.0) > 0.015 and len(x) > 16:
        spd = max(0.75, min(1.35, spd))
        new_len = max(8, int(round(len(x) / spd)))
        x = np.interp(np.linspace(0, len(x) - 1, new_len), np.arange(len(x)), x).astype(np.float32)

    if eq_on and _sosfilt is not None:
        try:
            x = _sosfilt(_warmth_sos(int(sr)), x.astype(np.float64)).astype(np.float32)
        except Exception:
            pass

    x = np.clip(x * vol, -0.98, 0.98)
    return np.ascontiguousarray(x.reshape(-1, 1), dtype=np.float32)


ALLOWED_TAGS = ("sigh", "chuckle", "laugh", "gasp")
TAG_COOLDOWN_SEC = 75.0


def clean_speech_text(text, allow_tag=True):
    """Strips markdown, code blocks, URLs, and [Action: ...] so Fiora speaks naturally."""
    t = str(text or "")
    t = re.sub(r"```[\s\S]*?```", "", t)
    t = re.sub(r"\[Action:[^\]]*\]", "", t, flags=re.IGNORECASE)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"[*_`#<>|]", "", t)
    t = re.sub(r"\s+", " ", t).strip()

    # Keep at most one valid vocal tag at the very start
    found_tag = ""
    m = re.match(r"^\[([a-zA-Z]+)\]\s*", t)
    if m and m.group(1).lower() in ALLOWED_TAGS:
        found_tag = f"[{m.group(1).lower()}] "
    t = re.sub(r"\[[^\]]+\]\s*", "", t).strip()
    if allow_tag and found_tag and t:
        return found_tag + t
    return t


class _OfflineONNXClient:
    """Talks to nano_worker.py (KitsuMate INT8 ONNX) in a background worker process."""

    def __init__(self, ref_wav="fiora_voice.wav"):
        self.base = os.path.dirname(os.path.abspath(__file__))
        self.ref_wav = os.path.abspath(ref_wav)
        self.worker_script = os.path.join(self.base, "nano_worker.py")
        self.proc = None
        self.ready = False
        self.failed = False
        self.sr = 24000
        self._lock = threading.Lock()
        if os.path.exists(self.worker_script) and os.path.exists(os.path.join(self.base, "kitsumate_onnx")):
            threading.Thread(target=self._boot, daemon=True, name="FioraONNXBoot").start()
        else:
            self.failed = True

    def _boot(self):
        try:
            self.proc = subprocess.Popen(
                [sys.executable, self.worker_script, self.ref_wav],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
            while True:
                line = self.proc.stdout.readline()
                if not line:
                    self.failed = True
                    return
                if line.startswith("NANO_RES:"):
                    msg = json.loads(line[9:])
                    if msg.get("ready"):
                        self.sr = int(msg.get("sr", 24000))
                        self.ready = True
                        print("[Voice] Offline KitsuMate INT8 ONNX engine READY")
                    else:
                        self.failed = True
                    return
        except Exception:
            self.failed = True

    def synth(self, text):
        if not self.ready or self.failed or self.proc is None or self.proc.poll() is not None:
            return None, self.sr
        with self._lock:
            try:
                self.proc.stdin.write(json.dumps({"text": text}) + "\n")
                self.proc.stdin.flush()
                while True:
                    line = self.proc.stdout.readline()
                    if not line:
                        self.failed = True
                        return None, self.sr
                    if line.startswith("NANO_RES:"):
                        res = json.loads(line[9:])
                        if not res.get("ok"):
                            return None, self.sr
                        path = res["path"]
                        with wave.open(path, "rb") as wf:
                            sr = wf.getframerate()
                            raw = wf.readframes(wf.getnframes())
                        try:
                            os.remove(path)
                        except OSError:
                            pass
                        arr = (np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0).reshape(-1, 1)
                        return arr, sr
            except Exception:
                return None, self.sr

    def close(self):
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                self.proc.stdin.flush()
                self.proc.terminate()
            except Exception:
                pass


class FioraVoice:
    def __init__(self, ref_wav="fiora_voice.wav", volume=0.72, mic=None):
        self.ref_wav = os.path.abspath(ref_wav)
        self.volume = float(volume)
        self.mic = mic
        self.lock = threading.RLock()
        self._last_tag_ts = 0.0

        # Tier 1: Fish Audio online streaming
        self.fish = None
        self.fish_sr = 24000
        try:
            from fish_tts import FishTTSClient, FISH_SR
            self.fish = FishTTSClient(self.ref_wav)
            self.fish_sr = FISH_SR
            if self.fish.available:
                print("[Voice] Fish Audio s3-pro-free ONLINE")
                threading.Thread(target=self._prewarm_fish, daemon=True).start()
        except Exception as e:
            print(f"[Voice] Fish Audio unavailable ({e}) -> offline engines ready")

        # Tier 2: Local KitsuMate INT8 ONNX
        self.onnx = _OfflineONNXClient(self.ref_wav)

        # Tier 3: Lazy Pocket TTS emergency net
        self._pocket_model = None
        self._pocket_state = None

    def _prewarm_fish(self):
        """Warms Fish Audio TLS + server cache at boot so first spoken reply is ~0.6s."""
        try:
            if self.fish and self.fish.available:
                for _ in self.fish.stream_pcm_chunks("Hi."):
                    break
        except Exception:
            pass

    def _get_pocket(self):
        if self._pocket_model is None:
            try:
                from pocket_tts import TTSModel
                self._pocket_model = TTSModel.load_model(temp=0.68)
                self._pocket_state = self._pocket_model.get_state_for_audio_prompt(self.ref_wav)
            except Exception:
                return None, None
        return self._pocket_model, self._pocket_state

    def speak(self, text, on_ready=None):
        now = time.time()
        cd_sec = float(_get_voice_cfg().get('tag_cooldown_sec', TAG_COOLDOWN_SEC))
        allow_tag = (now - self._last_tag_ts) >= cd_sec
        spoken = clean_speech_text(text, allow_tag=allow_tag)
        if not spoken:
            if on_ready:
                on_ready(0.0)
            return
        if spoken.startswith("["):
            self._last_tag_ts = now

        with self.lock:
            if self.mic is not None:
                self.mic.set_muted(True)
            t0 = time.time()
            try:
                # --- TIER 1: Fish Audio online streaming ---
                if self.fish is not None and self.fish.available:
                    ok = False
                    first = True
                    try:
                        with sd.OutputStream(samplerate=self.fish_sr, channels=1, dtype="float32") as stream:
                            for chunk in self.fish.stream_pcm_chunks(spoken):
                                ok = True
                                if first:
                                    first = False
                                    if on_ready:
                                        on_ready(time.time() - t0)
                                stream.write(_shape_audio(chunk, self.fish_sr))
                            if ok:
                                stream.write(np.zeros((int(self.fish_sr * 0.12), 1), dtype=np.float32))
                        if ok:
                            return
                    except Exception:
                        pass

                # --- TIER 2: Offline KitsuMate INT8 ONNX ---
                audio, sr = self.onnx.synth(spoken)
                if audio is not None and len(audio) > 0:
                    if on_ready:
                        on_ready(time.time() - t0)
                    with sd.OutputStream(samplerate=sr, channels=1, dtype="float32") as stream:
                        stream.write(_shape_audio(audio, sr))
                        stream.write(np.zeros((int(sr * 0.12), 1), dtype=np.float32))
                    return

                # --- TIER 3: Emergency Pocket TTS ---
                plain = clean_speech_text(spoken, allow_tag=False)
                pm, ps = self._get_pocket()
                if pm is not None and ps is not None and plain:
                    first = True
                    with sd.OutputStream(samplerate=pm.sample_rate, channels=1, dtype="float32") as stream:
                        for chunk in pm.generate_audio_stream(ps, plain):
                            arr = np.ascontiguousarray(chunk.detach().cpu().numpy(), dtype=np.float32).reshape(-1, 1)
                            if first:
                                first = False
                                if on_ready:
                                    on_ready(time.time() - t0)
                            stream.write(_shape_audio(arr, pm.sample_rate))
                        stream.write(np.zeros((int(pm.sample_rate * 0.12), 1), dtype=np.float32))
            finally:
                if self.mic is not None:
                    self.mic.set_muted(False, post_drain=0.28)

    def close(self):
        self.onnx.close()
