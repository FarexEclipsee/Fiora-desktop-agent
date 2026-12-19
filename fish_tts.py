import json
import os
import time
import numpy as np

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fish_voice_cache.json")
FISH_MODEL = "s3-pro-free"  # $0 fair-use S3 Pro endpoint (do not pass latency="low")
FISH_SR = 24000


def _load_cache():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def _save_cache(data):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


def _transcribe_ref_once(wav_path):
    """Auto-transcribes fiora_voice.wav once locally for inline ReferenceAudio fallback."""
    try:
        from faster_whisper import WhisperModel
        m = WhisperModel("base", device="cpu", compute_type="int8")
        segs, _ = m.transcribe(wav_path, language="en", beam_size=1)
        return " ".join(s.text.strip() for s in segs).strip()
    except Exception:
        return ""


class FishTTSClient:
    def __init__(self, ref_wav="fiora_voice.wav"):
        self.api_key = os.environ.get("FISH_API_KEY", "").strip()
        self.ref_wav = os.path.abspath(ref_wav)
        self.client = None
        self.reference_id = None
        self.ref_bytes = None
        self.ref_text = ""
        self.cooldown_until = 0.0
        self._init_client()

    def _init_client(self):
        if not self.api_key or self.api_key == "PASTE_YOUR_FISH_KEY_HERE":
            return
        try:
            from fishaudio import FishAudio
            self.client = FishAudio(api_key=self.api_key, timeout=20.0)
        except Exception as e:
            print(f"[Fish TTS] SDK load failed: {e}")
            self.client = None
            return

        cache = _load_cache()
        if os.path.exists(self.ref_wav):
            with open(self.ref_wav, "rb") as f:
                self.ref_bytes = f.read()

        # Reuse saved persistent voice ID if present
        if cache.get("reference_id"):
            self.reference_id = cache["reference_id"]
            return

        # Try creating a persistent voice model once (avoids uploading WAV on every reply)
        if self.ref_bytes:
            try:
                voice = self.client.voices.create(
                    title="Fiora Voice",
                    voices=[self.ref_bytes],
                    description="Fiora assistant voice clone",
                )
                vid = getattr(voice, "id", None) or (voice.get("id") if isinstance(voice, dict) else None)
                if vid:
                    self.reference_id = vid
                    cache["reference_id"] = vid
                    _save_cache(cache)
                    print(f"[Fish TTS] Cloned & saved Fiora voice ID: {vid}")
                    return
            except Exception as e:
                print(f"[Fish TTS] Persistent voice create skipped ({e}); using inline cloning.")

            # Fallback: inline ReferenceAudio with cached local transcript
            self.ref_text = cache.get("ref_text", "")
            if not self.ref_text:
                self.ref_text = _transcribe_ref_once(self.ref_wav)
                cache["ref_text"] = self.ref_text
                _save_cache(cache)

    @property
    def available(self):
        return self.client is not None and time.time() >= self.cooldown_until

    def stream_pcm_chunks(self, text):
        """Yields float32 numpy chunks (N, 1) at 24kHz as Fish Audio streams them."""
        if not self.available:
            return
        from fishaudio.types import TTSConfig, ReferenceAudio

        cfg_kwargs = {"format": "pcm", "sample_rate": FISH_SR}
        if self.reference_id:
            cfg_kwargs["reference_id"] = self.reference_id
        elif self.ref_bytes:
            cfg_kwargs["references"] = [ReferenceAudio(audio=self.ref_bytes, text=self.ref_text)]

        config = TTSConfig(**cfg_kwargs)
        buf = bytearray()
        try:
            for chunk in self.client.tts.stream(text=text, model=FISH_MODEL, config=config):
                if not chunk:
                    continue
                buf.extend(chunk)
                usable = len(buf) - (len(buf) % 2)
                if usable >= 2:
                    raw = bytes(buf[:usable])
                    del buf[:usable]
                    arr = (np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0).reshape(-1, 1)
                    yield arr
        except Exception as e:
            err = str(e).lower()
            # Cool down 60s on rate limit or network drop so offline fallback takes over immediately
            self.cooldown_until = time.time() + (120.0 if "429" in err or "limit" in err else 30.0)
            print(f"[Fish TTS] Stream failed ({type(e).__name__}: {e}) -> falling back offline...")
            raise
