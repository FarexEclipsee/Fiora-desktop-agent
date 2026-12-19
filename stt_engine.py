import base64
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import wave
from types import SimpleNamespace

KEYTERMS = [
    "Fiora",
    "Wake up Fiora",
    "Hey Fiora",
    "Farex",
    "Falko",
    "WhatsApp",
    "YouTube",
    "Chrome",
    "playlist",
    "playlists",
    "send it",
    "Instagram",
    "Minecraft",
    "Bedwars",
]
DEFAULT_PROMPT = ", ".join(KEYTERMS)
GROQ_MODELS = ("whisper-large-v3-turbo", "whisper-large-v3")


def _wav_to_float32_16k(path):
    """Read WAV via stdlib wave + numpy to bypass PyAV metadata_errors crash."""
    import wave as _wave
    import numpy as _np
    try:
        with _wave.open(path, "rb") as wf:
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        if sw == 2:
            arr = _np.frombuffer(raw, dtype=_np.int16).astype(_np.float32) / 32768.0
        elif sw == 4:
            arr = _np.frombuffer(raw, dtype=_np.int32).astype(_np.float32) / 2147483648.0
        else:
            return path
        if ch > 1:
            arr = arr.reshape(-1, ch).mean(axis=1)
        if sr != 16000 and len(arr) > 0:
            new_len = max(1, int(round(len(arr) * 16000.0 / sr)))
            arr = _np.interp(
                _np.linspace(0, len(arr) - 1, new_len),
                _np.arange(len(arr)),
                arr,
            ).astype(_np.float32)
        return _np.ascontiguousarray(arr, dtype=_np.float32)
    except Exception:
        return path


class _CompatObj(dict):
    """Supports both attribute access (obj.text) and dict access (obj['text'])."""
    def __getattr__(self, key):
        try:
            return self[key]
        except KeyError:
            raise AttributeError(key)

    def model_dump(self):
        return dict(self)


def _wav_duration(raw_bytes):
    try:
        with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
            fr = wf.getframerate() or 16000
            return max(0.1, wf.getnframes() / float(fr))
    except Exception:
        return 1.0


def _build_result(text, duration, resp_fmt=None):
    text = (text or "").strip()
    if resp_fmt == "text":
        return text
    segs = []
    if text:
        segs.append(_CompatObj(
            text=text,
            start=0.0,
            end=float(duration),
            avg_logprob=-0.12,
            no_speech_prob=0.02,
        ))
    return _CompatObj(
        text=text,
        language="english",
        duration=float(duration),
        segments=segs,
    )


def _extract_audio_bytes(file_arg):
    fname = "audio.wav"
    if isinstance(file_arg, tuple):
        if len(file_arg) >= 1 and isinstance(file_arg[0], str):
            fname = file_arg[0]
        src = file_arg[1] if len(file_arg) >= 2 else b""
        if isinstance(src, (bytes, bytearray)):
            return fname, bytes(src)
        if hasattr(src, "read"):
            try:
                if hasattr(src, "seek"):
                    src.seek(0)
            except Exception:
                pass
            return fname, src.read()
        return fname, bytes(src)

    if isinstance(file_arg, (bytes, bytearray)):
        return fname, bytes(file_arg)

    if isinstance(file_arg, (str, os.PathLike)):
        path = os.fspath(file_arg)
        with open(path, "rb") as f:
            return os.path.basename(path) or fname, f.read()

    if hasattr(file_arg, "read"):
        fname = os.path.basename(getattr(file_arg, "name", fname) or fname)
        try:
            if hasattr(file_arg, "seek"):
                file_arg.seek(0)
        except Exception:
            pass
        return fname, file_arg.read()

    raise ValueError(f"Unsupported audio input type: {type(file_arg)}")


def _discover_gemini_key():
    for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val and not val.startswith("PASTE_"):
            return val

    # Auto-read Gemini key from assistant.py's PROVIDERS list at runtime
    main_mod = sys.modules.get("__main__")
    for p in getattr(main_mod, "PROVIDERS", []) or []:
        if isinstance(p, dict) and "generativelanguage.googleapis.com" in str(p.get("url", "")):
            k = str(p.get("key", "")).strip()
            if k and not k.startswith("PASTE_"):
                return k

    # Fallback: read AIza... key from assistant.py if running standalone tests
    ap = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assistant.py")
    if os.path.exists(ap):
        try:
            txt = open(ap, encoding="utf-8", errors="ignore").read()
            m = re.search(r'["\'](AIza[0-9A-Za-z_-]{30,})["\']', txt)
            if m:
                return m.group(1)
        except Exception:
            pass
    return ""


class _SmartTranscriptions:
    def __init__(self, raw_client):
        self._raw = raw_client
        self._cooldowns = {}
        self._local_model = None
        self._local_lock = threading.Lock()
        self._gemini_client = None
        self._gemini_checked = False
        self._gemini_inline_ok = True

    def _deepgram_key(self):
        k = os.environ.get("DEEPGRAM_API_KEY", "").strip()
        return "" if (not k or k.startswith("PASTE_")) else k

    def _get_gemini_client(self):
        if not self._gemini_checked:
            self._gemini_checked = True
            key = _discover_gemini_key()
            if key:
                try:
                    from google import genai
                    self._gemini_client = genai.Client(
                        api_key=key, http_options={"api_version": "v1beta"}
                    )
                except Exception as e:
                    print(f"[STT] Gemini SDK init skipped: {e}")
        return self._gemini_client

    def _transcribe_deepgram(self, raw_bytes, lang):
        key = self._deepgram_key()
        if not key:
            return None
        params = [
            ("model", "nova-3"),
            ("smart_format", "true"),
            ("punctuate", "true"),
            ("language", lang or "en"),
        ] + [("keyterm", term) for term in KEYTERMS]
        url = "https://api.deepgram.com/v1/listen?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url,
            data=raw_bytes,
            headers={
                "Authorization": f"Token {key}",
                "Content-Type": "audio/wav",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        alt = data["results"]["channels"][0]["alternatives"][0]
        text = (alt.get("transcript") or "").strip()
        duration = float(data.get("metadata", {}).get("duration") or _wav_duration(raw_bytes))
        return text, duration

    def _extract_gemini_text(self, resp):
        out = getattr(resp, "output_text", None)
        if out:
            return str(out).strip()
        for item in getattr(resp, "outputs", None) or []:
            txt = getattr(item, "text", None) or (item.get("text") if isinstance(item, dict) else None)
            if txt:
                return str(txt).strip()
        return ""

    def _transcribe_gemini(self, raw_bytes):
        client = self._get_gemini_client()
        if client is None:
            return None

        gen_cfg = {
            "transcription_config": {
                "custom_vocabulary": KEYTERMS,
                "mode": {"type": "verbatim"},
            }
        }
        duration = _wav_duration(raw_bytes)

        # Fast path: inline base64 audio (skips extra file-upload round trip)
        if self._gemini_inline_ok:
            try:
                b64 = base64.b64encode(raw_bytes).decode("ascii")
                resp = client.interactions.create(
                    model="gemini-transcribe-1",
                    input=[{"type": "audio", "data": b64, "mime_type": "audio/wav"}],
                    generation_config=gen_cfg,
                    store=False,
                )
                return self._extract_gemini_text(resp), duration
            except Exception as e:
                err = str(e).lower()
                if any(w in err for w in ("429", "quota", "rate", "resource_exhausted", "401", "403")):
                    raise
                self._gemini_inline_ok = False

        # Standard Files API path (documented Interactions API flow)
        tmp_path = None
        uploaded = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                tf.write(raw_bytes)
                tmp_path = tf.name
            uploaded = client.files.upload(file=tmp_path, config={"mime_type": "audio/wav"})
            resp = client.interactions.create(
                model="gemini-transcribe-1",
                input=[{
                    "type": "audio",
                    "uri": uploaded.uri,
                    "mime_type": uploaded.mime_type or "audio/wav",
                }],
                generation_config=gen_cfg,
                store=False,
            )
            return self._extract_gemini_text(resp), duration
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            if uploaded is not None and getattr(uploaded, "name", None):
                def _cleanup(name):
                    try:
                        client.files.delete(name=name)
                    except Exception:
                        pass
                threading.Thread(target=_cleanup, args=(uploaded.name,), daemon=True).start()

    def _get_local_model(self):
        if self._local_model is None:
            with self._local_lock:
                if self._local_model is None:
                    from faster_whisper import WhisperModel
                    threads = max(1, (os.cpu_count() or 4) // 2)
                    self._local_model = WhisperModel(
                        "base", device="cpu", compute_type="int8", cpu_threads=threads
                    )
        return self._local_model

    def _local_transcribe(self, raw_bytes, lang, prompt):
        model = self._get_local_model()
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                tf.write(raw_bytes)
                tmp_path = tf.name
            segments_iter, info = model.transcribe(
                _wav_to_float32_16k(tmp_path),
                language=lang or "en",
                beam_size=1,
                vad_filter=False,
                initial_prompt=prompt,
            )
            segs = []
            parts = []
            for s in segments_iter:
                txt = (s.text or "").strip()
                if txt:
                    parts.append(txt)
                segs.append(_CompatObj(
                    text=txt,
                    start=float(getattr(s, "start", 0.0)),
                    end=float(getattr(s, "end", 0.0)),
                    avg_logprob=float(getattr(s, "avg_logprob", -0.2)),
                    no_speech_prob=float(getattr(s, "no_speech_prob", 0.05)),
                ))
            full_text = " ".join(parts).strip()
            duration = float(getattr(info, "duration", _wav_duration(raw_bytes)) or 1.0)
            return full_text, segs, duration
        except Exception as e:
            print(f"[STT Local Error] {type(e).__name__}: {e}")
            traceback.print_exc()
            raise
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def create(self, *args, **kwargs):
        file_arg = kwargs.get("file") if "file" in kwargs else (args[0] if args else None)
        if file_arg is None:
            raise ValueError("Missing audio file for transcription")

        fname, raw_bytes = _extract_audio_bytes(file_arg)
        try:
            open('last_heard.wav', 'wb').write(raw_bytes)
        except Exception:
            pass
        resp_fmt = kwargs.get("response_format")
        lang = kwargs.get("language") or "en"
        prompt = kwargs.get("prompt") or DEFAULT_PROMPT
        now = time.time()

        # Tier 1: Deepgram Nova-3 (Keyterm Prompting)
        if self._deepgram_key() and now >= self._cooldowns.get("deepgram", 0.0):
            try:
                res = self._transcribe_deepgram(raw_bytes, lang)
                if res is not None:
                    text, dur = res
                    return _build_result(text, dur, resp_fmt)
            except urllib.error.HTTPError as e:
                cd = 900 if e.code in (401, 402, 403, 429) else 45
                self._cooldowns["deepgram"] = time.time() + cd
                print(f"[STT] Deepgram Nova-3 HTTP {e.code} -> switching to Gemini Transcribe 1...")
            except Exception as e:
                self._cooldowns["deepgram"] = time.time() + 45
                print(f"[STT] Deepgram Nova-3 error ({type(e).__name__}: {e}) -> switching to Gemini Transcribe 1...")

        # Tier 2: Gemini Transcribe 1 (Custom Vocabulary)
        if now >= self._cooldowns.get("gemini", 0.0):
            try:
                res = self._transcribe_gemini(raw_bytes)
                if res is not None:
                    text, dur = res
                    return _build_result(text, dur, resp_fmt)
            except Exception as e:
                err = str(e).lower()
                cd = 900 if any(w in err for w in ("429", "quota", "rate", "resource_exhausted", "401", "403")) else 60
                self._cooldowns["gemini"] = time.time() + cd
                print(f"[STT] Gemini Transcribe 1 error ({type(e).__name__}: {e}) -> switching tier...")

        # Tier 3: Groq Whisper (turbo -> large-v3)
        if self._raw is not None:
            for model_name in GROQ_MODELS:
                if now < self._cooldowns.get(model_name, 0.0):
                    continue
                call_kw = dict(kwargs)
                call_kw["model"] = model_name
                call_kw["file"] = (fname, raw_bytes, "audio/wav")
                call_kw["prompt"] = prompt
                if "language" not in call_kw:
                    call_kw["language"] = lang
                try:
                    return self._raw.audio.transcriptions.create(**call_kw)
                except Exception as e:
                    err = str(e).lower()
                    if "429" in err or "rate_limit" in err or "rate limit" in err or "quota" in err:
                        self._cooldowns[model_name] = time.time() + 900
                        print(f"[STT] Groq {model_name} hit limit -> switching tier...")
                    else:
                        print(f"[STT] Groq {model_name} error ({e}) -> trying next tier...")

        # Tier 4: Unlimited offline faster-whisper
        text, segs, duration = self._local_transcribe(raw_bytes, lang, prompt)
        if resp_fmt == "text":
            return text
        return _CompatObj(
            text=text,
            language="english",
            duration=duration,
            segments=segs,
        )


class SmartWhisperClient:
    def __init__(self, raw_client):
        self._raw = raw_client
        self.audio = SimpleNamespace(transcriptions=_SmartTranscriptions(raw_client))

    def __getattr__(self, name):
        if self._raw is None:
            raise AttributeError(name)
        return getattr(self._raw, name)


def wrap_whisper_client(raw_client):
    if isinstance(raw_client, SmartWhisperClient):
        return raw_client
    return SmartWhisperClient(raw_client)
