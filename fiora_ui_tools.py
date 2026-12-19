import asyncio
import concurrent.futures
import ctypes
from ctypes import wintypes
import io
import json
import os
import random
import re
import threading
import time

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

ABORT_EVENT = threading.Event()
_GENAI_CLIENTS = {}
_GENAI_LOCK = threading.Lock()
_VISION_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=12)
_VISION_MODELS = ("gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen", "gemini-2.5-flash-lite")


class TaskAbortedByUser(Exception):
    pass


def trigger_abort():
    ABORT_EVENT.set()


def clear_abort():
    ABORT_EVENT.clear()


def is_aborted():
    return ABORT_EVENT.is_set()


def _get_vision_client(api_key):
    with _GENAI_LOCK:
        if api_key not in _GENAI_CLIENTS:
            from google import genai
            from google.genai import types
            try:
                _GENAI_CLIENTS[api_key] = genai.Client(
                    api_key=api_key,
                    http_options=types.HttpOptions(timeout=7500),
                )
            except Exception:
                _GENAI_CLIENTS[api_key] = genai.Client(api_key=api_key)
        return _GENAI_CLIENTS[api_key]


UI_TOOL_NAMES = {
    "launch_desktop_app",
    "click_on_screen",
    "automate_screen_task",
    "type_text",
    "press_keys",
    "scroll_screen",
    "wait_seconds",
}

UI_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "automate_screen_task",
            "description": (
                "Autonomous multi-step screen agent. Runs a continuous see->act->verify loop "
                "(opening apps, waiting for loading screens, clicking game/app buttons, scrolling lists, "
                "typing) until the ENTIRE end-to-end goal is visibly finished."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "goal": {"type": "string", "description": "Clear end-to-end goal describing the final desired screen state."},
                    "max_steps": {"type": "integer", "description": "Max visual steps (default 16, max 25)."},
                },
                "required": ["goal"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "launch_desktop_app",
            "description": "Launch an installed Windows app or Desktop/Start Menu shortcut (.lnk/.url) by name.",
            "parameters": {
                "type": "object",
                "properties": {"app_name": {"type": "string", "description": "App or shortcut name."}},
                "required": ["app_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "click_on_screen",
            "description": "Locate and click a single button, icon, link, or menu item currently visible on screen.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Exact visual description of what to click."},
                    "double_click": {"type": "boolean", "description": "True to double-click (default false)."},
                    "button": {"type": "string", "enum": ["left", "right"], "description": "Mouse button (default 'left')."},
                },
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "type_text",
            "description": "Invisible zero-delay virtual keyboard. Types text instantly into the active window or game.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Exact text to type."},
                    "press_enter": {"type": "boolean", "description": "Press Enter after typing."},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "press_keys",
            "description": "Invisible virtual keyboard for single keys, game keys, and hotkeys (e.g. 'enter', 'esc', 'f11', 'alt+tab', 'ctrl+v').",
            "parameters": {
                "type": "object",
                "properties": {
                    "keys": {"type": "string", "description": "Key name or '+'-joined combo."},
                    "repeat": {"type": "integer", "description": "Press count (1-20, default 1)."},
                },
                "required": ["keys"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scroll_screen",
            "description": "Scroll mouse wheel up or down at the cursor position.",
            "parameters": {
                "type": "object",
                "properties": {
                    "direction": {"type": "string", "enum": ["up", "down"]},
                    "clicks": {"type": "integer", "description": "Scroll notches (1-15, default 5)."},
                },
                "required": ["direction"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "wait_seconds",
            "description": "Wait briefly (0.5 to 10s) for an app or game screen to finish loading.",
            "parameters": {
                "type": "object",
                "properties": {"seconds": {"type": "number", "description": "Seconds to wait (0.5 to 10)."}},
                "required": ["seconds"],
            },
        },
    },
]

_ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_WHEEL = 0x0800


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long), ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_uint32), ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32), ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16), ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32), ("time", ctypes.c_uint32),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_uint32), ("wParamL", ctypes.c_uint16), ("wParamH", ctypes.c_uint16)]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_uint32), ("u", _INPUT_UNION)]


_VK_MAP = {
    "backspace": 0x08, "back": 0x08, "bksp": 0x08, "tab": 0x09,
    "enter": 0x0D, "return": 0x0D, "shift": 0x10, "lshift": 0xA0, "rshift": 0xA1,
    "ctrl": 0x11, "control": 0x11, "lctrl": 0xA2, "rctrl": 0xA3,
    "alt": 0x12, "menu": 0x12, "lalt": 0xA4, "ralt": 0xA5,
    "pause": 0x13, "capslock": 0x14, "caps": 0x14, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "spacebar": 0x20, "pageup": 0x21, "pgup": 0x21,
    "pagedown": 0x22, "pgdn": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "prtsc": 0x2C, "insert": 0x2D, "ins": 0x2D,
    "delete": 0x2E, "del": 0x2E, "win": 0x5B, "windows": 0x5B, "super": 0x5B, "lwin": 0x5B, "rwin": 0x5C,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73,
    "f5": 0x74, "f6": 0x75, "f7": 0x76, "f8": 0x77,
    "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    "slash": 0xBF, "/": 0xBF, "backslash": 0xDC, "\\": 0xDC,
    "minus": 0xBD, "-": 0xBD, "equal": 0xBB, "equals": 0xBB, "=": 0xBB,
    "comma": 0xBC, ",": 0xBC, "period": 0xBE, "dot": 0xBE, ".": 0xBE,
    "semicolon": 0xBA, ";": 0xBA, "quote": 0xDE, "'": 0xDE, "grave": 0xC0, "`": 0xC0, "tilde": 0xC0,
}
_EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0xA3, 0xA5}


def _send_inputs(events):
    if not events:
        return 0
    arr = (_INPUT * len(events))(*events)
    return int(ctypes.windll.user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT)))


def _active_window_title():
    try:
        u32 = ctypes.windll.user32
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return "Desktop"
        length = u32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return "Desktop"
        buf = ctypes.create_unicode_buffer(length + 1)
        u32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip() or "Desktop"
    except Exception:
        return "Desktop"


def _vk_for_token(tok):
    k = tok.strip().lower()
    if k in _VK_MAP:
        return _VK_MAP[k]
    if len(k) == 1:
        o = ord(k)
        if 48 <= o <= 57:
            return o
        if 97 <= o <= 122:
            return o - 32
        res = ctypes.windll.user32.VkKeyScanW(ord(tok[0]))
        if res != -1:
            return res & 0xFF
    return None


def _make_vk_event(vk, keyup=False):
    scan = ctypes.windll.user32.MapVirtualKeyW(vk, 0)
    flags = _KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0
    if keyup:
        flags |= _KEYEVENTF_KEYUP
    inp = _INPUT(type=_INPUT_KEYBOARD)
    inp.ki = _KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def _make_unicode_events(ch):
    if ch == "\n":
        return [_make_vk_event(0x0D, False), _make_vk_event(0x0D, True)]
    if ch == "\t":
        return [_make_vk_event(0x09, False), _make_vk_event(0x09, True)]
    if ch == "\r":
        return []
    out = []
    raw = ch.encode("utf-16-le")
    for i in range(0, len(raw), 2):
        cu = int.from_bytes(raw[i:i + 2], "little")
        d = _INPUT(type=_INPUT_KEYBOARD)
        d.ki = _KEYBDINPUT(wVk=0, wScan=cu, dwFlags=_KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
        u = _INPUT(type=_INPUT_KEYBOARD)
        u.ki = _KEYBDINPUT(wVk=0, wScan=cu, dwFlags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
        out.extend((d, u))
    return out


def type_text(text, press_enter=False):
    if is_aborted():
        return {"aborted": True}
    s = str(text or "")
    events = []
    for ch in s:
        events.extend(_make_unicode_events(ch))
    if press_enter:
        events.extend((_make_vk_event(0x0D, False), _make_vk_event(0x0D, True)))
    if not events:
        return {"error": "Nothing to type."}
    sent = 0
    for i in range(0, len(events), 64):
        sent += _send_inputs(events[i:i + 64])
    return {"typed": s, "press_enter": bool(press_enter), "events_sent": sent}


def press_keys(keys, repeat=1):
    if is_aborted():
        return {"aborted": True}
    raw = (keys or "").strip()
    if not raw:
        return {"error": "No key specified."}
    if "+" in raw:
        tokens = [t.strip() for t in raw.split("+") if t.strip()]
    else:
        parts = raw.split()
        tokens = parts if (len(parts) > 1 and parts[0].lower() in ("ctrl", "control", "alt", "shift", "win", "windows")) else [raw.replace(" ", "")]
    vks = []
    for t in tokens:
        vk = _vk_for_token(t)
        if vk is None:
            return {"error": f"Unknown key: '{t}'"}
        vks.append(vk)
    count = max(1, min(20, int(repeat or 1)))
    sent = 0
    for _ in range(count):
        sent += _send_inputs([_make_vk_event(vk, False) for vk in vks])
        time.sleep(0.015)
        sent += _send_inputs([_make_vk_event(vk, True) for vk in reversed(vks)])
    return {"pressed": "+".join(tokens), "repeat": count, "events_sent": sent}


def scroll_screen(direction="down", clicks=5):
    if is_aborted():
        return {"aborted": True}
    d = (direction or "down").strip().lower()
    n = max(1, min(15, int(clicks or 5)))
    delta = (120 * n) if d == "up" else (-120 * n)
    inp = _INPUT(type=_INPUT_MOUSE)
    inp.mi = _MOUSEINPUT(dx=0, dy=0, mouseData=(delta & 0xFFFFFFFF), dwFlags=_MOUSEEVENTF_WHEEL, time=0, dwExtraInfo=0)
    _send_inputs([inp])
    return {"scrolled": d, "clicks": n}


def wait_seconds(seconds=3.0):
    sec = max(0.08, min(10.0, float(seconds or 3.0)))
    end = time.time() + sec
    while time.time() < end:
        if is_aborted():
            return {"aborted": True}
        time.sleep(min(0.06, max(0.0, end - time.time())))
    return {"waited": round(sec, 2)}


_STOP_WORDS = {"the", "my", "on", "from", "desktop", "app", "application", "shortcut", "icon", "open", "launch"}


def _shortcut_roots():
    home = os.path.expanduser("~")
    roots = [
        (os.path.join(home, "Desktop"), True),
        (os.path.join(home, "OneDrive", "Desktop"), True),
        (r"C:\Users\Public\Desktop", True),
        (os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"), False),
        (os.path.join(os.environ.get("PROGRAMDATA", ""), r"Microsoft\Windows\Start Menu\Programs"), False),
    ]
    return [(p, is_desk) for p, is_desk in roots if p and os.path.isdir(p)]


def find_desktop_shortcuts(app_name):
    raw_q = re.sub(r"[^a-z0-9\s]+", " ", (app_name or "").lower()).strip()
    q_tokens = [t for t in raw_q.split() if t and t not in _STOP_WORDS] or raw_q.split()
    q_clean = " ".join(q_tokens)
    candidates, desktop_names = [], []
    for root, is_desk in _shortcut_roots():
        for dirpath, _, filenames in os.walk(root):
            for fn in filenames:
                if not fn.lower().endswith((".lnk", ".url", ".appref-ms")):
                    continue
                stem = os.path.splitext(fn)[0]
                if is_desk and len(desktop_names) < 25:
                    desktop_names.append(stem)
                s_norm = re.sub(r"[^a-z0-9\s]+", " ", stem.lower()).strip()
                s_tokens = set(s_norm.split())
                score = 0
                if q_clean and s_norm == q_clean:
                    score = 100
                elif q_clean and (q_clean in s_norm or s_norm in q_clean):
                    score = 82
                elif q_tokens:
                    overlap = sum(1 for t in q_tokens if t in s_tokens or any(t in st for st in s_tokens))
                    if overlap:
                        score = int(75 * overlap / len(q_tokens))
                if score > 0 and is_desk:
                    score += 15
                if score >= 50:
                    candidates.append((score, stem, os.path.join(dirpath, fn)))
    candidates.sort(key=lambda x: (-x[0], len(x[1])))
    return candidates, sorted(set(desktop_names))


def launch_desktop_app(app_name):
    matches, desktop_names = find_desktop_shortcuts(app_name)
    if not matches:
        return {"error": f"No Desktop/Start Menu shortcut matched '{app_name}'.", "desktop_shortcuts": desktop_names[:15]}
    score, stem, path = matches[0]
    try:
        os.startfile(path)
        return {"launched": stem, "path": path, "match_score": score}
    except Exception as e:
        return {"error": f"Found '{stem}' but failed to launch: {e}"}


def _focus_hwnd_cleanly(hwnd):
    """Brings target window to foreground across threads so DirectX/UWP receives SendInput."""
    if not hwnd:
        return None
    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    h = wintypes.HWND(int(hwnd))
    prev_fg = u32.GetForegroundWindow()
    if prev_fg == h:
        return prev_fg
    try:
        if u32.IsIconic(h):
            u32.ShowWindow(h, 9)  # SW_RESTORE
        fg_tid = u32.GetWindowThreadProcessId(prev_fg, None) if prev_fg else 0
        cur_tid = k32.GetCurrentThreadId()
        if fg_tid and fg_tid != cur_tid:
            u32.AttachThreadInput(cur_tid, fg_tid, True)
        u32.SetForegroundWindow(h)
        if fg_tid and fg_tid != cur_tid:
            u32.AttachThreadInput(cur_tid, fg_tid, False)
    except Exception:
        pass
    return prev_fg


def _win32_click(px, py, double_click=False, button="left", restore_cursor=True):
    """Fast SendInput click with immediate cursor restoration."""
    u32 = ctypes.windll.user32
    old_pt = wintypes.POINT()
    had_old = bool(restore_cursor and u32.GetCursorPos(ctypes.byref(old_pt)))

    u32.SetCursorPos(int(px), int(py))
    time.sleep(0.015)
    dn_flag = _MOUSEEVENTF_RIGHTDOWN if button == "right" else _MOUSEEVENTF_LEFTDOWN
    up_flag = _MOUSEEVENTF_RIGHTUP if button == "right" else _MOUSEEVENTF_LEFTUP
    for i in range(2 if double_click else 1):
        d = _INPUT(type=_INPUT_MOUSE)
        d.mi = _MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=dn_flag, time=0, dwExtraInfo=0)
        u = _INPUT(type=_INPUT_MOUSE)
        u.mi = _MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=up_flag, time=0, dwExtraInfo=0)
        _send_inputs([d])
        time.sleep(0.02)
        _send_inputs([u])
        if double_click and i == 0:
            time.sleep(0.03)

    if had_old:
        time.sleep(0.01)
        u32.SetCursorPos(old_pt.x, old_pt.y)


def non_intrusive_click(hwnd, rel_x, rel_y, double_click=False, button="left"):
    """
    Saves user cursor, focuses target HWND via AttachThreadInput, sends a fast
    SendInput click at (left + rel_x, top + rel_y), and immediately restores cursor.
    """
    u32 = ctypes.windll.user32
    h = wintypes.HWND(int(hwnd))
    rect = wintypes.RECT()
    if not u32.GetWindowRect(h, ctypes.byref(rect)):
        return False
    _focus_hwnd_cleanly(hwnd)
    time.sleep(0.025)
    _win32_click(rect.left + int(rel_x), rect.top + int(rel_y), double_click=double_click, button=button, restore_cursor=True)
    return True


def _phantom_window_click(hwnd, screen_x, screen_y, double_click=False, button="left"):
    """Background WM_LBUTTONDOWN/UP click for standard Win32 windows without focus change."""
    if not hwnd:
        return False
    u32 = ctypes.windll.user32
    h = wintypes.HWND(int(hwnd))
    pt = wintypes.POINT(int(screen_x), int(screen_y))
    if not u32.ScreenToClient(h, ctypes.byref(pt)):
        return False
    lparam = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
    dn = 0x0204 if button == "right" else 0x0201
    up = 0x0205 if button == "right" else 0x0202
    wparam = 0x0002 if button == "right" else 0x0001
    for _ in range(2 if double_click else 1):
        u32.PostMessageW(h, 0x0200, 0, lparam)
        u32.PostMessageW(h, dn, wparam, lparam)
        time.sleep(0.02)
        u32.PostMessageW(h, up, 0, lparam)
    return True


def capture_window_image(hwnd):
    """Captures a specific window via PrintWindow(PW_RENDERFULLCONTENT). Returns PIL Image or None."""
    if not hwnd:
        return None
    try:
        from PIL import Image
        u32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        h = wintypes.HWND(int(hwnd))
        rect = wintypes.RECT()
        if not u32.GetWindowRect(h, ctypes.byref(rect)):
            return None
        w = rect.right - rect.left
        h_px = rect.bottom - rect.top
        if w < 100 or h_px < 100:
            return None

        hwnd_dc = u32.GetWindowDC(h)
        mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
        bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h_px)
        old_obj = gdi32.SelectObject(mem_dc, bmp)
        ok = u32.PrintWindow(h, mem_dc, 2) or u32.PrintWindow(h, mem_dc, 0)

        class _BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
            ]

        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h_px
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0

        buf = ctypes.create_string_buffer(w * h_px * 4)
        gdi32.GetDIBits(mem_dc, bmp, 0, h_px, buf, ctypes.byref(bmi), 0)

        gdi32.SelectObject(mem_dc, old_obj)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        u32.ReleaseDC(h, hwnd_dc)

        if not ok:
            return None
        img = Image.frombuffer("RGBA", (w, h_px), buf, "raw", "BGRA", 0, 1).convert("RGB")
        extrema = img.getextrema()
        if all(hi <= 5 for (_, hi) in extrema):
            return None
        return img
    except Exception:
        return None


def capture_target_pil(target_hwnd=None):
    """Returns (PIL.Image, (off_x, off_y)) using PrintWindow when valid or full desktop ImageGrab."""
    from PIL import ImageGrab
    if target_hwnd:
        win_img = capture_window_image(target_hwnd)
        if win_img is not None:
            rect = wintypes.RECT()
            ctypes.windll.user32.GetWindowRect(wintypes.HWND(int(target_hwnd)), ctypes.byref(rect))
            return win_img, (rect.left, rect.top)
    return ImageGrab.grab().convert("RGB"), (0, 0)


def win_ocr_find_text(img, query_words):
    """
    Tier-2 fast local OCR (~50-100ms) using Windows 11 built-in WinRT OCR engine
    (if winsdk/winrt is installed). Returns (center_x, center_y, matched_text) or None.
    """
    try:
        try:
            from winsdk.windows.media.ocr import OcrEngine
            from winsdk.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat
            from winsdk.windows.storage.streams import DataWriter
        except ImportError:
            from winrt.windows.media.ocr import OcrEngine
            from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat
            from winrt.windows.storage.streams import DataWriter

        rgba = img.convert("RGBA")
        w, h = rgba.size
        raw = rgba.tobytes()

        async def _run():
            engine = OcrEngine.try_create_from_user_profile_languages()
            if not engine:
                return None
            writer = DataWriter()
            writer.write_bytes(raw)
            buf = writer.detach_buffer()
            sbmp = SoftwareBitmap.create_copy_from_buffer(buf, BitmapPixelFormat.RGBA8, w, h)
            return await engine.recognize_async(sbmp)

        res = asyncio.run(_run())
        if not res:
            return None
        targets = [q.lower().strip() for q in query_words if q.strip()]
        for line in res.lines:
            ltxt = (line.text or "").strip()
            llow = ltxt.lower()
            if any(t in llow for t in targets) and line.words:
                xs = [wd.bounding_rect.x for wd in line.words]
                ys = [wd.bounding_rect.y for wd in line.words]
                x2s = [wd.bounding_rect.x + wd.bounding_rect.width for wd in line.words]
                y2s = [wd.bounding_rect.y + wd.bounding_rect.height for wd in line.words]
                cx = int((min(xs) + max(x2s)) / 2)
                cy = int((min(ys) + max(y2s)) / 2)
                return cx, cy, ltxt
    except Exception:
        return None
    return None


def _encode_jpeg_800(img):
    from PIL import Image
    w, h = img.size
    if w > 800:
        nh = max(1, int(round(h * 800.0 / w)))
        resample = getattr(Image, "Resampling", Image).BILINEAR
        small = img.resize((800, nh), resample)
    else:
        small = img
    buf = io.BytesIO()
    small.save(buf, format="JPEG", quality=55, optimize=False)
    return buf.getvalue(), w, h


def _grab_jpeg(target_hwnd=None):
    img, offset = capture_target_pil(target_hwnd=target_hwnd)
    jb, w, h = _encode_jpeg_800(img)
    return jb, w, h, offset


def _vision_json_call_fresh(capture_fn, prompt, gemini_keys, max_tokens=160):
    """Calls Gemini Vision with jittered backoff and re-captures a fresh frame on every retry."""
    from google.genai import types
    last_err = None
    for attempt in range(3):
        if is_aborted():
            return None, "aborted", (0, 0), (0, 0)
        jpg_bytes, img_w, img_h, offset = capture_fn()
        for model_name in _VISION_MODELS:
            for key in gemini_keys:
                if is_aborted():
                    return None, "aborted", (img_w, img_h), offset
                try:
                    client = _get_vision_client(key)
                    cfg = types.GenerateContentConfig(
                        temperature=0.0,
                        max_output_tokens=max_tokens,
                        response_mime_type="application/json",
                    )
                    contents = [prompt, types.Part.from_bytes(data=jpg_bytes, mime_type="image/jpeg")]
                    resp = _VISION_POOL.submit(
                        client.models.generate_content, model=model_name, contents=contents, config=cfg
                    ).result(timeout=8.5)
                    raw = (getattr(resp, "text", None) or "").strip()
                    m = re.search(r"\{[\s\S]*\}", raw)
                    if m:
                        return json.loads(m.group(0)), None, (img_w, img_h), offset
                    last_err = ValueError(f"Non-JSON from {model_name}: {raw[:70]}")
                except Exception as e:
                    last_err = e
                    el = str(e).lower()
                    if any(k in el for k in ("503", "429", "unavailable", "overloaded", "not_found", "404", "timeout", "timed out")) or isinstance(e, concurrent.futures.TimeoutError):
                        break
        err_s = str(last_err) if last_err else ''
        if type(last_err).__name__ == 'ClientError' and any(c in err_s for c in ('400', '403', '404', 'INVALID_ARGUMENT', 'NOT_FOUND', 'API_KEY')):
            print(f'  [Vision] non-retryable ClientError (skipping retries): {err_s[:120]}')
            break
        if attempt < 1 and not is_aborted():
            delay = 0.5 + random.uniform(0.05, 0.2)
            print(f'  [Vision] transient blip ({type(last_err).__name__}: {err_s[:90]}), retrying in {delay:.1f}s...')
            wait_seconds(delay)
    err_txt = f"{type(last_err).__name__}: {str(last_err)[:110]}" if last_err else "empty response"
    return None, err_txt, (0, 0), (0, 0)


def _try_uia_click(target, double_click=False, button="left"):
    fg_low = _active_window_title().lower()
    if any(g in fg_low for g in ("minecraft", "flarial", "roblox", "valorant")):
        return None
    try:
        import uiautomation as uia
    except Exception:
        return None
    q_norm = re.sub(r"[^a-z0-9\s]+", " ", (target or "").lower()).strip()
    stop = {"the", "a", "an", "button", "icon", "item", "menu", "link", "tab", "click", "on", "in", "top", "left", "right", "bottom"}
    q_tokens = [t for t in q_norm.split() if t and t not in stop] or q_norm.split()
    q_clean = " ".join(q_tokens)
    if not q_clean:
        return None
    interactive = {
        "ButtonControl", "MenuItemControl", "TabItemControl", "ListItemControl",
        "HyperlinkControl", "EditControl", "CheckBoxControl", "RadioButtonControl",
        "TreeItemControl", "ComboBoxControl",
    }
    try:
        with uia.UIAutomationInitializerInThread():
            root = uia.GetForegroundControl()
            if not root:
                return None
            deadline = time.perf_counter() + 0.14
            queue_nodes = [(root, 0)]
            best, best_score, visited = None, 0, 0
            while queue_nodes and visited < 150 and time.perf_counter() < deadline:
                ctrl, depth = queue_nodes.pop(0)
                visited += 1
                try:
                    name = (ctrl.Name or "").strip()
                    ctype = getattr(ctrl, "ControlTypeName", "")
                except Exception:
                    continue
                if name:
                    n_norm = re.sub(r"[^a-z0-9\s]+", " ", name.lower()).strip()
                    if n_norm:
                        n_tokens = set(n_norm.split())
                        score = 0
                        if n_norm == q_clean:
                            score = 100
                        elif q_clean in n_norm:
                            score = 84
                        elif n_norm in q_clean and len(n_norm) >= 3:
                            score = 72
                        elif q_tokens and all(t in n_tokens for t in q_tokens):
                            score = 78
                        if score > 0 and ctype in interactive:
                            score += 12
                        if score >= 82 and score > best_score:
                            try:
                                rect = ctrl.BoundingRectangle
                                if rect and (rect.right - rect.left) > 4 and (rect.bottom - rect.top) > 4:
                                    best_score = score
                                    best = (name, (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
                                    if best_score >= 110:
                                        break
                            except Exception:
                                pass
                if depth < 5:
                    try:
                        for ch in ctrl.GetChildren():
                            queue_nodes.append((ch, depth + 1))
                    except Exception:
                        pass
            if best:
                lbl, px, py = best
                _win32_click(px, py, double_click=bool(double_click), button=(button or "left"), restore_cursor=True)
                return {"clicked": lbl, "pixel": [px, py], "method": "local_uia", "button": button or "left"}
    except Exception:
        return None
    return None


def click_on_screen(target, double_click=False, button="left", gemini_keys=None, target_hwnd=None, phantom=False):
    if is_aborted():
        return {"aborted": True}
    if not phantom:
        uia_hit = _try_uia_click(target, double_click=double_click, button=button)
        if uia_hit is not None:
            return uia_hit

    # Tier 2: Try fast local WinRT OCR before calling cloud vision
    pil_img, (off_x, off_y) = capture_target_pil(target_hwnd=target_hwnd)
    ocr_hit = win_ocr_find_text(pil_img, [target])
    if ocr_hit is not None:
        cx, cy, matched = ocr_hit
        px, py = off_x + cx, off_y + cy
        if target_hwnd:
            non_intrusive_click(target_hwnd, cx, cy, double_click=bool(double_click), button=(button or "left"))
        else:
            _win32_click(px, py, double_click=bool(double_click), button=(button or "left"), restore_cursor=True)
        return {"clicked": matched, "pixel": [px, py], "method": "local_win_ocr"}

    if not gemini_keys:
        return {"error": "No Gemini API key available for screen clicking."}

    prompt = (
        f"Locate the exact UI element to click: {target!r}.\n"
        'Return ONLY JSON: {"found": true, "x": <0-1000>, "y": <0-1000>, "label": "name"} '
        'or {"found": false, "reason": "why"}.'
    )
    data, err, (img_w, img_h), (off_x, off_y) = _vision_json_call_fresh(
        lambda: _grab_jpeg(target_hwnd=target_hwnd), prompt, gemini_keys, max_tokens=110
    )
    if err == "aborted":
        return {"aborted": True}
    if err or not isinstance(data, dict):
        return {"error": f"Screen click failed ({err})"}
    if not data.get("found"):
        return {"error": f"Could not see '{target}' on screen: {data.get('reason', 'not visible')}"}

    nx = max(0, min(1000, int(round(float(data["x"])))))
    ny = max(0, min(1000, int(round(float(data["y"])))))
    rel_x = int(round(nx / 1000.0 * img_w))
    rel_y = int(round(ny / 1000.0 * img_h))
    px = off_x + rel_x
    py = off_y + rel_y

    if target_hwnd:
        non_intrusive_click(target_hwnd, rel_x, rel_y, double_click=bool(double_click), button=(button or "left"))
        return {"clicked": data.get("label") or target, "pixel": [px, py], "method": "vision_cursor_restore"}

    _win32_click(px, py, double_click=bool(double_click), button=(button or "left"), restore_cursor=True)
    return {"clicked": data.get("label") or target, "pixel": [px, py], "button": button or "left"}


def automate_screen_task(goal, max_steps=16, gemini_keys=None, target_hwnd=None, background_mode=False):
    try:
        from fiora_monitor import set_monitor_paused
    except Exception:
        set_monitor_paused = lambda _x: None
    set_monitor_paused(True)
    try:
        return _run_automate_screen_task(
            goal,
            max_steps=max_steps,
            gemini_keys=gemini_keys,
            target_hwnd=target_hwnd,
            background_mode=background_mode,
        )
    finally:
        set_monitor_paused(False)


def _run_automate_screen_task(goal, max_steps=16, gemini_keys=None, target_hwnd=None, background_mode=False):
    from fiora_sys_tools import open_any_app

    if not gemini_keys:
        return {"error": "No Gemini API key available for screen automation."}

    steps_limit = max(3, min(25, int(max_steps or 16)))
    history = []

    for step in range(1, steps_limit + 1):
        if is_aborted():
            return {"aborted": True, "steps_taken": step - 1}

        if target_hwnd and not ctypes.windll.user32.IsWindow(wintypes.HWND(int(target_hwnd))):
            return {"error": "Target window was closed.", "steps_taken": step - 1}

        win_title = _active_window_title()
        hist_txt = "\n".join(f"- {h}" for h in history[-6:]) if history else "None yet."

        prompt = (
            f"You are a fast desktop UI agent executing ONE next action toward this goal:\n"
            f"GOAL: {goal}\n"
            f"Active window: {win_title}\n"
            f"Step {step} of {steps_limit}. Recent actions:\n{hist_txt}\n\n"
            "Rules:\n"
            "- Coordinates x, y are integers 0-1000 at the exact CENTER of the button.\n"
            "- If loading (splash screen, loading bar, Mojang logo), use action='wait' with seconds=2.\n"
            "- Return action='done' immediately as soon as the GOAL is visibly complete.\n"
            "- Never repeat an already-completed step.\n\n"
            "Return ONLY valid JSON matching one of:\n"
            '{"action":"click","x":500,"y":500,"reason":"click Play"}\n'
            '{"action":"double_click","x":500,"y":500,"reason":"open item"}\n'
            '{"action":"scroll","direction":"down","clicks":6,"x":500,"y":500,"reason":"scroll list"}\n'
            '{"action":"type","text":"hello","press_enter":true,"reason":"type text"}\n'
            '{"action":"key","keys":"enter","reason":"press enter"}\n'
            '{"action":"open_app","app_name":"Flarial","reason":"launch app"}\n'
            '{"action":"wait","seconds":2,"reason":"loading"}\n'
            '{"action":"done","reason":"goal complete"}\n'
            '{"action":"fail","reason":"explain blocker"}'
        )

        decision, err, (img_w, img_h), (off_x, off_y) = _vision_json_call_fresh(
            lambda: _grab_jpeg(target_hwnd=target_hwnd), prompt, gemini_keys, max_tokens=150
        )
        if err == "aborted":
            return {"aborted": True, "steps_taken": step - 1}
        if err or not isinstance(decision, dict):
            return {"error": f"Screen automation vision failed at step {step}: {err}", "steps_taken": step - 1}

        act = str(decision.get("action") or "").strip().lower()
        reason = str(decision.get("reason") or act).strip()
        print(f"  [Auto {step}/{steps_limit}] {act}: {reason}")

        if act == "done":
            return {"automation_done": True, "summary": reason, "steps_taken": step - 1}
        if act == "fail":
            return {"error": reason, "steps_taken": step - 1}

        if act in ("click", "double_click"):
            nx = max(0, min(1000, int(round(float(decision.get("x", 500))))))
            ny = max(0, min(1000, int(round(float(decision.get("y", 500))))))
            rel_x = int(round(nx / 1000.0 * img_w))
            rel_y = int(round(ny / 1000.0 * img_h))
            px = off_x + rel_x
            py = off_y + rel_y

            if target_hwnd:
                non_intrusive_click(target_hwnd, rel_x, rel_y, double_click=(act == "double_click"))
            else:
                _win32_click(px, py, double_click=(act == "double_click"), restore_cursor=True)

            history.append(f"{act} ({nx},{ny}): {reason}")
            wait_seconds(0.18)
        elif act == "scroll":
            if "x" in decision and "y" in decision:
                px = off_x + int(round(max(0, min(1000, float(decision["x"]))) / 1000.0 * img_w))
                py = off_y + int(round(max(0, min(1000, float(decision["y"]))) / 1000.0 * img_h))
                old_pt = wintypes.POINT()
                ctypes.windll.user32.GetCursorPos(ctypes.byref(old_pt))
                ctypes.windll.user32.SetCursorPos(px, py)
                time.sleep(0.015)
                scroll_screen(str(decision.get("direction") or "down"), clicks=int(decision.get("clicks") or 6))
                ctypes.windll.user32.SetCursorPos(old_pt.x, old_pt.y)
            else:
                scroll_screen(str(decision.get("direction") or "down"), clicks=int(decision.get("clicks") or 6))
            history.append(f"scroll: {reason}")
            wait_seconds(0.18)
        elif act == "type":
            type_text(decision.get("text", ""), press_enter=bool(decision.get("press_enter", False)))
            history.append(f"type: {reason}")
            wait_seconds(0.18)
        elif act == "key":
            if target_hwnd:
                _focus_hwnd_cleanly(target_hwnd)
            press_keys(decision.get("keys", "enter"))
            history.append(f"key {decision.get('keys')}: {reason}")
            wait_seconds(0.18)
        elif act == "open_app":
            app_n = str(decision.get("app_name") or "").strip()
            res = open_any_app(app_n)
            history.append(f"open_app({app_n}) -> {res.get('launched') or res.get('error')}")
            wait_seconds(1.2)
        elif act == "wait":
            sec = max(0.8, min(5.0, float(decision.get("seconds") or 2.0)))
            history.append(f"wait {sec}s: {reason}")
            wait_seconds(sec)
        else:
            history.append(f"unknown({act}): {reason}")
            wait_seconds(0.2)

    return {"error": f"Reached {steps_limit} steps before finishing: {history[-1] if history else 'no actions'}", "steps_taken": steps_limit}


def execute_ui_tool(fn_name, fn_args, gemini_keys=None):
    if fn_name == "automate_screen_task":
        return automate_screen_task(
            fn_args.get("goal", ""),
            max_steps=int(fn_args.get("max_steps", 16)),
            gemini_keys=gemini_keys,
        )
    if fn_name == "launch_desktop_app":
        return launch_desktop_app(fn_args.get("app_name", ""))
    if fn_name == "click_on_screen":
        return click_on_screen(
            fn_args.get("target", ""),
            double_click=bool(fn_args.get("double_click", False)),
            button=fn_args.get("button", "left"),
            gemini_keys=gemini_keys,
        )
    if fn_name == "type_text":
        return type_text(fn_args.get("text", ""), press_enter=bool(fn_args.get("press_enter", False)))
    if fn_name == "press_keys":
        return press_keys(fn_args.get("keys", ""), repeat=int(fn_args.get("repeat", 1)))
    if fn_name == "scroll_screen":
        return scroll_screen(fn_args.get("direction", "down"), clicks=int(fn_args.get("clicks", 5)))
    if fn_name == "wait_seconds":
        return wait_seconds(fn_args.get("seconds", 3.0))
    return {"error": f"Unknown UI tool: {fn_name}"}
