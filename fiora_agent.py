import ctypes
import datetime
import difflib
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser

import mss
from PIL import Image

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONTACTS_FILE = os.path.join(BASE_DIR, "contacts.json")
SCHEDULE_FILE = os.path.join(BASE_DIR, "schedule.json")
BROWSER_PROFILE = os.path.join(BASE_DIR, "fiora_browser_profile")

ROUTER_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
)

_ACTION_HINT_RE = re.compile(
    r"\b("
    r"send|message|msg|text|dm|chat|whatsapp|instagram|insta|reply|"
    r"remind|reminder|reminders|timer|alarm|alarms|"
    r"book|appointment|appointments|schedule|calendar|meeting|"
    r"contact|contacts|save\s+number|spelled|spell|"
    r"open|launch|start|search|google|youtube"
    r")\b",
    flags=re.IGNORECASE,
)

_CONFIRM_YES_RE = re.compile(
    r"^(?:yes|yeah|yep|yup|sure|confirm|do it|go ahead|ok|okay|please do|yes please|"
    r"(?:yes\s+)?(?:send|sent|stand|sand|scent|cent|saint|end)(?:\s+it|\s+that|\s+now)?)\b",
    flags=re.IGNORECASE,
)
_CONFIRM_NO_RE = re.compile(
    r"^(?:no|nope|nah|cancel|council|stop|don't|dont|abort|never mind|nevermind|forget it)\b",
    flags=re.IGNORECASE,
)
_YES_FUZZY_TARGETS = ("send", "send it", "sent it", "yes", "yes send", "confirm", "do it", "go ahead")
_NO_FUZZY_TARGETS = ("cancel", "cancel it", "no", "nope", "stop", "don't send")


def _match_confirmation(text):
    """Matches yes/send or no/cancel even when STT mangles words ('stand it' -> 'send it')."""
    clean = re.sub(r"[^\w\s']", " ", (text or "").lower())
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean:
        return None
    if _CONFIRM_NO_RE.match(clean):
        return "no"
    if _CONFIRM_YES_RE.match(clean):
        return "yes"
    if len(clean.split()) <= 4:
        best_no = max(difflib.SequenceMatcher(None, clean, t).ratio() for t in _NO_FUZZY_TARGETS)
        best_yes = max(difflib.SequenceMatcher(None, clean, t).ratio() for t in _YES_FUZZY_TARGETS)
        if best_no >= 0.76 and best_no >= best_yes:
            return "no"
        if best_yes >= 0.74:
            return "yes"
    return None

APP_MAP = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "notepad": "notepad",
    "calculator": "calc",
    "calc": "calc",
    "settings": "ms-settings:",
    "whatsapp": "whatsapp:",
    "spotify": "spotify:",
    "discord": "discord:",
    "steam": "steam:",
    "vscode": "code",
    "vs code": "code",
    "youtube": "https://www.youtube.com",
    "instagram": "https://www.instagram.com/direct/inbox/",
    "gmail": "https://mail.google.com",
    "calendar": "https://calendar.google.com",
    "google calendar": "https://calendar.google.com",
    "minecraft": "minecraft:",
}

ROUTER_PROMPT = """You are Fiora's action router. Convert Farex's spoken request into ONE strict JSON object.

CURRENT LOCAL TIME: {now_iso} ({weekday})
SAVED CONTACTS: {contacts}
RECENT CONTEXT: last_contact="{last_contact}", last_channel="{last_channel}"

USER SAID: "{user_text}"

RULES:
- Return ONLY raw JSON (no markdown fences, no commentary).
- Fix obvious voice-recognition homophones & mishearings everywhere (e.g. "stand/sent a WhatsApp" -> send_whatsapp, "send high" -> "hi", "send bye" -> "bye", "Falco" -> "Falko").
- If Farex refers to "her", "him", or "them" and last_contact is set, use last_contact and last_channel (defaulting to "whatsapp" if unclear).
- If the user is just chatting, asking a hypothetical question, or complaining ("you didn't send it"), return: {{"action": "none"}}
- Supported actions & schemas:
  1. WhatsApp message (works with ANY name even if no phone number is saved!):
     {{"action": "send_whatsapp", "contact": "exact contact name or digits", "message": "exact text to send"}}
  2. Instagram DM:
     {{"action": "send_instagram", "contact": "name or @username", "message": "exact text to send"}}
  3. Countdown timer:
     {{"action": "set_timer", "seconds": 300, "title": "short label"}}
  4. Appointment / Reminder / Alarm:
     {{"action": "add_appointment", "title": "what the appointment/reminder is", "iso_time": "YYYY-MM-DD HH:MM", "open_gcal": true}}
  5. Check schedule / upcoming appointments / reminders:
     {{"action": "list_schedule"}}
  6. Save or update a contact (or correct a contact's spelling):
     {{"action": "save_contact", "contact": "exact spelled name", "phone": "digits or empty", "instagram": "username without @ or empty", "alias": "misheard spelling if any or empty"}}
  7. Open app or website:
     {{"action": "open_app", "target": "app name or url"}}
  8. Search web or YouTube:
     {{"action": "web_search", "site": "google or youtube", "query": "search query"}}
"""

# --- Win32 64-bit safe clipboard, keyboard, and DPI-immune mouse helpers ---
_kernel32 = ctypes.windll.kernel32
_user32 = ctypes.windll.user32

_kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = ctypes.c_void_p
_kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
_kernel32.GlobalLock.restype = ctypes.c_void_p
_kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
_kernel32.GlobalUnlock.restype = ctypes.c_int

_user32.OpenClipboard.argtypes = [ctypes.c_void_p]
_user32.OpenClipboard.restype = ctypes.c_int
_user32.EmptyClipboard.argtypes = []
_user32.EmptyClipboard.restype = ctypes.c_int
_user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
_user32.SetClipboardData.restype = ctypes.c_void_p
_user32.CloseClipboard.argtypes = []
_user32.CloseClipboard.restype = ctypes.c_int


def _set_clipboard(text):
    data = (str(text) + "\0").encode("utf-16-le")
    hmem = _kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
    if not hmem:
        raise RuntimeError("GlobalAlloc failed")
    ptr = _kernel32.GlobalLock(hmem)
    ctypes.memmove(ptr, data, len(data))
    _kernel32.GlobalUnlock(hmem)
    for _ in range(5):
        if _user32.OpenClipboard(None):
            try:
                _user32.EmptyClipboard()
                _user32.SetClipboardData(13, hmem)  # CF_UNICODETEXT
                return
            finally:
                _user32.CloseClipboard()
        time.sleep(0.05)
    raise RuntimeError("Could not open Windows clipboard")


def _tap_key(vk):
    _user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.035)
    _user32.keybd_event(vk, 0, 0x0002, 0)


def _key_combo(vk_mod, vk_key):
    _user32.keybd_event(vk_mod, 0, 0, 0)
    time.sleep(0.03)
    _user32.keybd_event(vk_key, 0, 0, 0)
    time.sleep(0.03)
    _user32.keybd_event(vk_key, 0, 0x0002, 0)
    time.sleep(0.03)
    _user32.keybd_event(vk_mod, 0, 0x0002, 0)


def _paste_text(text):
    _set_clipboard(text)
    time.sleep(0.05)
    _key_combo(0x11, 0x56)  # Ctrl+V


def _click_norm(nx, ny):
    """Clicks normalized (0..1000, 0..1000) screen coordinates immune to Windows DPI scaling."""
    ax = max(0, min(65535, int(round(float(nx) * 65535.0 / 1000.0))))
    ay = max(0, min(65535, int(round(float(ny) * 65535.0 / 1000.0))))
    _user32.mouse_event(0x8001, ax, ay, 0, 0)  # MOVE | ABSOLUTE
    time.sleep(0.08)
    _user32.mouse_event(0x8002, ax, ay, 0, 0)  # LEFTDOWN | ABSOLUTE
    time.sleep(0.04)
    _user32.mouse_event(0x8004, ax, ay, 0, 0)  # LEFTUP | ABSOLUTE


def _capture_screen_jpeg():
    with mss.mss() as sct:
        mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    img.thumbnail((1280, 1280))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=72, optimize=True)
    return buf.getvalue()



# --- Fast Win32 Window Manager (Focus, Close, Minimize in 0.02s) ---
_PROTECTED_EXES = {"windowsterminal.exe", "powershell.exe", "pwsh.exe", "cmd.exe", "python.exe", "conhost.exe"}
_WINDOW_TARGETS = {
    "whatsapp": ("whatsapp",),
    "chrome": ("chrome",),
    "browser": ("chrome", "msedge", "brave", "firefox"),
    "edge": ("msedge",),
    "discord": ("discord",),
    "spotify": ("spotify",),
    "minecraft": ("minecraft", "javaw"),
    "notepad": ("notepad",),
    "calculator": ("calc", "calculator"),
    "steam": ("steam",),
    "vlc": ("vlc",),
    "vscode": ("code",),
    "vs code": ("code",),
}


def _get_hwnd_info(hwnd):
    length = _user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buf, length + 1)
    title = buf.value.strip()
    pid = ctypes.c_ulong(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    exe = ""
    if pid.value:
        hproc = _kernel32.OpenProcess(0x1000, False, pid.value)
        if hproc:
            try:
                eb = ctypes.create_unicode_buffer(260)
                sz = ctypes.c_ulong(260)
                if _kernel32.QueryFullProcessImageNameW(hproc, 0, eb, ctypes.byref(sz)):
                    exe = os.path.basename(eb.value).lower()
            finally:
                _kernel32.CloseHandle(hproc)
    return title, exe


def _find_window(app_hint):
    """Finds the first visible top-level window matching app_hint (by exe or title)."""
    hint = (app_hint or "").strip().lower()
    keys = _WINDOW_TARGETS.get(hint, (hint,))
    found = []

    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _cb(hwnd, _lp):
        if not _user32.IsWindowVisible(hwnd):
            return True
        title, exe = _get_hwnd_info(hwnd)
        if not title or exe in _PROTECTED_EXES:
            return True
        blob = f"{exe} {title.lower()}"
        if any(k and k in blob for k in keys):
            found.append((hwnd, title, exe))
            return False
        return True

    _user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return found[0] if found else None


def _is_whatsapp_foreground():
    fg = _user32.GetForegroundWindow()
    if not fg:
        return False
    title, exe = _get_hwnd_info(fg)
    blob = f"{exe} {title.lower()}"
    return ("whatsapp" in blob) and (exe not in _PROTECTED_EXES)


def _focus_window(hwnd):
    # Tap Alt briefly so Windows allows SetForegroundWindow from a console app
    _user32.keybd_event(0x12, 0, 0, 0)
    _user32.keybd_event(0x12, 0, 0x0002, 0)
    _user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    _user32.BringWindowToTop(hwnd)
    _user32.SetForegroundWindow(hwnd)

def _close_or_minimize(action, target_name="", last_app=""):
    """Closes or minimizes a named app, or the active/last-used app if 'it' is said."""
    t = (target_name or "").strip().lower()
    hwnd = None
    label = target_name or "that window"

    if t in ("", "it", "this", "that", "window", "this window", "the app", "app"):
        fg = _user32.GetForegroundWindow()
        if fg:
            ftitle, fexe = _get_hwnd_info(fg)
            if ftitle and fexe not in _PROTECTED_EXES:
                hwnd = fg
                label = ftitle.split(" - ")[-1][:30]
        if hwnd is None and last_app:
            match = _find_window(last_app)
            if match:
                hwnd, _, _ = match
                label = last_app
    else:
        match = _find_window(t)
        if match:
            hwnd, _, _ = match
            label = target_name

    if not hwnd:
        return f"I couldn't find {label} open right now."

    if action == "minimize":
        _user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        return f"Minimized {label}."
    _user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
    return f"Closed {label}."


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


def _load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return default


def _save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def _resolve_contact(query):
    contacts = _load_json(CONTACTS_FILE, {})
    q = (query or "").strip().lstrip("@").lower()
    if not q:
        return None, None
    # 1. Exact key or alias match
    for k, v in contacts.items():
        if k.lower() == q:
            return k, v
        aliases = [str(a).lower() for a in (v.get("aliases") or [])] if isinstance(v, dict) else []
        if q in aliases:
            return k, v
        if isinstance(v, dict) and str(v.get("whatsapp_name", "")).lower() == q:
            return k, v
    # 2. Substring match
    for k, v in contacts.items():
        if q in k.lower() or k.lower() in q:
            return k, v
    return None, None


def _remember_whatsapp_alias(exact_name, spoken_query):
    if not exact_name:
        return
    contacts = _load_json(CONTACTS_FILE, {})
    key = exact_name.strip().lower()
    entry = contacts.get(key, {})
    if not isinstance(entry, dict):
        entry = {}
    entry["whatsapp_name"] = exact_name.strip()
    aliases = list(entry.get("aliases") or [])
    sq = (spoken_query or "").strip().lower()
    if sq and sq != key and sq not in [a.lower() for a in aliases]:
        aliases.append(sq)
    if aliases:
        entry["aliases"] = aliases
    contacts[key] = entry
    _save_json(CONTACTS_FILE, contacts)


def _send_whatsapp_by_phone(phone, message):
    digits = re.sub(r"\D", "", str(phone))
    if len(digits) == 10:
        digits = "91" + digits
    url = f"whatsapp://send?phone={digits}&text={urllib.parse.quote(message)}"
    os.startfile(url)
    time.sleep(3.5)
    _tap_key(0x0D)  # Enter


def _send_instagram_now(handle, message):
    from playwright.sync_api import sync_playwright

    username = handle.strip().lstrip("@")
    os.makedirs(BROWSER_PROFILE, exist_ok=True)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=BROWSER_PROFILE,
            headless=False,
            viewport={"width": 1100, "height": 760},
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(f"https://www.instagram.com/{username}/", wait_until="domcontentloaded", timeout=25000)
            page.wait_for_timeout(3000)

            if "accounts/login" in page.url.lower():
                raise RuntimeError("NOT_LOGGED_IN")

            msg_btn = page.locator("div[role='button']:has-text('Message'), button:has-text('Message')").first
            msg_btn.wait_for(state="visible", timeout=12000)
            msg_btn.click()
            page.wait_for_timeout(2500)

            not_now = page.locator("button:has-text('Not Now')").first
            if not_now.is_visible(timeout=2000):
                not_now.click()
                page.wait_for_timeout(500)

            box = page.locator("div[role='textbox'][contenteditable='true']").first
            box.wait_for(state="visible", timeout=12000)
            box.click()
            page.keyboard.type(message, delay=25)
            page.keyboard.press("Enter")
            page.wait_for_timeout(2500)
        finally:
            ctx.close()


def _open_google_calendar_event(title, dt_obj):
    start = dt_obj.strftime("%Y%m%dT%H%M00")
    end = (dt_obj + datetime.timedelta(hours=1)).strftime("%Y%m%dT%H%M00")
    url = (
        "https://calendar.google.com/calendar/render?action=TEMPLATE"
        f"&text={urllib.parse.quote(title)}"
        f"&dates={start}/{end}"
    )
    webbrowser.open(url)


class FioraAgent:
    def __init__(self, speak_fn=None, speak_lock=None):
        self.speak_fn = speak_fn
        self.speak_lock = speak_lock or threading.RLock()
        self._client = None
        self._cooldowns = {}
        self._pending = None
        self._last_contact = ""
        self._last_channel = "whatsapp"
        self._stop = threading.Event()
        self._daemon = None

    def _get_client(self):
        if self._client is None:
            key = _discover_gemini_key()
            if not key:
                return None
            from google import genai
            self._client = genai.Client(api_key=key)
        return self._client

    def _vision_json(self, prompt, jpeg_bytes):
        client = self._get_client()
        if client is None:
            return None
        from google.genai import types

        now_ts = time.time()
        for model_name in ROUTER_MODELS:
            if now_ts < self._cooldowns.get(model_name, 0.0):
                continue
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=[
                        prompt,
                        types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
                    ],
                )
                raw = (getattr(resp, "text", None) or "").strip()
                m = re.search(r"\{[\s\S]*\}", raw)
                if m:
                    return json.loads(m.group(0))
            except Exception as e:
                err = str(e).lower()
                cd = 300.0 if any(k in err for k in ("429", "quota", "rate", "resource_exhausted")) else 30.0
                self._cooldowns[model_name] = time.time() + cd
        return None

    def _send_whatsapp_by_search(self, contact_name, message):
        """Foreground-verified WhatsApp Desktop sender: NEVER types into terminal."""
        self._last_app = "WhatsApp"
        os.startfile("whatsapp:")
        deadline = time.time() + 3.5
        while time.time() < deadline:
            if _is_whatsapp_foreground():
                break
            match = _find_window("whatsapp")
            if match:
                _focus_window(match[0])
            time.sleep(0.25)

        if not _is_whatsapp_foreground():
            return False, "WhatsApp didn't come to the front, so I stopped before typing anything."

        time.sleep(0.35)

        def _find_in_sidebar(target_label):
            jpg = _capture_screen_jpeg()
            prompt = (
                f'WhatsApp Desktop is open. Look ONLY at the LEFT chat/search results list for "{target_label}" '
                f'(allow close phonetic matches like Falco <-> Falko).\n'
                f'Return ONLY JSON:\n'
                f'{{"found": false, "matched_name": "", "x": 0, "y": 0}}\n'
                f'x and y are normalized 0..1000 coordinates for the center of that matching chat row.'
            )
            return self._vision_json(prompt, jpg) or {}

        queries = [contact_name]
        if len(contact_name.strip()) >= 4:
            queries.append(contact_name.strip()[:3])

        info = {}
        for q in queries:
            if not _is_whatsapp_foreground():
                return False, "WhatsApp lost focus during search, so I stopped safely."
            _key_combo(0x11, 0x46)  # Ctrl+F
            time.sleep(0.2)
            _key_combo(0x11, 0x41)  # Ctrl+A
            time.sleep(0.08)
            _paste_text(q)
            time.sleep(0.85)
            info = _find_in_sidebar(contact_name)
            if info.get("found") and info.get("x", 0) > 0:
                break

        if not info.get("found") or info.get("x", 0) <= 0:
            if _is_whatsapp_foreground():
                _tap_key(0x1B)
            return False, f"Couldn't find {contact_name} in WhatsApp."

        if not _is_whatsapp_foreground():
            return False, "WhatsApp lost focus before sending, so I cancelled safely."

        matched = (info.get("matched_name") or contact_name).strip()
        _click_norm(info["x"], info["y"])
        time.sleep(0.5)

        if not _is_whatsapp_foreground():
            return False, "WhatsApp lost focus before typing, so I stopped safely."

        _paste_text(message)
        time.sleep(0.18)
        _tap_key(0x0D)  # Enter

        _remember_whatsapp_alias(matched, contact_name)
        return True, f"Sent '{message}' to {matched} on WhatsApp."
    def start(self):
        if self._daemon is None or not self._daemon.is_alive():
            self._stop.clear()
            self._daemon = threading.Thread(target=self._schedule_loop, daemon=True, name="FioraScheduleDaemon")
            self._daemon.start()
            print("[Agent] Universal Action Router + Direct WhatsApp Search ONLINE")

    def stop(self):
        self._stop.set()

    def _schedule_loop(self):
        while not self._stop.is_set():
            try:
                time.sleep(5.0)
                items = _load_json(SCHEDULE_FILE, [])
                if not items:
                    continue
                now = datetime.datetime.now()
                changed = False
                due_announcements = []
                for item in items:
                    if item.get("fired"):
                        continue
                    try:
                        due_dt = datetime.datetime.fromisoformat(item["iso_time"])
                    except Exception:
                        continue
                    if now >= due_dt:
                        item["fired"] = True
                        changed = True
                        kind = item.get("kind", "reminder")
                        title = item.get("title", "your reminder")
                        if kind == "timer":
                            due_announcements.append(f"Hey Farex, your timer for {title} is up.")
                        else:
                            due_announcements.append(f"Hey Farex, heads up?it's time for {title}.")
                if changed:
                    _save_json(SCHEDULE_FILE, items)
                for msg in due_announcements:
                    if self.speak_fn:
                        with self.speak_lock:
                            print(f"\n[Fiora Reminder] {msg}")
                            self.speak_fn(msg)
            except Exception as e:
                print(f"[Schedule Daemon] {type(e).__name__}: {e}")
                time.sleep(10.0)

    def _parse_intent(self, user_text):
        client = self._get_client()
        if client is None:
            return None
        contacts = _load_json(CONTACTS_FILE, {})
        contact_names = ", ".join(contacts.keys()) or "(none saved yet)"
        now = datetime.datetime.now()
        prompt = ROUTER_PROMPT.format(
            now_iso=now.strftime("%Y-%m-%d %H:%M"),
            weekday=now.strftime("%A"),
            contacts=contact_names,
            last_contact=self._last_contact or "none",
            last_channel=self._last_channel or "whatsapp",
            user_text=user_text,
        )
        now_ts = time.time()
        for model_name in ROUTER_MODELS:
            if now_ts < self._cooldowns.get(model_name, 0.0):
                continue
            try:
                resp = client.models.generate_content(model=model_name, contents=prompt)
                raw = (getattr(resp, "text", None) or "").strip()
                m = re.search(r"\{[\s\S]*\}", raw)
                if m:
                    return json.loads(m.group(0))
            except Exception as e:
                err = str(e).lower()
                cd = 300.0 if any(k in err for k in ("429", "quota", "rate", "resource_exhausted")) else 30.0
                self._cooldowns[model_name] = time.time() + cd
        return None

    def handle_pending(self, user_text):
        if not self._pending:
            return None
        if time.time() > self._pending["expires"]:
            self._pending = None
            return None

        decision = _match_confirmation(user_text)
        if decision == "no":
            self._pending = None
            return "Cancelled?didn't send anything."

        if decision == "yes":
            act = self._pending
            self._pending = None
            if act["type"] == "whatsapp_phone":
                try:
                    self._last_app = "WhatsApp"
                    self._last_app = "WhatsApp"
                    _send_whatsapp_by_phone(act["phone"], act["message"])
                    return f"Sent on WhatsApp to {act['label']}."
                except Exception as e:
                    return f"Couldn't open WhatsApp Desktop?make sure it's installed. ({e})"

            if act["type"] == "whatsapp_search":
                try:
                    ok, status_msg = self._send_whatsapp_by_search(act["search_name"], act["message"])
                    return status_msg
                except Exception as e:
                    return f"WhatsApp search hit an error: {type(e).__name__}: {e}"

            if act["type"] == "instagram":
                try:
                    import playwright  # noqa: F401
                except ImportError:
                    return "Playwright isn't installed yet. Run the Instagram setup command first, then I can send DMs directly."
                try:
                    _send_instagram_now(act["handle"], act["message"])
                    return f"Sent that Instagram DM to {act['label']}."
                except RuntimeError as e:
                    if "NOT_LOGGED_IN" in str(e):
                        return "Instagram needs your one-time login first. Run python fiora_agent.py dash dash ig-login in PowerShell."
                    return f"Instagram DM ran into an issue: {e}"
                except Exception as e:
                    return f"Couldn't finish the Instagram DM: {type(e).__name__}."
        return None

    def try_handle(self, user_text):
        pending_reply = self.handle_pending(user_text)
        if pending_reply:
            return pending_reply

        # 0. Instant 0.02s Close / Minimize window controls (zero LLM latency)
        low_clean = re.sub(r"[^\w\s]", " ", (user_text or "").lower())
        low_clean = re.sub(r"\s+", " ", low_clean).strip()
        m_win = re.fullmatch(
            r"(?:please\s+)?(?:fiora\s+)?(close|minimize|minimise|hide)(?:\s+(?:the\s+|this\s+|that\s+)?([a-z0-9 ]+))?",
            low_clean,
        )
        if m_win:
            verb = "minimize" if m_win.group(1).startswith("min") or m_win.group(1) == "hide" else "close"
            target = (m_win.group(2) or "").strip()
            # Avoid hijacking "hide the chat" or unrelated long sentences
            if len(target.split()) <= 3:
                return _close_or_minimize(verb, target, getattr(self, "_last_app", ""))


        if pending_reply:
            return pending_reply

        low = (user_text or "").lower()
        has_hint = bool(_ACTION_HINT_RE.search(low))
        has_pronoun_followup = bool(self._last_contact and re.search(r"\b(her|him|them)\b", low))
        if not has_hint and not has_pronoun_followup:
            return None

        intent = self._parse_intent(user_text)
        if not isinstance(intent, dict):
            return None

        action = (intent.get("action") or "none").lower().strip()
        if action == "none":
            return None

        # --- WHATSAPP (Works with saved phone OR direct WhatsApp Desktop search!) ---
        if action == "send_whatsapp":
            target = (intent.get("contact") or self._last_contact or "").strip()
            msg = (intent.get("message") or "").strip()
            if not target or not msg:
                return "Tell me who to message on WhatsApp and what you want me to say."

            name, info = _resolve_contact(target)
            phone = (info or {}).get("phone") if isinstance(info, dict) else ""
            if not phone and len(re.sub(r"\D", "", target)) >= 10:
                phone = re.sub(r"\D", "", target)

            wa_name = (info or {}).get("whatsapp_name") if isinstance(info, dict) else ""
            label = wa_name or name or target
            self._last_contact = label
            self._last_channel = "whatsapp"

            if phone:
                self._pending = {
                    "type": "whatsapp_phone",
                    "phone": phone,
                    "label": label,
                    "message": msg,
                    "expires": time.time() + 45.0,
                }
            else:
                self._pending = {
                    "type": "whatsapp_search",
                    "search_name": label,
                    "label": label,
                    "message": msg,
                    "expires": time.time() + 45.0,
                }
            return f"Ready to WhatsApp {label}: {msg}. Say send to confirm, or cancel."

        # --- INSTAGRAM DM ---
        if action == "send_instagram":
            target = (intent.get("contact") or self._last_contact or "").strip()
            msg = (intent.get("message") or "").strip()
            if not target or not msg:
                return "Tell me the Instagram username or contact name and what to send."
            name, info = _resolve_contact(target)
            handle = (info or {}).get("instagram") if isinstance(info, dict) else ""
            if not handle:
                if " " not in target.lstrip("@"):
                    handle = target.lstrip("@")
                else:
                    return f"I don't have {target}'s Instagram handle saved yet. Say save {target}'s Instagram as their username."
            label = name or handle
            self._last_contact = label
            self._last_channel = "instagram"
            self._pending = {
                "type": "instagram",
                "handle": handle,
                "label": label,
                "message": msg,
                "expires": time.time() + 45.0,
            }
            return f"Ready to Instagram DM {label}: {msg}. Say send to confirm, or cancel."

        # --- TIMER ---
        if action == "set_timer":
            secs = int(intent.get("seconds") or 0)
            if secs <= 0:
                return "How long should I set the timer for?"
            title = (intent.get("title") or "timer").strip()
            due = datetime.datetime.now() + datetime.timedelta(seconds=secs)
            items = _load_json(SCHEDULE_FILE, [])
            items.append({
                "kind": "timer",
                "title": title,
                "iso_time": due.isoformat(timespec="seconds"),
                "fired": False,
            })
            _save_json(SCHEDULE_FILE, items)
            if secs >= 60:
                mins = round(secs / 60, 1)
                dur_str = f"{int(mins) if mins.is_integer() else mins} minutes"
            else:
                dur_str = f"{secs} seconds"
            return f"Timer set for {dur_str} for {title}. I'll call out when it's done."

        # --- APPOINTMENT / REMINDER ---
        if action == "add_appointment":
            title = (intent.get("title") or "appointment").strip()
            iso_str = (intent.get("iso_time") or "").strip()
            try:
                due = datetime.datetime.strptime(iso_str[:16], "%Y-%m-%d %H:%M")
            except Exception:
                return f"Got {title}, but what exact date and time should I book it for?"
            items = _load_json(SCHEDULE_FILE, [])
            items.append({
                "kind": "appointment",
                "title": title,
                "iso_time": due.isoformat(timespec="seconds"),
                "fired": False,
            })
            _save_json(SCHEDULE_FILE, items)
            if intent.get("open_gcal", True):
                try:
                    _open_google_calendar_event(title, due)
                except Exception:
                    pass
                return f"Booked {title} for {due.strftime('%A at %I:%M %p')}. I saved a voice reminder and opened Google Calendar so you can hit save."
            return f"Got it?I'll remind you about {title} on {due.strftime('%A at %I:%M %p')}."

        # --- LIST SCHEDULE ---
        if action == "list_schedule":
            items = [i for i in _load_json(SCHEDULE_FILE, []) if not i.get("fired")]
            if not items:
                return "Your schedule is completely clear right now?no upcoming reminders or appointments."
            items.sort(key=lambda x: x.get("iso_time", ""))
            lines = []
            for it in items[:5]:
                dt = datetime.datetime.fromisoformat(it["iso_time"])
                lines.append(f"{it['title']} on {dt.strftime('%A at %I:%M %p')}")
            return "Here is what you have coming up: " + "; ".join(lines) + "."

        # --- SAVE CONTACT / SPELLING ---
        if action == "save_contact":
            name = (intent.get("contact") or "").strip()
            phone = re.sub(r"\D", "", str(intent.get("phone") or ""))
            ig = (intent.get("instagram") or "").strip().lstrip("@")
            alias = (intent.get("alias") or "").strip().lower()
            if not name:
                return "Tell me the contact name you want me to save."
            contacts = _load_json(CONTACTS_FILE, {})
            key = name.lower()
            entry = contacts.get(key, {})
            entry["whatsapp_name"] = name
            if phone:
                entry["phone"] = phone
            if ig:
                entry["instagram"] = ig
            if alias and alias != key:
                aliases = list(entry.get("aliases") or [])
                if alias not in [a.lower() for a in aliases]:
                    aliases.append(alias)
                entry["aliases"] = aliases
            contacts[key] = entry
            _save_json(CONTACTS_FILE, contacts)
            self._last_contact = name
            return f"Saved {name} to your contacts."

        # --- OPEN APP / SITE ---
        if action == "open_app":
            raw_target = (intent.get("target") or "").strip()
            low_t = raw_target.lower()
            cmd = APP_MAP.get(low_t)
            try:
                if cmd:
                    if cmd.startswith("http"):
                        webbrowser.open(cmd)
                    else:
                        os.startfile(cmd)
                elif low_t.startswith("http"):
                    webbrowser.open(raw_target)
                elif "." in low_t and " " not in low_t:
                    webbrowser.open("https://" + raw_target)
                else:
                    subprocess.Popen(f'start "" "{raw_target}"', shell=True)
                self._last_app = raw_target
                self._last_app = raw_target
                return f"Opening {raw_target}."
            except Exception:
                return f"Couldn't launch {raw_target} directly?check if it's installed."

        # --- WEB / YOUTUBE SEARCH ---
        if action == "web_search":
            site = (intent.get("site") or "google").lower()
            q = (intent.get("query") or "").strip()
            if not q:
                return None
            if "youtube" in site:
                webbrowser.open("https://www.youtube.com/results?search_query=" + urllib.parse.quote(q))
                return f"Searching YouTube for {q}."
            webbrowser.open("https://www.google.com/search?q=" + urllib.parse.quote(q))
            return f"Searching Google for {q}."

        return None


def run_instagram_login():
    from playwright.sync_api import sync_playwright
    os.makedirs(BROWSER_PROFILE, exist_ok=True)
    print("Opening Instagram in Fiora's dedicated browser profile...")
    print("Log into your Instagram account, then close the browser window when done.")
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=BROWSER_PROFILE,
            headless=False,
            viewport={"width": 1100, "height": 760},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.instagram.com/accounts/login/")
        try:
            page.wait_for_event("close", timeout=300000)
        except Exception:
            pass
        ctx.close()
    print("Instagram session saved!")


if __name__ == "__main__":
    if "--ig-login" in sys.argv:
        run_instagram_login()
    else:
        print("FioraAgent loaded cleanly.")
