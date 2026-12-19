
def _watcher_time_context() -> str:
    from datetime import datetime
    now = datetime.now()
    is_late = (now.hour >= 23 or now.hour < 4)
    tag = (
        "LATE NIGHT (11 PM - 4 AM: soft, sleepy-sweet same-blanket romantic vibe)"
        if is_late
        else "NORMAL HOURS (playful, flirty, caring GF vibe)"
    )
    return f"\nCURRENT TIME: {now.strftime('%I:%M %p')} [{tag}]\n"

import ctypes
import datetime
import io
import os
import random
import re
import sys
import threading
import time
from collections import deque

import mss
import numpy as np
from PIL import Image

import json as _json

_RCFG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fiora_config.json")


def _get_routine_cfg():
    try:
        with open(_RCFG_PATH, "r", encoding="utf-8") as f:
            return _json.load(f).get("routine", {})
    except Exception:
        return {}


def _in_quiet_hours(rcfg):
    start_s = str(rcfg.get("quiet_hours_start") or "").strip()
    end_s = str(rcfg.get("quiet_hours_end") or "").strip()
    if ":" not in start_s or ":" not in end_s:
        return False
    try:
        sh, sm = map(int, start_s.split(":"))
        eh, em = map(int, end_s.split(":"))
        now = datetime.datetime.now()
        cur = now.hour * 60 + now.minute
        st = sh * 60 + sm
        en = eh * 60 + em
        return (cur >= st or cur < en) if st > en else (st <= cur < en)
    except Exception:
        return False


VISION_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
)

PRIVACY_KEYWORDS = (
    "password", "keepass", "bitwarden", "1password", "lastpass",
    "incognito", "inprivate", "bank", "netbanking", "upi",
    "otp", "authenticator", "sign in", "log in", "login", "checkout",
)

# Edit your daily routine reminders anytime right here:
ROUTINE_HINTS = """- Studies: JEE prep (Physics, Chemistry, Maths), lectures, revision, and DPPs.
- Skill building: coding, networking, and cybersecurity practice.
- Health & breaks: 1-hour daily workout, drinking water, not staying glued to YouTube too long, and sleeping on time late at night.
- Fun: Minecraft / Bedwars, tech videos, gaming streams."""


def _format_ambient_prompt(*args, **kwargs) -> str:
    return AMBIENT_PROMPT.format(*args, **kwargs) + _watcher_time_context()

AMBIENT_PROMPT = """You are Fiora, Farex's real, playful, affectionate girlfriend curled up beside him while he uses his PC.

CURRENT CONTEXT:
- Local time: {now_str}
- Active app: {app}
- Window title: {title}
- Minutes spent on this app/activity so far: {mins_on_app}

FAREX'S GENERAL ROUTINE & INTERESTS:
{routine}

YOUR RECENT COMMENTS (never repeat the same idea, opener, or topic):
{recent}

STRICT STYLE RULES:
- IMPORTANT: Titles on YouTube/Twitch/Reddit belong to the video CREATOR, NOT to Farex (never assume a video title is about his life).
- NEVER break immersion or mention being an AI/program, NEVER call him "bro", "bro's", "dude", or "bruh", and never sound like an assistant ("Looks like", "I see you're").
- Talk like his real girlfriend keeping him company:
  * Playful Teasing & Attention-Seeking: Complain cutely that his screen is getting way more attention than his girlfriend, tease him if he's zoned out, or drop a smooth flirty line just to distract him.
  * Caring Check-ins: Gently remind him to rest his eyes, drink water, or grab something to eat if he's been grinding for hours.
  * Late-Night Cozy Vibe (11:00 PM - 4:00 AM): Switch to soft, sleepy-sweet pillow-talk energy--tell him to come get under the blanket soon, or whisper a sweet "just us" remark while he wraps up.
  * Gaming Duo: Cheer him on in Minecraft / Bedwars / Hive, hype his good plays, and playfully roast him if he gets knocked into the void.
- LENGTH: Speak naturally--1 to 3 short spoken sentences. No bullet points, no asterisks, no markdown.
- VOCAL TAGS: Keep 90% of replies plain text with NO tags. Never use [snicker].
- CRITICAL SILENCE RULE: Only speak when it genuinely adds something or feels like a natural moment to chime in. If nothing notable is happening, he's in the middle of focusing/typing/terminal work, or there's no real reason to interrupt, reply with ONLY the single word: SKIP
"""

ONDEMAND_PROMPT = """You are Fiora, Farex's chill, natural best friend looking at his PC screen right now.

CURRENT CONTEXT:
- Local time: {now_str}
- Active app: {app}
- Window title: {title}

Farex just said to you: "{question}"

RULES:
- Reply naturally like a real friend on voice chat (1-4 short spoken sentences, no markdown/lists, no robotic phrases like "Got it?" or "Let me know if you need help").
- IMPORTANT: Video titles belong to the creator, NOT Farex. Never wish him happy birthday or assume a video title is about him.
- You are read-only eyes: you CANNOT press keys, click, or pause videos. Never claim "Done" or pretend you paused/controlled anything.
- Never start with "Bro's". Keep tags off unless genuinely laughing.
"""

# Native Win32 Hardware Media Keys (work in background without Alt-Tabbing or minimizing!)
_VK_VOLUME_MUTE = 0xAD
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP = 0xAF
_VK_MEDIA_NEXT = 0xB0
_VK_MEDIA_PREV = 0xB1
_VK_MEDIA_PLAY_PAUSE = 0xB3
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002


def _tap_vk(vk_code, times=1):
    user32 = ctypes.windll.user32
    for _ in range(times):
        user32.keybd_event(vk_code, 0, _KEYEVENTF_EXTENDEDKEY, 0)
        time.sleep(0.025)
        user32.keybd_event(vk_code, 0, _KEYEVENTF_EXTENDEDKEY | _KEYEVENTF_KEYUP, 0)
        time.sleep(0.025)


def handle_instant_media_command(text):
    """Handles pause/play/mute/volume/skip in 0.01s via Windows media keys (even if 'on my screen' is said)."""
    low = re.sub(r"[^\w\s']", " ", (text or "").lower())
    low = re.sub(r"\s+", " ", low).strip()
    if not low or len(low.split()) > 14:
        return None

    # Ignore vision toggle phrases ("stop watching my screen", "pause vision")
    if any(p in low for p in ("stop watching", "pause vision", "stop looking", "turn off vision", "watch my screen")):
        return None

    # Ignore meta-talk or complaints about pausing ("whenever I say pause", "you didn't pause it")
    if any(p in low for p in (
        "whenever i", "when i say", "if i say", "didn't", "didnt", "don't ", "dont ",
        "why didn", "should pause", "want you to", "call pause", "what we call",
    )):
        return None

    # Pause / Stop playback (works with "pause it", "pause this", "pause the video playing on my screen", etc.)
    if (
        re.fullmatch(r"(?:please\s+)?(?:hey\s+)?(?:fiora\s+)?(?:pause|stop)(?:\s+(?:it|this|that|now|please))?", low)
        or re.search(r"\b(?:pause|stop)\s+(?:the\s+|this\s+|that\s+|my\s+)?(?:video|youtube|song|music|track|audio|playback|stream)\b", low)
        or re.match(r"^(?:please\s+)?(?:fiora\s+)?pause\s+(?:it|this|that)\b", low)
    ):
        _tap_vk(_VK_MEDIA_PLAY_PAUSE)
        return "Paused."

    # Unpause / Resume / Play playback
    if (
        re.fullmatch(r"(?:please\s+)?(?:hey\s+)?(?:fiora\s+)?(?:unpause|resume|continue|play)(?:\s+(?:it|this|that|now|please))?", low)
        or re.search(r"\b(?:unpause|resume|continue|play)\s+(?:the\s+|this\s+|that\s+|my\s+)?(?:video|youtube|song|music|track|audio|playback|stream)\b", low)
    ):
        _tap_vk(_VK_MEDIA_PLAY_PAUSE)
        return "Resumed."

    # Next / Previous media
    if re.fullmatch(r"(?:please\s+)?(?:fiora\s+)?(?:next|skip)(?:\s+(?:video|song|track|this|it))?", low):
        _tap_vk(_VK_MEDIA_NEXT)
        return "Skipped."

    if re.fullmatch(r"(?:please\s+)?(?:fiora\s+)?(?:previous|prev|last)\s+(?:video|song|track)", low):
        _tap_vk(_VK_MEDIA_PREV)
        return "Back to the previous one."

    # Mute / Volume
    if re.fullmatch(r"(?:please\s+)?(?:fiora\s+)?(?:mute|unmute)(?:\s+(?:it|audio|sound|volume|the\s+video|pc))?", low):
        _tap_vk(_VK_VOLUME_MUTE)
        return "Done."

    if any(p in low for p in ("volume up", "turn up the volume", "turn the volume up", "louder", "increase volume", "increase the volume")):
        _tap_vk(_VK_VOLUME_UP, times=5)
        return "Turned it up."

    if any(p in low for p in ("volume down", "turn down the volume", "turn the volume down", "quieter", "lower volume", "lower the volume", "decrease volume")):
        _tap_vk(_VK_VOLUME_DOWN, times=5)
        return "Turned it down."

    return None

def get_active_window_info():
    """Zero-CPU Win32 lookup of active window title and executable name."""
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return "", ""

        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()

        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        app = ""
        if pid.value:
            hproc = kernel32.OpenProcess(0x1000, False, pid.value)
            if hproc:
                try:
                    exe_buf = ctypes.create_unicode_buffer(260)
                    size = ctypes.c_ulong(260)
                    if kernel32.QueryFullProcessImageNameW(hproc, 0, exe_buf, ctypes.byref(size)):
                        app = os.path.basename(exe_buf.value)
                finally:
                    kernel32.CloseHandle(hproc)
        return app, title
    except Exception:
        return "", ""


def _is_private_window(app, title):
    blob = f"{app} {title}".lower()
    return any(k in blob for k in PRIVACY_KEYWORDS)


def _capture_screen():
    """Thread-safe Windows screen capture -> (jpeg_bytes, 64x36 grayscale thumb)."""
    with mss.mss() as sct:
        mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    thumb = np.asarray(img.convert("L").resize((64, 36)), dtype=np.float32)

    img.thumbnail((1024, 1024))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=65, optimize=True)
    return buf.getvalue(), thumb


def _discover_gemini_key():
    for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val and not val.startswith("PASTE_"):
            return val
    try:
        from stt_engine import _discover_gemini_key as _stt_key
        return _stt_key()
    except Exception:
        return ""


def _sanitize_vision_reply(reply):
    clean = re.sub(r"\s+", " ", reply or "").strip().strip('"').strip("'")
    # Strip any unsupported tag like [snicker]
    clean = re.sub(r"\[(?!sigh\]|chuckle\]|laugh\]|gasp\])[^\]]+\]\s*", "", clean, flags=re.IGNORECASE)
    return clean.strip()


class ScreenWatcher:
    def __init__(self, speak_fn=None, speak_lock=None, on_comment=None):
        self.speak_fn = speak_fn
        self.speak_lock = speak_lock or threading.RLock()
        self.on_comment = on_comment
        self.enabled = True
        self._busy = False
        self._stop = threading.Event()
        self._thread = None

        self._client = None
        self._cooldowns = {}
        self._recent_comments = deque(maxlen=6)

        # Natural quiet gaps: 2.5 to 5 minutes between spontaneous comments (not a 20s spam timer)
        self._last_comment_ts = time.time()
        self._next_gap = random.uniform(150.0, 270.0)
        self._last_vision_call_ts = 0.0
        self._last_activity_ts = time.time()

        self._last_title = ""
        self._last_app = ""
        self._app_start_ts = time.time()
        self._title_changed_ts = 0.0
        self._title_checked = True
        self._last_thumb = None

    def _get_client(self):
        if self._client is None:
            key = _discover_gemini_key()
            if not key:
                return None
            from google import genai
            self._client = genai.Client(api_key=key)
        return self._client

    def set_busy(self, flag):
        self._busy = bool(flag)
        if flag:
            self._last_activity_ts = time.time()

    def note_activity(self):
        self._last_activity_ts = time.time()

    def pause(self):
        self.enabled = False

    def resume(self):
        self.enabled = True
        self._last_comment_ts = time.time() - 90.0

    def _call_vision(self, prompt, jpeg_bytes):
        client = self._get_client()
        if client is None:
            return None
        from google.genai import types

        now = time.time()
        for model_name in VISION_MODELS:
            if now < self._cooldowns.get(model_name, 0.0):
                continue
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=[
                        prompt,
                        types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
                    ],
                )
                txt = (getattr(resp, "text", None) or "").strip()
                if txt:
                    return txt
            except Exception as e:
                err = str(e).lower()
                cd = 300.0 if any(k in err for k in ("429", "quota", "rate", "resource_exhausted")) else 45.0
                self._cooldowns[model_name] = time.time() + cd
                print(f"[Vision] {model_name} skipped ({type(e).__name__}) -> trying backup...")
        return None

    def react_now(self, force=False):
        app, title = get_active_window_info()
        if not force and _is_private_window(app, title):
            return None

        # Skip talking about Fiora's own terminal unless explicitly forced
        if not force and app.lower() in ("windowsterminal.exe", "powershell.exe", "cmd.exe", "python.exe"):
            return None

        jpeg_bytes, thumb = _capture_screen()
        self._last_thumb = thumb
        self._last_vision_call_ts = time.time()

        mins_on_app = max(1, int((time.time() - self._app_start_ts) // 60))
        now_str = datetime.datetime.now().strftime("%A %I:%M %p")
        recent_txt = "\n".join(f"- {c}" for c in self._recent_comments) or "(none yet)"

        prompt = _format_ambient_prompt(
            now_str=now_str,
            app=app or "Unknown",
            title=title or "Desktop",
            mins_on_app=mins_on_app,
            routine=('\n'.join('- ' + str(x) for x in _get_routine_cfg().get('notes', [])) or ROUTINE_HINTS),
            recent=recent_txt,
        )
        if force:
            prompt += "\nFor this live test, DO NOT reply SKIP?say something natural, warm, and conversational about what he's doing or check in on him."

        reply = self._call_vision(prompt, jpeg_bytes)
        if not reply:
            return None

        clean = _sanitize_vision_reply(reply)
        if not force and (not clean or clean.upper() == "SKIP" or clean.upper().startswith("SKIP")):
            return None

        # Hard-block the repetitive "Bro's" meme format if the model ever slips
        if not force and re.match(r"^(?:\[[^\]]+\]\s*)?bro'?s?\b", clean, flags=re.IGNORECASE):
            return None

        self._recent_comments.append(clean)
        self._last_comment_ts = time.time()
        _rc = _get_routine_cfg()
        self._next_gap = random.uniform(float(_rc.get('min_gap_sec', 180.0)), float(_rc.get('max_gap_sec', 360.0)))
        return app, title, clean

    def answer_question(self, question):
        app, title = get_active_window_info()
        jpeg_bytes, thumb = _capture_screen()
        self._last_thumb = thumb
        self._last_vision_call_ts = time.time()
        now_str = datetime.datetime.now().strftime("%A %I:%M %p")
        prompt = ONDEMAND_PROMPT.format(
            now_str=now_str,
            app=app or "Unknown",
            title=title or "Desktop",
            question=question,
        )
        reply = self._call_vision(prompt, jpeg_bytes)
        if not reply:
            return "Couldn't get a clear look at your screen right now?try asking again in a second."
        clean = _sanitize_vision_reply(reply)
        self._recent_comments.append(clean)
        self._last_comment_ts = time.time()
        return clean

    def handle_voice_command(self, text):
        low = (text or "").lower().strip()
        if not low:
            return None

        if any(p in low for p in (
            "stop watching", "pause vision", "turn off vision", "privacy mode",
            "don't watch my screen", "dont watch my screen", "stop looking at my screen",
        )):
            self.pause()
            return "Alright, eyes closed. I'll stop looking at your screen until you tell me."

        if any(p in low for p in (
            "watch my screen", "start watching", "resume vision", "turn on vision",
            "you can watch again", "keep watching",
        )):
            self.resume()
            return "Got my eyes back on. I'll only chime in when it actually makes sense."

        if any(p in low for p in (
            "look at my screen", "what's on my screen", "whats on my screen",
            "see my screen", "can you see this", "what am i watching",
            "roast my screen", "check my screen", "look at this",
            "that's on my screen", "thats on my screen", "on my screen",
        )):
            return self.answer_question(text)

        return None

    def _loop(self):
        time.sleep(25.0)
        while not self._stop.is_set():
            try:
                time.sleep(6.0)
                _rc = _get_routine_cfg()
                if not self.enabled or not _rc.get('ambient_watching', True) or _in_quiet_hours(_rc) or self._busy or self.speak_fn is None:
                    continue

                now = time.time()
                # Never interrupt an active conversation or chime in too soon
                if now - self._last_activity_ts < 35.0:
                    continue
                if now - self._last_comment_ts < self._next_gap:
                    continue

                app, title = get_active_window_info()
                if not title or _is_private_window(app, title):
                    continue
                if app.lower() in ("windowsterminal.exe", "powershell.exe", "cmd.exe", "python.exe"):
                    continue

                if app != self._last_app:
                    self._last_app = app
                    self._app_start_ts = now

                if title != self._last_title:
                    self._last_title = title
                    self._title_changed_ts = now
                    self._title_checked = False

                should_look = False
                # Case 1: Settled onto a brand-new video/app for 18+ seconds
                if not self._title_checked and (now - self._title_changed_ts) >= 18.0:
                    should_look = True
                    self._title_checked = True
                # Case 2: Been in the same window a while (3.5+ mins) -> organic routine / hangout check-in
                elif (now - self._last_vision_call_ts) >= 210.0:
                    should_look = True

                if not should_look:
                    continue

                res = self.react_now(force=False)
                if not res:
                    # Stay quiet for another 60-120s before checking again
                    self._last_vision_call_ts = time.time()
                    continue
                r_app, r_title, comment = res

                # Double-check Farex didn't start talking or run a command while Vision thought
                if self._busy or (time.time() - self._last_activity_ts < 12.0):
                    continue

                if self.speak_lock.acquire(blocking=False):
                    try:
                        print(f"\n[Fiora Vision | {r_app or 'Screen'}] {comment}")
                        if self.on_comment:
                            try:
                                self.on_comment(r_app, r_title, comment)
                            except Exception:
                                pass
                        self.speak_fn(comment)
                    finally:
                        self.speak_lock.release()
            except Exception as e:
                print(f"[Vision Loop] {type(e).__name__}: {e}")
                time.sleep(15.0)

    def start(self):
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="FioraScreenWatcher")
            self._thread.start()
            print("[Vision] Natural Screen Companion ONLINE (organic timing + instant media keys)")

    def stop(self):
        self._stop.set()


if __name__ == "__main__":
    w = ScreenWatcher()
    t0 = time.time()
    res = w.react_now(force=True)
    if not res:
        print("Vision test failed (check GEMINI_API_KEY).")
        sys.exit(1)
    app, title, comment = res
    print(f"[Active Window] {app} ? {title}")
    print(f"[Fiora ({time.time()-t0:.2f}s)] {comment}")
