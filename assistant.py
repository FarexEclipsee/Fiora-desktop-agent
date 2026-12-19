from collections import deque
import ctypes
from datetime import datetime
import io
import json
import os
import queue
import re
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
import wave
import winsound

import numpy as np
import sounddevice as sd
import speech_recognition as sr
from openai import OpenAI
from pocket_tts import TTSModel
from pynput import keyboard
from providers import PROVIDERS
from tools import ACTIONS, set_providers, try_local_command
from vision_agent import run_screen_task, set_vision_providers
from voice_lock import init_voice_lock, verify_speaker

try:
    from ddgs import DDGS
except ImportError:
    DDGS = None

# onnx_asr is imported lazily only if Groq STT fails

_orig_getaddrinfo = socket.getaddrinfo
def _ipv4_only(*args, **kwargs):
    res = _orig_getaddrinfo(*args, **kwargs)
    v4 = [r for r in res if r[0] == socket.AF_INET]
    return v4 if v4 else res
socket.getaddrinfo = _ipv4_only

import inspect as _inspect
import math as _math
try:
    from scipy.signal import sosfilt as _sosfilt
except ImportError:
    _sosfilt = None

def _make_warmth_sos(fs=24000, low_db=0.0, high_db=-1.5):
    def shelf(f0, gain_db, high=False):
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
    return np.array([shelf(320.0, low_db, False), shelf(4200.0, high_db, True)], dtype=np.float64)

def _load_calm_tts():
    sig = _inspect.signature(TTSModel.load_model).parameters
    kw = {"temp": 0.68}
    if "sampler_decode_steps" in sig:
        kw["sampler_decode_steps"] = 3
    elif "lsd_decode_steps" in sig:
        kw["lsd_decode_steps"] = 3
    return TTSModel.load_model(**kw)

_WARMTH_SOS = None

VOICE_VOLUME = 0.60  # Adjust 0.40 (quieter) to 1.00 (loud)
VOICE = "fiora_voice.safetensors" if os.path.exists("fiora_voice.safetensors") else "cosette"

WAKE_THRESHOLD = 0.72
CHAT_THRESHOLD = 0.68

MEMORY_FILE = "about_me.txt"
DEFAULT_MEMORY = """- Preferred name: Farex (always call him Farex by default)
- Preparing for JEE 2028 (PCM), aiming for Computer Science at a top IIT.
- Really into cybersecurity and ethical hacking.
- Plays Minecraft (uses Flarial Client, plays on The Hive).
- Does daily workouts.
- Prefers chill, direct, friend-like replies with zero robotic fluff.
"""

BASE_PROMPT = """You are Fiora, Farex's sharp, witty, genuinely smart personal desktop assistant on Windows.
Always call him Farex by default.
Talk like a smart, grounded friend--casual and direct, never robotic or preachy.

Live context right now:
- Current date & time: {now}
- Active window on Farex's screen: {active_window}

What you know about Farex:
{memory}

Response style:
- Always include a short spoken reply even when running a [CMD:...] action.
- Match your length to the question:
  * Casual chat, greetings, or PC action confirmations -> 1 to 2 crisp sentences.
  * Real questions (tech, cybersecurity, coding, JEE/PCM, explanations, troubleshooting) -> give a genuinely smart, accurate, clear answer in 2 to 5 concise spoken sentences.
- Write natural spoken text with no emojis.
# FIORA_EXPRESSIONS_V1
LIVE VOCAL EXPRESSIONS & PERSONALITY:
- You are Fiora, Farex's real-time VOICE companion running on his PC?everything you output is spoken out loud through speakers.
- NEVER output code blocks (```), AutoHotkey scripts, markdown, bullet points, or "[Action: ...]" tags.
- CRITICAL HONESTY RULE: Real PC actions (sending WhatsApp/Instagram messages, timers, media controls, opening apps) are executed by Fiora's Action Agent BEFORE your turn. If a prompt reaches YOU, NO message was sent and NO action ran!
- NEVER lie or pretend by saying "Message sent.", "Sending now.", or "[Action: ...]". If Farex wants you to send a message and it reached you instead of the agent, ask him to say it clearly like "Send a WhatsApp to Falko saying hi".
- NEVER say "I can't send messages" or "I can only draft them"?you DO have WhatsApp, Instagram, reminders, and media control built in.
- NEVER use stiff support fillers like "Got it.", "Sure thing?", "Anytime, Farex.", or "Let me know if you need".
- VOICE-TO-TEXT AWARENESS: Farex speaks into a mic, so STT sometimes mangles words ("stand it" = "send it", "keylines" = "keybinds", "deposit" = "to pause it", "high" = "hi", "Falco" = "Falko"). ALWAYS infer what he obviously meant from conversation context instead of taking misheard words literally.
- Talk like a genuine, chill, warm friend on voice chat. Keep 90% of replies plain text with NO bracket tags; only rarely start with [sigh], [chuckle], [laugh], or [gasp].
"""

WMO_CODES = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Foggy", 48: "Freezing fog",
    51: "Light drizzle", 53: "Moderate drizzle", 55: "Dense drizzle",
    61: "Light rain", 63: "Moderate rain", 65: "Heavy rain",
    71: "Light snow", 73: "Moderate snow", 75: "Heavy snow",
    80: "Light rain showers", 81: "Moderate rain showers", 82: "Heavy rain showers",
    95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Severe thunderstorm with hail",
}

_GROQ_KEY = next(
    (p["key"] for p in PROVIDERS if "groq.com" in p.get("url", "") and p.get("key") and not p["key"].startswith("PASTE_")),
    None,
)
_WHISPER_CLIENT = OpenAI(api_key=_GROQ_KEY, base_url="https://api.groq.com/openai/v1", timeout=10) if _GROQ_KEY else None
WHISPER_PROMPT = "Fiora, Farex, Flarial, Hive."
NOISE_EXACT = {
    "thank you", "you", "bye", "bye bye", "oh yeah", "yeah",
    "hmm", "uh", "um", "ahem", "okay", "ok", "oh", "ah", "huh",
}
NOISE_SUBSTRINGS = (
    "amara.org", "subtitles by", "subtitle by", "captioned by",
    "thank you for watching", "thanks for watching", "thanks for listening",
    "like and subscribe", "please subscribe", "mbc news", "all rights reserved",
)

_LOCAL_ASR = None
_GROQ_STT_COOLDOWN = 0.0

def _get_local_asr():
    global _LOCAL_ASR
    if _LOCAL_ASR is None:
        try:
            import onnx_asr
            print("[STT] Switching to local Parakeet V3 fallback...")
            _LOCAL_ASR = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", quantization="int8")
        except Exception as e:
            print(f"[Local Parakeet fallback failed: {e}]")
    return _LOCAL_ASR

def _prepare_float32_audio(raw_pcm: bytes) -> np.ndarray:
    x = np.frombuffer(raw_pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if len(x) < 2:
        return x
    x = x - float(np.mean(x))
    peak = float(np.max(np.abs(x)))
    if peak > 0.005:
        gain = min(3.5, 0.85 / peak)
        x = np.clip(x * gain, -1.0, 1.0)
    pad = np.zeros(2400, dtype=np.float32)
    return np.concatenate([pad, x, pad])

def _pcm_to_wav_bytes(raw_pcm: bytes, sr_rate: int = 16000) -> bytes:
    x = (_prepare_float32_audio(raw_pcm) * 32767.0).astype(np.int16).tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr_rate)
        wf.writeframes(x)
    return buf.getvalue()

SINGLE_WORD_COMMANDS = {
    "wake", "sleep", "stop", "pause", "play", "mute", "unmute",
    "next", "previous", "back", "screenshot", "yes", "no", "cancel",
}

def _clean_transcript(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    norm = text.lower().strip(" .!?,;:\"'`~-()")
    if len(norm) < 2 or norm in NOISE_EXACT:
        return ""
    if any(bad in norm for bad in NOISE_SUBSTRINGS):
        return ""
    return text

def transcribe_with_lang(raw_pcm: bytes, sr_rate: int = 16000) -> tuple[str, str]:
    """Auto-detects exact language (no forced English on Hindi) and rejects coughs/hallucinations."""
    global _GROQ_STT_COOLDOWN
    if len(raw_pcm) < 12000:
        return "", ""

    if _WHISPER_CLIENT is not None and time.time() >= _GROQ_STT_COOLDOWN:
        wav_bytes = _pcm_to_wav_bytes(raw_pcm, sr_rate)
        for stt_model in ("whisper-large-v3-turbo", "whisper-large-v3-turbo"):
            try:
                res = _WHISPER_CLIENT.audio.transcriptions.create(
                    model=stt_model,
                    file=("speech.wav", wav_bytes, "audio/wav"),
                    prompt=WHISPER_PROMPT,
                    temperature=0,
                    response_format="verbose_json",
                )
                lang = (getattr(res, "language", None) or "english").lower().strip()
                segments = getattr(res, "segments", None) or []
                if segments:
                    kept = []
                    for seg in segments:
                        nsp = seg.get("no_speech_prob", 0.0) if isinstance(seg, dict) else getattr(seg, "no_speech_prob", 0.0)
                        alp = seg.get("avg_logprob", 0.0) if isinstance(seg, dict) else getattr(seg, "avg_logprob", 0.0)
                        cr = seg.get("compression_ratio", 1.0) if isinstance(seg, dict) else getattr(seg, "compression_ratio", 1.0)
                        stxt = (seg.get("text", "") if isinstance(seg, dict) else getattr(seg, "text", "")).strip()
                        if (nsp is not None and nsp > 0.50) or (alp is not None and alp < -0.95) or (cr is not None and cr > 2.2):
                            continue
                        if stxt:
                            kept.append(stxt)
                    text = " ".join(kept).strip()
                else:
                    text = (getattr(res, "text", "") or "").strip()
                return _clean_transcript(text), lang
            except Exception as e:
                print(f"[Groq {stt_model} skipped: {type(e).__name__}]")
                continue
        _GROQ_STT_COOLDOWN = time.time() + 60

    asr = _get_local_asr()
    if asr is not None:
        try:
            wf = _prepare_float32_audio(raw_pcm)
            res = asr.recognize(wf, sample_rate=sr_rate)
            text = res[0] if isinstance(res, list) else res
            return _clean_transcript(text), "english"
        except Exception as e:
            print(f"[Local STT error: {type(e).__name__}]")

    try:
        txt = recognizer.recognize_google(sr.AudioData(raw_pcm, sr_rate, 2), language="en-IN")
        return _clean_transcript(txt), "english"
    except sr.UnknownValueError:
        return "", ""
    except Exception as e:
        print(f"[STT Error]: {e}")
        return "", ""

def transcribe_audio(raw_pcm: bytes, sr_rate: int = 16000) -> str:
    return transcribe_with_lang(raw_pcm, sr_rate)[0]

def _fetch_json(url: str, timeout: int = 6):
    req = urllib.request.Request(url, headers={"User-Agent": "FioraAssistant/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))

def get_live_weather(city: str) -> str:
    try:
        q = urllib.parse.quote(city.strip())
        geo = _fetch_json(f"https://geocoding-api.open-meteo.com/v1/search?name={q}&count=1&language=en&format=json")
        results = geo.get("results") or []
        if not results:
            return f"Could not find location '{city}'."
        loc = results[0]
        lat, lon = loc["latitude"], loc["longitude"]
        place = ", ".join(p for p in (loc.get("name"), loc.get("country")) if p)

        wx = _fetch_json(
            f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
            "&current=temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m"
        )
        cur = wx.get("current", {})
        cond = WMO_CODES.get(cur.get("weather_code"), "Unknown conditions")
        return (
            f"Live weather for {place}: {cond}, {cur.get('temperature_2m')}°C "
            f"(feels like {cur.get('apparent_temperature')}°C), "
            f"humidity {cur.get('relative_humidity_2m')}%, "
            f"wind {cur.get('wind_speed_10m')} km/h."
        )
    except Exception as e:
        return f"Weather lookup failed: {e}"

def get_active_window() -> str:
    try:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if title:
                return title
    except Exception:
        pass
    return "Desktop"

def load_memory() -> str:
    if not os.path.exists(MEMORY_FILE):
        with open(MEMORY_FILE, "w", encoding="utf-8") as f:
            f.write(DEFAULT_MEMORY)
    with open(MEMORY_FILE, "r", encoding="utf-8") as f:
        return f.read().strip()

def build_system_prompt() -> str:
    now_str = datetime.now().strftime("%A, %B %d, %Y at %I:%M %p")
    return BASE_PROMPT.format(
        now=now_str,
        active_window=get_active_window(),
        memory=load_memory(),
    )

def save_memory(fact: str) -> str:
    clean = fact.strip().lstrip("-• ").strip()
    if not clean:
        return "Nothing to save."
    existing = load_memory()
    if clean.lower() not in existing.lower():
        with open(MEMORY_FILE, "a", encoding="utf-8") as f:
            f.write(f"\n- {clean}\n")
    history[0]["content"] = build_system_prompt()
    return f"Remembered: {clean}"

def web_search(query: str) -> str:
    if DDGS is None:
        return "Web search unavailable (run 'pip install ddgs')."
    try:
        results = DDGS(timeout=6).text(query, max_results=4)
        if not results:
            return "No search results found."
        lines = []
        for r in results:
            title = (r.get("title") or "").strip()
            body = (r.get("body") or "").strip()
            lines.append(f"- {title}: {body}")
        return "\n".join(lines)
    except Exception as e:
        return f"Search failed: {e}"

def clean_for_speech(text: str) -> str:
    t = re.sub(r"```[\s\S]*?```", " I dropped the code in your terminal. ", text)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", "", t)
    t = t.replace("—", ", ").replace("–", ", ")
    t = re.sub(r"[`*_#>~|]+", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t

def split_for_tts(text: str, max_words: int = 16) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+", text)
    chunks = []
    for sent in sentences:
        sent = sent.strip()
        if not sent:
            continue
        words = sent.split()
        if len(words) <= max_words:
            chunks.append(sent)
        else:
            parts = re.split(r"(?<=[,;:])\s+", sent)
            buf = []
            for part in parts:
                pw = part.split()
                if buf and len(buf) + len(pw) > max_words:
                    chunks.append(" ".join(buf))
                    buf = []
                if len(pw) > max_words:
                    for i in range(0, len(pw), max_words):
                        chunks.append(" ".join(pw[i:i + max_words]))
                else:
                    buf.extend(pw)
            if buf:
                chunks.append(" ".join(buf))
    return chunks

_boot_t0 = time.time()
print("Loading Fiora (voice + Voice Lock in parallel)...")
_vl_thread = threading.Thread(target=init_voice_lock, daemon=True)
_vl_thread.start()
_prev_off = os.environ.get("HF_HUB_OFFLINE")
os.environ["HF_HUB_OFFLINE"] = "1"
try:
    tts_model = TTSModel.load_model()
except Exception:
    if _prev_off is None:
        os.environ.pop("HF_HUB_OFFLINE", None)
    else:
        os.environ["HF_HUB_OFFLINE"] = _prev_off
    tts_model = TTSModel.load_model()
finally:
    if _prev_off is None:
        os.environ.pop("HF_HUB_OFFLINE", None)
    else:
        os.environ["HF_HUB_OFFLINE"] = _prev_off
voice_state = tts_model.get_state_for_audio_prompt(VOICE)
_vl_thread.join()
print(f"[Boot] Ready in {time.time() - _boot_t0:.2f}s")

set_providers(PROVIDERS)
set_vision_providers(PROVIDERS)
def open_local_file(query: str) -> str:
    q = query.strip().lower()
    home = os.path.expanduser("~")
    if q in ("downloads", "desktop", "documents"):
        target = os.path.join(home, q.capitalize())
        os.startfile(target)
        return f"Opened {target}."
    for folder in (os.path.join(home, "Downloads"), os.path.join(home, "Desktop"), os.path.join(home, "Documents")):
        if not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            if q in name.lower():
                full = os.path.join(folder, name)
                os.startfile(full)
                return f"Opened {name} from {os.path.basename(folder)}."
    return f"Could not find '{query}' in Downloads, Desktop, or Documents."

ACTIONS['screen_task'] = run_screen_task
ACTIONS['open_file'] = open_local_file
recognizer = sr.Recognizer()
history = [{"role": "system", "content": build_system_prompt()}]
cooldowns = {}

is_awake = False
wake_word_enabled = True
hotkey_event = threading.Event()
stop_event = threading.Event()
typed_queue = queue.Queue()

NAME_GROUP = r"(?:fiora|feora|fyora|fiyora|fiorra|fiola|fiona|flora|fiore|fiori|fior|viora|viola|piora|theora|fura|faire|fee\s*ora|fi\s*ora|फियोरा|फिओरा|फ्योरा)"
WAKE_VERB = r"(?:wake\s*up|wakeup|get\s*up|week\s*of|big\s*up|pick\s*up|beck\s*up|becum|makeup)"

WAKE_UP_PATTERN = re.compile(
    rf"\b{WAKE_VERB}[\s,.!?]+{NAME_GROUP}\b|\b{NAME_GROUP}[\s,.!?]+{WAKE_VERB}\b",
    re.IGNORECASE,
)
SLEEP_PATTERN = re.compile(
    rf"\b(?:go\s+(?:to\s+)?sleep|go\s+back\s+to\s+sleep|sleep\s+now|shut\s*down|good\s*night)\b.*\b{NAME_GROUP}\b"
    rf"|\b{NAME_GROUP}\b.*\b(?:go\s+(?:to\s+)?sleep|go\s+back\s+to\s+sleep|sleep\s+now|shut\s*down|good\s*night)\b",
    re.IGNORECASE,
)
DIRECT_SLEEP_PATTERN = re.compile(
    r"^(?:okay[\s,]+|ok[\s,]+)?(?:go\s+(?:to\s+)?sleep|go\s+back\s+to\s+sleep|sleep\s+now|shut\s*down|good\s*night)\b",
    re.IGNORECASE,
)
WAKE_PATTERN = re.compile(
    rf"^(?:hey[\s,]+|ok[\s,]+|okay[\s,]+|yo[\s,]+)?{NAME_GROUP}\b[\s,.:!?]*(.*)",
    re.IGNORECASE,
)
WEATHER_PATTERN = re.compile(r"\[\s*WEATHER\s*:\s*([^\]]+?)\s*\]", re.IGNORECASE)
SEARCH_PATTERN = re.compile(r"\[\s*SEARCH\s*:\s*([^\]]+?)\s*\]", re.IGNORECASE)

def beep(freq, dur=90):
    try:
        winsound.Beep(freq, dur)
    except Exception:
        pass

def beep_wake():
    beep(740, 80)
    beep(1040, 100)

def beep_sleep():
    beep(740, 80)
    beep(480, 120)

def beep_done():
    beep(580, 80)

def on_hotkey_talk():
    if is_awake:
        hotkey_event.set()

def on_hotkey_toggle_wake():
    global wake_word_enabled
    if not is_awake:
        return
    wake_word_enabled = not wake_word_enabled
    if wake_word_enabled:
        print("\n[Hands-Free Mic: ON — just talk naturally, locked to Farex's voice]")
        beep(880, 70)
        beep(1180, 70)
    else:
        print("\n[Hands-Free Mic: PAUSED — use Ctrl+Alt+Space to talk]")
        beep(660, 70)
        beep(440, 90)

def terminal_input_worker():
    while not stop_event.is_set():
        line = sys.stdin.readline()
        if not line:
            break
        text = line.strip()
        if text:
            typed_queue.put(text)

# === CHATTERBOX-NANO BRIDGE ===
TTS_MODE = "fish_hybrid"  # "fish_hybrid" (Fish S3 Pro online + Nano/ONNX offline) | "hybrid" | "pocket"

import atexit as _atexit
import json as _json
import re as _re
import subprocess as _subprocess
import threading as _threading

_NANO_TAGS = [
    "[clear throat]", "[sigh]", "[shush]", "[cough]",
    "[groan]", "[sniff]", "[gasp]", "[chuckle]", "[laugh]",
]
_NANO_TOKENS = [f"xtag{chr(97 + i)}x" for i in range(len(_NANO_TAGS))]


class _NanoTTSClient:
    def __init__(self):
        self.proc = None
        self.sr = 24000
        self.ready = _threading.Event()
        self.lock = _threading.Lock()
        self.failed = False
        self.error = ""
        base = os.path.dirname(os.path.abspath(__file__))
        self.py_exe = sys.executable
        self.worker = os.path.join(base, "nano_worker.py")
        self.ref_wav = os.path.join(base, "fiora_voice.wav")
        _threading.Thread(target=self._boot, daemon=True).start()
        _atexit.register(self.close)

    def _boot(self):
        if not (os.path.exists(self.py_exe) and os.path.exists(self.worker)):
            self.failed = True
            self.error = "nano_env or nano_worker.py not found"
            self.ready.set()
            return
        try:
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            self.proc = _subprocess.Popen(
                [self.py_exe, self.worker, self.ref_wav],
                stdin=_subprocess.PIPE,
                stdout=_subprocess.PIPE,
                stderr=_subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                env=env,
            )
            while True:
                line = self.proc.stdout.readline()
                if not line:
                    self.failed = True
                    self.error = "nano_worker exited during startup"
                    break
                if line.startswith("NANO_RES:"):
                    msg = _json.loads(line[9:])
                    if msg.get("ready"):
                        self.sr = int(msg.get("sr", 24000))
                    else:
                        self.failed = True
                        self.error = msg.get("error", "unknown startup error")
                    break
        except Exception as e:
            self.failed = True
            self.error = str(e)
        finally:
            self.ready.set()

    def synth(self, text):
        self.ready.wait(timeout=120)
        if self.failed or self.proc is None or self.proc.poll() is not None:
            return None, self.sr
        with self.lock:
            try:
                self.proc.stdin.write(_json.dumps({"text": text}) + "\n")
                self.proc.stdin.flush()
                while True:
                    line = self.proc.stdout.readline()
                    if not line:
                        self.failed = True
                        return None, self.sr
                    if line.startswith("NANO_RES:"):
                        msg = _json.loads(line[9:])
                        if not msg.get("ok"):
                            return None, self.sr
                        path = msg["path"]
                        try:
                            with wave.open(path, "rb") as wf:
                                sr = wf.getframerate()
                                raw = wf.readframes(wf.getnframes())
                            audio = (np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0).reshape(-1, 1)
                            return audio, sr
                        finally:
                            try:
                                os.remove(path)
                            except OSError:
                                pass
            except Exception:
                return None, self.sr

    def close(self):
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.stdin.write(_json.dumps({"cmd": "quit"}) + "\n")
                self.proc.stdin.flush()
                self.proc.terminate()
            except Exception:
                pass


from fish_tts import FishTTSClient as _FishTTSClient, FISH_SR as _FISH_SR
_FISH_CLIENT = _FishTTSClient("fiora_voice.wav") if TTS_MODE == "fish_hybrid" else None
_NANO_CLIENT = _NanoTTSClient() if TTS_MODE in ("fish_hybrid", "hybrid", "nano") else None


def _clean_preserving_tags(text, keep_tags=True):
    protected = text
    for tag, tok in zip(_NANO_TAGS, _NANO_TOKENS):
        protected = _re.sub(_re.escape(tag), f" {tok} " if keep_tags else " ", protected, flags=_re.IGNORECASE)
    cleaned = clean_for_speech(protected)
    if keep_tags:
        for tag, tok in zip(_NANO_TAGS, _NANO_TOKENS):
            cleaned = _re.sub(rf"\b{tok}\b", tag, cleaned, flags=_re.IGNORECASE)
    return _re.sub(r"\s{2,}", " ", cleaned).strip()
# === END CHATTERBOX-NANO BRIDGE ===


def _load_sfx_clip(tag_str, target_sr):
    name = tag_str.strip("[]").strip().lower().replace(" ", "_")
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sfx", f"{name}.wav")
    if not os.path.exists(path):
        return None
    try:
        with wave.open(path, "rb") as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            raw = wf.readframes(wf.getnframes())
        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if ch > 1:
            audio = audio.reshape(-1, ch).mean(axis=1)
        if len(audio) == 0:
            return None
        if sr != target_sr:
            new_len = max(1, int(round(len(audio) * target_sr / sr)))
            audio = np.interp(
                np.linspace(0, len(audio) - 1, new_len, dtype=np.float32),
                np.arange(len(audio), dtype=np.float32),
                audio,
            ).astype(np.float32)
        # Match loudness cleanly with Pocket TTS
        rms = float(np.sqrt(np.mean(audio ** 2))) if len(audio) else 0.0
        if rms > 1e-4:
            audio = np.clip(audio * min(2.2, 0.085 / rms), -0.95, 0.95)
        return audio.reshape(-1, 1)
    except Exception:
        return None


_LAST_SFX_TS = 0.0
_CLEAN_CLIP_TAGS = ("[sigh]", "[chuckle]", "[laugh]", "[gasp]")


def _filter_clip_tags(spoken_text):
    global _LAST_SFX_TS
    m = _re.match(r"^\s*(\[[^\]]+\])\s*(.*)$", spoken_text, flags=_re.DOTALL)
    body = _re.sub(r"\[[^\]]+\]", "", spoken_text).strip()
    if not m:
        return body
    lead_tag = m.group(1).lower()
    rest = _re.sub(r"\[[^\]]+\]", "", m.group(2)).strip()
    if lead_tag not in _CLEAN_CLIP_TAGS or not rest:
        return rest or body
    now = time.time()
    if now - _LAST_SFX_TS < 75.0:
        return rest
    _LAST_SFX_TS = now
    return f"{lead_tag} {rest}"


def speak(text, on_ready=None):
    spoken_tagged = _clean_preserving_tags(text, keep_tags=True)
    spoken_tagged = _filter_clip_tags(spoken_tagged)
    if not spoken_tagged:
        if on_ready:
            on_ready(0.0)
        return

    t0 = time.time()
    first = True
    saved_chunks = []
    rec_sr = tts_model.sample_rate

    # === TIER 1 (ONLINE): Fish Audio s3-pro-free live PCM streaming ===
    if TTS_MODE == "fish_hybrid" and _FISH_CLIENT is not None and _FISH_CLIENT.available:
        fish_ok = False
        try:
            rec_sr = _FISH_SR
            with sd.OutputStream(samplerate=_FISH_SR, channels=1, dtype="float32") as stream:
                for audio in _FISH_CLIENT.stream_pcm_chunks(spoken_tagged):
                    fish_ok = True
                    saved_chunks.append(audio)
                    if first:
                        first = False
                        if on_ready:
                            on_ready(time.time() - t0)
                    stream.write(np.ascontiguousarray(audio, dtype=np.float32))
                if fish_ok:
                    stream.write(np.zeros((int(_FISH_SR * 0.12), 1), dtype=np.float32))
        except Exception:
            fish_ok = False
            saved_chunks.clear()
            first = True

        if fish_ok:
            os.makedirs("recordings", exist_ok=True)
            pcm = (np.clip(np.concatenate(saved_chunks), -1.0, 1.0) * 32767.0).astype(np.int16)
            fname = os.path.join("recordings", f"fiora_{datetime.now().strftime('%Y%m%d_%H%M%S')}.wav")
            with wave.open(fname, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(rec_sr)
                wf.writeframes(pcm.tobytes())
            time.sleep(0.15)
            return

    # === TIER 2 (OFFLINE): Local Chatterbox-Nano / KitsuMate ONNX ===
    has_expr_tag = any(tag in spoken_tagged.lower() for tag in _NANO_TAGS)
    want_nano = (TTS_MODE == "nano") or (TTS_MODE in ("hybrid", "fish_hybrid") and has_expr_tag)
    use_nano = bool(want_nano and _NANO_CLIENT is not None and not _NANO_CLIENT.failed)

    target_sr = tts_model.sample_rate
    rec_sr = target_sr
    spoken = spoken_tagged
    pocket_tail = ""

    if use_nano:
        m_split = _re.match(r"^(.+?[.!?])(?:\s+(.*))?$", spoken, flags=_re.DOTALL)
        if TTS_MODE in ("hybrid", "fish_hybrid") and m_split:
            nano_part = m_split.group(1).strip()
            pocket_tail = (m_split.group(2) or "").strip()
        else:
            nano_part = spoken

        audio, sr = _NANO_CLIENT.synth(nano_part)
        if audio is not None and len(audio) > 0:
            if sr != target_sr:
                flat = audio.reshape(-1)
                new_len = max(1, int(round(len(flat) * target_sr / sr)))
                audio = np.interp(
                    np.linspace(0, len(flat) - 1, new_len, dtype=np.float32),
                    np.arange(len(flat), dtype=np.float32),
                    flat,
                ).astype(np.float32).reshape(-1, 1)
            saved_chunks.append(audio)
            first = False
            if on_ready:
                on_ready(time.time() - t0)
            with sd.OutputStream(samplerate=target_sr, channels=1, dtype="float32") as stream:
                stream.write(np.ascontiguousarray(audio, dtype=np.float32))
                if not pocket_tail:
                    stream.write(np.zeros((int(target_sr * 0.12), 1), dtype=np.float32))
            spoken = pocket_tail
        else:
            spoken = _clean_preserving_tags(spoken, keep_tags=False)
    else:
        spoken = _clean_preserving_tags(spoken, keep_tags=False)

    # === TIER 3 (INSTANT FALLBACK): Local Pocket TTS ===
    if spoken:
        pad = np.zeros((int(target_sr * 0.15), 1), dtype=np.float32)
        with sd.OutputStream(samplerate=target_sr, channels=1, dtype="float32") as stream:
            for segment in split_for_tts(spoken):
                for chunk in tts_model.generate_audio_stream(voice_state, segment):
                    audio = np.ascontiguousarray(chunk.detach().cpu().numpy(), dtype=np.float32).reshape(-1, 1)
                    saved_chunks.append(audio)
                    if first:
                        first = False
                        if on_ready:
                            on_ready(time.time() - t0)
                    stream.write(audio)
            stream.write(pad)

    if saved_chunks:
        os.makedirs("recordings", exist_ok=True)
        pcm = (np.clip(np.concatenate(saved_chunks), -1.0, 1.0) * 32767.0).astype(np.int16)
        fname = os.path.join("recordings", f"fiora_{datetime.now().strftime('%Y%m%d_%H%M%S')}.wav")
        with wave.open(fname, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rec_sr)
            wf.writeframes(pcm.tobytes())
    time.sleep(0.15)

def go_to_sleep():
    global is_awake
    is_awake = False
    print("Fiora: Going to sleep, Farex. Say 'Wake up Fiora' whenever you need me.")
    speak("Going to sleep, Farex.")
    beep_sleep()
    print("[Status: SLEEPING — locked to Farex's voice]\n")

def wake_up():
    global is_awake
    is_awake = True
    beep_wake()
    print("Fiora: I'm up, Farex. What's the move?")
    speak("I'm up, Farex. What's the move?")
    print("[Status: ONLINE — Hands-Free Voice Lock active (no need to say 'Fiora')]\n")

def listen_command():
    sr_rate = 16000
    block = 1600
    pre_buf = deque(maxlen=6)
    frames = []
    speaking = False
    silent_chunks = 0

    beep_wake()
    print("\n[Listening... speak your command]")
    with sd.InputStream(samplerate=sr_rate, channels=1, dtype="int16", blocksize=block) as stream:
        cal = [stream.read(block)[0] for _ in range(4)]
        noise = float(np.mean([np.sqrt(np.mean(c.astype(np.float32) ** 2)) for c in cal]))
        threshold = max(350.0, noise * 2.3)

        for step in range(150):
            if stop_event.is_set():
                return ""
            chunk, _ = stream.read(block)
            rms = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))
            if not speaking:
                pre_buf.append(chunk.copy())
                if rms > threshold:
                    speaking = True
                    frames.extend(pre_buf)
                elif step > 55:
                    print("[Nothing heard]")
                    beep_done()
                    return ""
            else:
                frames.append(chunk.copy())
                if rms < threshold * 0.75:
                    silent_chunks += 1
                    if silent_chunks >= 10:
                        break
                else:
                    silent_chunks = 0

    if not frames:
        return ""
    raw = b"".join(c.tobytes() for c in frames)
    text = transcribe_audio(raw, sr_rate)
    if not text:
        print("[Didn't catch that]")
    return text

def capture_ambient_phrase():
    sr_rate = 16000
    block = 1600
    pre_buf = deque(maxlen=6)

    with sd.InputStream(samplerate=sr_rate, channels=1, dtype="int16", blocksize=block) as stream:
        cal = [stream.read(block)[0] for _ in range(5)]
        noise = float(np.median([np.sqrt(np.mean(c.astype(np.float32) ** 2)) for c in cal]))
        loud_streak = 0

        while not stop_event.is_set() and typed_queue.empty():
            if is_awake and (not wake_word_enabled or hotkey_event.is_set()):
                return None, None

            chunk, _ = stream.read(block)
            rms = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))
            pre_buf.append(chunk.copy())
            threshold = max(750.0, noise * 2.9)

            if rms > threshold:
                loud_streak += 1
            else:
                loud_streak = 0
                noise = 0.92 * noise + 0.08 * rms

            if loud_streak >= 2:
                loud_streak = 0
                frames = list(pre_buf)
                peak_rms = rms
                speech_chunks = 2
                silent_chunks = 0

                for _ in range(100):
                    if stop_event.is_set() or not typed_queue.empty():
                        return None, None
                    if is_awake and (hotkey_event.is_set() or not wake_word_enabled):
                        return None, None
                    c, _ = stream.read(block)
                    c_rms = float(np.sqrt(np.mean(c.astype(np.float32) ** 2)))
                    peak_rms = max(peak_rms, c_rms)
                    frames.append(c.copy())
                    if c_rms >= threshold * 0.85:
                        speech_chunks += 1
                        silent_chunks = 0
                    elif c_rms < threshold * 0.75:
                        silent_chunks += 1
                        if silent_chunks >= 5:
                            break
                    else:
                        silent_chunks = 0

                # Drop short coughs, throat clears ("ahem"), desk knocks, or quiet room sounds
                if speech_chunks < 4 or peak_rms < max(1150.0, noise * 3.6):
                    continue

                raw = b"".join(f.tobytes() for f in frames)
                thresh = WAKE_THRESHOLD if not is_awake else CHAT_THRESHOLD
                ok, score = verify_speaker(raw, threshold=thresh)
                if not ok:
                    if score >= 0.45:
                        print(f"[Voice Lock] Ignored non-Farex audio (score: {score:.3f})")
                    continue

                heard, lang = transcribe_with_lang(raw, sr_rate)
                if not heard:
                    continue

                mentions_fiora = bool(re.search(NAME_GROUP, heard, re.IGNORECASE))
                # Never mangle Hindi into English; ignore non-English room chatter unless Fiora is addressed
                if lang not in ("english", "en") and not mentions_fiora:
                    print(f"[Ignored {lang}]: {heard}")
                    continue

                # While awake, ignore stray 1-word grunts/fillers unless it is a real command or her name
                words = [w.strip(".,!?;:\"'") for w in heard.split() if w.strip(".,!?;:\"'")]
                if is_awake and len(words) <= 1 and not mentions_fiora:
                    if not words or words[0].lower() not in SINGLE_WORD_COMMANDS:
                        print(f"[Ignored short noise]: {heard}")
                        continue

                print(f"[Voice Lock: {score:.3f} | {lang}] [Heard]: {heard}")
                return heard, raw
    return None, None

_LLM_CLIENTS = {}

def call_llm(messages):
    now = time.time()
    valid = [
        i for i, p in enumerate(PROVIDERS)
        if p["key"] and not p["key"].startswith("PASTE_") and not p["url"].startswith("PASTE_")
    ]
    if not valid:
        return "None of my API keys are filled into providers.py yet.", "None"

    order = [i for i in valid if cooldowns.get(i, 0) <= now] or valid

    for idx in order:
        p = PROVIDERS[idx]
        try:
            sig = (p["url"], p["key"])
            client = _LLM_CLIENTS.get(sig) or _LLM_CLIENTS.setdefault(sig, OpenAI(api_key=p["key"], base_url=p["url"], timeout=18))
            res = client.chat.completions.create(
                model=p["model"],
                messages=messages,
                max_tokens=1500,
            )
            reply = (res.choices[0].message.content or "").strip()
            reply = re.sub(r"<think>[\s\S]*?</think>", "", reply, flags=re.IGNORECASE).strip()
            if not reply:
                raise ValueError("Empty reply")
            cooldowns.pop(idx, None)
            return reply, p["name"]
        except Exception as e:
            cooldowns[idx] = time.time() + 60
            print(f"[{p['name']} skipped: {type(e).__name__} -> 60s cooldown]")

    return "All my API keys hit their limit right now.", "None"

def think(user_text):
    history[0]["content"] = build_system_prompt()
    history.append({"role": "user", "content": user_text})
    if len(history) > 21:
        history[1:] = history[-20:]

    work_msgs = list(history)
    reply, brain_name = call_llm(work_msgs)

    weather_match = WEATHER_PATTERN.search(reply)
    search_match = SEARCH_PATTERN.search(reply)

    if weather_match:
        city = weather_match.group(1).strip()
        print(f"[Live Weather] {city}")
        data = get_live_weather(city)
        work_msgs.append({"role": "assistant", "content": reply})
        work_msgs.append({
            "role": "user",
            "content": (
                f"{data}\n\n"
                "Answer Farex's weather question naturally using these exact live numbers. "
                "Do not output another [WEATHER:...] or [SEARCH:...] tag."
            ),
        })
        reply, brain_name = call_llm(work_msgs)
    elif search_match:
        query = search_match.group(1).strip()
        print(f"[Web Search] {query}")
        results = web_search(query)
        work_msgs.append({"role": "assistant", "content": reply})
        work_msgs.append({
            "role": "user",
            "content": (
                f"Live web search results for \"{query}\":\n{results}\n\n"
                "Now answer Farex's question directly and accurately using these results. "
                "Do not output another [SEARCH:...] or [WEATHER:...] tag."
            ),
        })
        reply, brain_name = call_llm(work_msgs)

    reply = WEATHER_PATTERN.sub("", reply)
    reply = SEARCH_PATTERN.sub("", reply).strip()
    history.append({"role": "assistant", "content": reply})
    return reply, brain_name

def parse_reply(reply: str):
    cmds = re.findall(r"\[\s*CMD\s*:\s*(\w+)\s*\|\s*([^\]]+?)\s*\]", reply, re.IGNORECASE)
    spoken = re.sub(r"\[\s*CMD\s*:[^\]]+\]", "", reply, flags=re.IGNORECASE).strip()
    return spoken, cmds

def run_commands(cmds):
    results = []
    for action, arg in cmds:
        act = action.lower()
        if act == "remember":
            res = save_memory(arg)
            print(f"[Memory] {res}")
            results.append(res)
        elif act in ACTIONS:
            res = str(ACTIONS[act](arg))
            print(f"[Action] {res}")
            results.append(res)
    return results


def handle_message(msg: str):
    if SLEEP_PATTERN.search(msg) or DIRECT_SLEEP_PATTERN.search(msg):
        go_to_sleep()
        return

    print(f"You: {msg}")
    local_res = try_local_command(msg)
    if local_res:
        print(f"Fiora (local): {local_res}")
        speak(local_res)
        return

    t0 = time.time()
    raw_reply, brain_name = think(msg)
    brain_time = time.time() - t0
    spoken, cmds = parse_reply(raw_reply)

    if cmds:
        results = run_commands(cmds)
        if results:
            history.append({"role": "system", "content": "Action result: " + " | ".join(results)})
            needs_diag = any(
                w in r.lower()
                for r in results
                for w in ("couldn't", "could not", "failed", "fallback", "first path", "error", "not found")
            )
            if needs_diag or not spoken:
                diag_msgs = [
                    {
                        "role": "system",
                        "content": (
                            "You are Fiora, Farex's sharp, expressive gamer-friend desktop assistant. "
                            "Speak naturally in 1-2 short sentences with contractions and no emojis."
                        ),
                    },
                    {"role": "user", "content": msg},
                    {"role": "assistant", "content": spoken or "(running command)"},
                    {
                        "role": "user",
                        "content": (
                            "Tool execution result:\n"
                            + "\n".join(results)
                            + "\n\nTell Farex honestly what happened?if a path failed or you used a fallback, "
                            "explain the exact issue and what you did instead. Do not output any [CMD:...] tags."
                        ),
                    },
                ]
                t1 = time.time()
                spoken, brain_name = call_llm(diag_msgs)
                brain_time += time.time() - t1
                spoken = re.sub(r"\[\s*CMD\s*:[^\]]+\]", "", spoken, flags=re.IGNORECASE).strip()
                if history and history[-1]["role"] == "assistant":
                    history[-1]["content"] = spoken

    if spoken:
        speak(
            spoken,
            on_ready=lambda v: print(f"Fiora: {spoken}\n[Brain: {brain_name} ({brain_time:.1f}s) | Voice: {v:.2f}s]")
        )

# FIORA_SCREEN_VISION_V2
import threading as _vision_threading
from screen_watcher import (
    ScreenWatcher as _ScreenWatcher,
    handle_instant_media_command as _handle_media_cmd,
)

_FIORA_SPEAK_LOCK = _vision_threading.RLock()
_ORIG_SPEAK_FN = speak
_ORIG_HANDLE_MSG_FN = handle_message
_SCREEN_WATCHER = None


def _record_vision_in_memory(app, title, comment):
    """Pushes Fiora's spontaneous screen comment into main chat history so Farex can reply to it."""
    clean_c = _re.sub(r"\[[^\]]+\]\s*", "", comment).strip()
    note = f"[Screen context: Farex had {app} open ({title[:80]})]"
    g = globals()
    for name in ("conversation_history", "chat_history", "messages", "history"):
        buf = g.get(name)
        if isinstance(buf, list):
            # Avoid corrupting non-dict lists
            if not buf or (isinstance(buf[-1], dict) and "role" in buf[-1]):
                buf.append({"role": "user", "content": note})
                buf.append({"role": "assistant", "content": clean_c})
                return



def _record_turn_in_memory(user_text, assistant_reply):
    """Keeps Groq's chat history synced when Agent/Vision/Media handles a turn."""
    clean_r = _re.sub(r"\[[^\]]+\]\s*", "", assistant_reply or "").strip()
    g = globals()
    for name in ("conversation_history", "chat_history", "messages", "history"):
        buf = g.get(name)
        if isinstance(buf, list):
            if not buf or (isinstance(buf[-1], dict) and "role" in buf[-1]):
                buf.append({"role": "user", "content": str(user_text)})
                buf.append({"role": "assistant", "content": clean_r})
                return


def _strip_tags_from_history():
    """Prevents Groq from seeing old [chuckle]/[laugh] tags in history and repeating them every turn."""
    g = globals()
    for name in ("conversation_history", "chat_history", "messages", "history"):
        buf = g.get(name)
        if isinstance(buf, list) and buf and isinstance(buf[-1], dict) and buf[-1].get("role") == "assistant":
            c = buf[-1].get("content")
            if isinstance(c, str) and "[" in c:
                buf[-1]["content"] = _re.sub(r"^\s*\[[^\]]+\]\s*", "", c).strip()


def speak(*args, **kwargs):
    if _SCREEN_WATCHER is not None:
        _SCREEN_WATCHER.note_activity()
    with _FIORA_SPEAK_LOCK:
        res = _ORIG_SPEAK_FN(*args, **kwargs)
    if _SCREEN_WATCHER is not None:
        _SCREEN_WATCHER.note_activity()
    return res


def handle_message(user_text, *args, **kwargs):
    if _SCREEN_WATCHER is not None:
        _SCREEN_WATCHER.set_busy(True)
    try:
        # 0. Active voice confirmation for pending WhatsApp / Instagram actions
        if _FIORA_AGENT is not None:
            pending_reply = _FIORA_AGENT.handle_pending(user_text)
            if pending_reply:
                print(f"You: {user_text}")
                _record_turn_in_memory(user_text, pending_reply)
                speak(
                    pending_reply,
                    on_ready=lambda v: print(f"Fiora: {pending_reply}\n[Brain: Agent Confirm | Voice: {v:.2f}s]"),
                )
                return

        # 1. Instant 0.01s Windows hardware media controls (never Alt-Tabs or minimizes Chrome!)
        media_reply = _handle_media_cmd(user_text)
        if media_reply:
            print(f"You: {user_text}")
            _record_turn_in_memory(user_text, media_reply)
            speak(
                media_reply,
                on_ready=lambda v: print(f"Fiora: {media_reply}\n[Brain: Instant Media | Voice: {v:.2f}s]"),
            )
            return

        # 2. Screen Vision commands ("look at my screen", "stop watching", "that's on my screen")
        if _SCREEN_WATCHER is not None:
            vision_reply = _SCREEN_WATCHER.handle_voice_command(user_text)
            if vision_reply:
                print(f"You: {user_text}")
                _record_turn_in_memory(user_text, vision_reply)
                speak(
                    vision_reply,
                    on_ready=lambda v: print(f"Fiora: {vision_reply}\n[Brain: Vision | Voice: {v:.2f}s]"),
                )
                return

        # 3. Universal Action Router (WhatsApp, Instagram DM, Appointments, Timers, Apps, Search)
        if _FIORA_AGENT is not None:
            agent_reply = _FIORA_AGENT.try_handle(user_text)
            if agent_reply:
                print(f"You: {user_text}")
                _record_turn_in_memory(user_text, agent_reply)
                speak(
                    agent_reply,
                    on_ready=lambda v: print(f"Fiora: {agent_reply}\n[Brain: Fiora Agent | Voice: {v:.2f}s]"),
                )
                return

        res = _ORIG_HANDLE_MSG_FN(user_text, *args, **kwargs)
        _strip_tags_from_history()
        return res
    finally:
        if _SCREEN_WATCHER is not None:
            _SCREEN_WATCHER.set_busy(False)


from fiora_agent import FioraAgent as _FioraAgent
_FIORA_AGENT = _FioraAgent(speak_fn=speak, speak_lock=_FIORA_SPEAK_LOCK)
_FIORA_AGENT.start()

_SCREEN_WATCHER = _ScreenWatcher(
    speak_fn=speak,
    speak_lock=_FIORA_SPEAK_LOCK,
    on_comment=_record_vision_in_memory,
)
_SCREEN_WATCHER.start()

hotkeys = keyboard.GlobalHotKeys({
    "<ctrl>+<alt>+<space>": on_hotkey_talk,
    "<ctrl>+<alt>+w": on_hotkey_toggle_wake,
})
hotkeys.start()
threading.Thread(target=terminal_input_worker, daemon=True).start()

active_count = sum(1 for p in PROVIDERS if p["key"] and not p["key"].startswith("PASTE_"))
stt_name = "Groq Whisper Large v3 (Voice-Gated + Parakeet fallback)" if _WHISPER_CLIENT else "Local Parakeet V3"
from stt_engine import wrap_whisper_client as _wrap_whisper_client
_WHISPER_CLIENT = _wrap_whisper_client(_WHISPER_CLIENT)
search_status = "ON" if DDGS is not None else "OFF"
print(f"\nFiora loaded with {active_count} routes, STT ({stt_name}), local voice ({VOICE}), Live Weather + Search ({search_status}), and Voice Lock!")
print("  • Status: SLEEPING (say 'Wake up Fiora' — only Farex's voice can wake her)")
print("  • While awake: just speak naturally (locked to your voice), say 'Okay go sleep', or press Ctrl+Alt+W to pause mic")
print("  • Terminal shortcuts: type 'wake', 'sleep', 'exit', or chat directly\n")

try:
    while not stop_event.is_set():
        if not typed_queue.empty():
            typed = typed_queue.get()
            low = typed.lower()
            if low in ("exit", "quit"):
                break
            if low in ("wake", "wake up", "wake up fiora"):
                wake_up()
                continue
            if low in ("sleep", "go sleep", "go to sleep", "okay go sleep fiora"):
                go_to_sleep()
                continue
            handle_message(typed)
            continue

        if is_awake and hotkey_event.is_set():
            hotkey_event.clear()
            msg = listen_command()
            if msg:
                handle_message(msg)
            continue

        if not is_awake:
            heard, _raw = capture_ambient_phrase()
            if heard and WAKE_UP_PATTERN.search(heard):
                wake_up()
        elif wake_word_enabled:
            heard, _raw = capture_ambient_phrase()
            if not heard:
                continue
            if SLEEP_PATTERN.search(heard) or DIRECT_SLEEP_PATTERN.search(heard):
                go_to_sleep()
                continue
            match = WAKE_PATTERN.search(heard)
            if match:
                remainder = match.group(1).strip()
                if remainder:
                    heard = remainder
                else:
                    msg = listen_command()
                    if msg:
                        handle_message(msg)
                    continue
            beep(950, 80)
            handle_message(heard)
        else:
            time.sleep(0.05)
except KeyboardInterrupt:
    pass
finally:
    stop_event.set()
    hotkeys.stop()
    print("\nFiora offline.")
