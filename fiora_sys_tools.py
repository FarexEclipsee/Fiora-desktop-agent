import ctypes
import json
import os
import re
import shutil
import subprocess
import threading
import time
import winreg

SYS_TOOL_NAMES = {
    "open_any_app",
    "open_windows_settings",
    "change_windows_setting",
    "power_control",
}

SYS_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "open_any_app",
            "description": (
                "Instantly launch ANY installed Windows app?Desktop apps, Microsoft Store/UWP apps, "
                "Chrome/Edge PWAs, games, or Windows utilities (e.g. 'Spotify', 'Google Gemini', "
                "'WhatsApp', 'Calculator', 'Task Manager', 'VS Code', 'Minecraft', 'Discord')."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "app_name": {
                        "type": "string",
                        "description": "Name of the app or program to launch.",
                    }
                },
                "required": ["app_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_windows_settings",
            "description": (
                "Open any Windows Settings page instantly (e.g. 'home', 'wifi', 'bluetooth', "
                "'display', 'sound', 'battery', 'storage', 'apps', 'default apps', 'startup', "
                "'personalization', 'colors', 'themes', 'update', 'privacy', 'microphone', "
                "'camera', 'gaming', 'notifications', 'time', 'vpn', 'airplane', 'hotspot', "
                "'accounts', 'about', 'taskbar', 'security', 'night light', 'control panel')."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "page": {
                        "type": "string",
                        "description": "Settings section name or raw ms-settings: URI.",
                    }
                },
                "required": ["page"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "change_windows_setting",
            "description": (
                "Directly change a Windows system setting: volume (0-100, mute, unmute, up, down), "
                "brightness (0-100), dark_mode (on/off), wifi (on/off, requires Admin), "
                "power_plan (balanced/high_performance/power_saver), or open toggle page for "
                "bluetooth/night_light/airplane_mode."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "setting": {
                        "type": "string",
                        "enum": [
                            "volume",
                            "brightness",
                            "dark_mode",
                            "wifi",
                            "power_plan",
                            "bluetooth",
                            "night_light",
                            "airplane_mode",
                        ],
                    },
                    "value": {
                        "type": "string",
                        "description": "Target value, e.g. '60', 'on', 'off', 'mute', 'high_performance'.",
                    },
                },
                "required": ["setting", "value"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "power_control",
            "description": (
                "Control PC power state: lock, sleep, hibernate, shutdown, restart, or cancel "
                "(aborts a pending shutdown/restart)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["lock", "sleep", "hibernate", "shutdown", "restart", "cancel"],
                    },
                    "immediate": {
                        "type": "boolean",
                        "description": "Set true ONLY if the user explicitly asks to shut down/restart immediately with no countdown.",
                    },
                },
                "required": ["action"],
            },
        },
    },
]

SETTINGS_URIS = {
    "home": "ms-settings:",
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "wifi": "ms-settings:network-wifi",
    "wi-fi": "ms-settings:network-wifi",
    "network": "ms-settings:network-status",
    "internet": "ms-settings:network-status",
    "ethernet": "ms-settings:network-ethernet",
    "vpn": "ms-settings:network-vpn",
    "airplane": "ms-settings:network-airplanemode",
    "airplane mode": "ms-settings:network-airplanemode",
    "hotspot": "ms-settings:network-mobilehotspot",
    "proxy": "ms-settings:network-proxy",
    "bluetooth": "ms-settings:bluetooth",
    "devices": "ms-settings:connecteddevices",
    "printers": "ms-settings:printers",
    "mouse": "ms-settings:mousetouchpad",
    "touchpad": "ms-settings:devices-touchpad",
    "display": "ms-settings:display",
    "screen": "ms-settings:display",
    "monitor": "ms-settings:display",
    "brightness": "ms-settings:display",
    "night light": "ms-settings:nightlight",
    "sound": "ms-settings:sound",
    "audio": "ms-settings:sound",
    "volume": "ms-settings:apps-volume",
    "notifications": "ms-settings:notifications",
    "focus": "ms-settings:quiethours",
    "power": "ms-settings:powersleep",
    "sleep": "ms-settings:powersleep",
    "battery": "ms-settings:batterysaver",
    "storage": "ms-settings:storagesense",
    "about": "ms-settings:about",
    "system": "ms-settings:about",
    "apps": "ms-settings:appsfeatures",
    "installed apps": "ms-settings:appsfeatures",
    "default apps": "ms-settings:defaultapps",
    "startup": "ms-settings:startupapps",
    "startup apps": "ms-settings:startupapps",
    "personalization": "ms-settings:personalization",
    "background": "ms-settings:personalization-background",
    "wallpaper": "ms-settings:personalization-background",
    "colors": "ms-settings:colors",
    "theme": "ms-settings:themes",
    "themes": "ms-settings:themes",
    "lock screen": "ms-settings:lockscreen",
    "taskbar": "ms-settings:taskbar",
    "start menu": "ms-settings:personalization-start",
    "accounts": "ms-settings:yourinfo",
    "sign in": "ms-settings:signinoptions",
    "time": "ms-settings:dateandtime",
    "date": "ms-settings:dateandtime",
    "language": "ms-settings:regionlanguage",
    "gaming": "ms-settings:gaming-gamemode",
    "game mode": "ms-settings:gaming-gamemode",
    "accessibility": "ms-settings:easeofaccess",
    "privacy": "ms-settings:privacy",
    "microphone": "ms-settings:privacy-microphone",
    "mic": "ms-settings:privacy-microphone",
    "camera": "ms-settings:privacy-webcam",
    "location": "ms-settings:privacy-location",
    "security": "ms-settings:windowsdefender",
    "defender": "ms-settings:windowsdefender",
    "update": "ms-settings:windowsupdate",
    "windows update": "ms-settings:windowsupdate",
    "recovery": "ms-settings:recovery",
    "developer": "ms-settings:developers",
    "clipboard": "ms-settings:clipboard",
}

BUILTIN_APPS = [
    ("notepad", "cmd", "notepad.exe"),
    ("calculator", "cmd", "calc.exe"),
    ("calc", "cmd", "calc.exe"),
    ("paint", "cmd", "mspaint.exe"),
    ("task manager", "cmd", "taskmgr.exe"),
    ("control panel", "cmd", "control.exe"),
    ("file explorer", "cmd", "explorer.exe"),
    ("explorer", "cmd", "explorer.exe"),
    ("command prompt", "cmd", "cmd.exe"),
    ("cmd", "cmd", "cmd.exe"),
    ("powershell", "cmd", "powershell.exe"),
    ("terminal", "cmd", "wt.exe"),
    ("windows terminal", "cmd", "wt.exe"),
    ("snipping tool", "uri", "ms-screenclip:"),
    ("settings", "uri", "ms-settings:"),
    ("device manager", "cmd", "devmgmt.msc"),
    ("registry editor", "cmd", "regedit.exe"),
    ("run", "cmd", "explorer.exe shell:::{2559a1f3-21d7-11d4-bdaf-00c04f60b9f0}"),
]

_STOP_WORDS = {"the", "my", "on", "from", "desktop", "app", "application", "program", "shortcut", "icon", "please"}
_CACHE_LOCK = threading.Lock()
_APP_CACHE = []
_CACHE_BUILT = False


def _norm(text):
    return re.sub(r"[^a-z0-9\s]+", " ", (text or "").lower()).strip()


def _scan_fast_sources():
    entries = []
    seen = set()

    def add(name, kind, target, bonus=0):
        n = _norm(name)
        key = (n, target.lower())
        if n and key not in seen:
            seen.add(key)
            entries.append({"name": name, "norm": n, "tokens": set(n.split()), "kind": kind, "target": target, "bonus": bonus})

    for name, kind, target in BUILTIN_APPS:
        add(name, kind, target, bonus=5)

    # 1. Desktop & Start Menu shortcuts (.lnk, .url, .appref-ms)
    home = os.path.expanduser("~")
    roots = [
        (os.path.join(home, "Desktop"), 18),
        (os.path.join(home, "OneDrive", "Desktop"), 18),
        (r"C:\Users\Public\Desktop", 16),
        (os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"), 10),
        (os.path.join(os.environ.get("PROGRAMDATA", ""), r"Microsoft\Windows\Start Menu\Programs"), 10),
    ]
    for root, bonus in roots:
        if not root or not os.path.isdir(root):
            continue
        for dp, _, files in os.walk(root):
            for fn in files:
                if fn.lower().endswith((".lnk", ".url", ".appref-ms")):
                    stem = os.path.splitext(fn)[0]
                    if "uninstall" in stem.lower():
                        continue
                    add(stem, "path", os.path.join(dp, fn), bonus=bonus)

    # 2. Windows App Paths Registry (instant <15ms scan)
    subkey = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, subkey) as k:
                i = 0
                while True:
                    try:
                        exe_name = winreg.EnumKey(k, i)
                        i += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(k, exe_name) as ek:
                            val, _ = winreg.QueryValueEx(ek, "")
                            if val:
                                p = os.path.expandvars(str(val).strip().strip('"'))
                                if os.path.exists(p):
                                    add(os.path.splitext(exe_name)[0], "path", p, bonus=8)
                    except OSError:
                        pass
        except OSError:
            pass

    return entries


def _scan_start_apps():
    """Fetches every Win32 + Microsoft Store/UWP app & PWA via Get-StartApps."""
    entries = []
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
            stderr=subprocess.DEVNULL,
            timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).decode("utf-8", errors="ignore").strip()
        if not out:
            return entries
        data = json.loads(out)
        if isinstance(data, dict):
            data = [data]
        for item in data:
            name = (item.get("Name") or "").strip()
            appid = (item.get("AppID") or "").strip()
            if name and appid and "uninstall" not in name.lower():
                n = _norm(name)
                if n:
                    entries.append({
                        "name": name,
                        "norm": n,
                        "tokens": set(n.split()),
                        "kind": "appid",
                        "target": appid,
                        "bonus": 12,
                    })
    except Exception:
        pass
    return entries


def _rebuild_cache():
    global _APP_CACHE, _CACHE_BUILT
    fast = _scan_fast_sources()
    with _CACHE_LOCK:
        _APP_CACHE = fast
    uwp = _scan_start_apps()
    with _CACHE_LOCK:
        _APP_CACHE = fast + uwp
        _CACHE_BUILT = True


def warm_app_index():
    """Call once at startup; builds full Windows app index in background (<1s)."""
    threading.Thread(target=_rebuild_cache, daemon=True).start()


def _match_app(app_name):
    with _CACHE_LOCK:
        cache = list(_APP_CACHE)
    if not cache:
        _rebuild_cache()
        with _CACHE_LOCK:
            cache = list(_APP_CACHE)

    raw_q = _norm(app_name)
    q_tokens = [t for t in raw_q.split() if t and t not in _STOP_WORDS] or raw_q.split()
    q_clean = " ".join(q_tokens)
    if not q_clean:
        return None, 0

    best = None
    best_score = 0
    for item in cache:
        sn = item["norm"]
        st = item["tokens"]
        score = 0
        if sn == q_clean:
            score = 100
        elif q_clean in sn:
            score = 86 if sn.startswith(q_clean) else 80
        elif sn in q_clean and len(sn) >= 3:
            score = 72
        elif q_tokens:
            hits = sum(1 for t in q_tokens if t in st or any(tok.startswith(t) for tok in st))
            if hits == len(q_tokens):
                score = 78
            elif hits > 0:
                score = int(65 * hits / len(q_tokens))
        if score > 0:
            total = score + item.get("bonus", 0)
            if total > best_score or (total == best_score and best and len(sn) < len(best["norm"])):
                best_score = total
                best = item
    return best, best_score


def open_any_app(app_name):
    match, score = _match_app(app_name)
    if match and score >= 62:
        try:
            kind, target = match["kind"], match["target"]
            if kind == "appid":
                subprocess.Popen(
                    ["explorer.exe", f"shell:AppsFolder\\{target}"],
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            elif kind in ("path", "uri"):
                os.startfile(target)
            else:
                subprocess.Popen(target, shell=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return {"launched": match["name"], "method": kind, "score": score}
        except Exception as e:
            return {"error": f"Matched '{match['name']}' but failed to open it: {e}"}

    # Direct PATH executable fallback
    exe = shutil.which(app_name.strip()) or shutil.which(f"{app_name.strip()}.exe")
    if exe:
        try:
            os.startfile(exe)
            return {"launched": os.path.basename(exe), "method": "path", "score": 90}
        except Exception as e:
            return {"error": str(e)}

    return {"error": f"Couldn't find an installed app matching '{app_name}'."}


def open_windows_settings(page):
    raw = (page or "home").strip().lower()
    if raw.startswith("ms-settings:"):
        uri = raw
        label = raw
    elif "control panel" in raw:
        subprocess.Popen(["control.exe"], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return {"opened_setting": "Control Panel"}
    else:
        clean = re.sub(r"\b(windows|open|go to|show|page|settings?)\b", "", raw).strip() or "home"
        uri = SETTINGS_URIS.get(clean) or SETTINGS_URIS.get(raw)
        label = clean
        if not uri:
            for k, v in SETTINGS_URIS.items():
                if k in clean or clean in k:
                    uri, label = v, k
                    break
        if not uri:
            uri, label = "ms-settings:", "Windows Settings"
    try:
        os.startfile(uri)
        return {"opened_setting": label, "uri": uri}
    except Exception as e:
        return {"error": f"Failed to open settings ({uri}): {e}"}


def _tap_vk(vk, count=1):
    u32 = ctypes.windll.user32
    for _ in range(count):
        u32.keybd_event(vk, 0, 0, 0)
        u32.keybd_event(vk, 0, 2, 0)


def _is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def change_windows_setting(setting, value):
    s = (setting or "").strip().lower()
    v = (value or "").strip().lower()

    if s == "volume":
        if v in ("mute", "unmute", "toggle"):
            _tap_vk(0xAD, 1)
            return {"changed": "volume", "value": v}
        if v in ("up", "louder", "increase"):
            _tap_vk(0xAF, 5)
            return {"changed": "volume", "value": "+10%"}
        if v in ("down", "quieter", "decrease", "lower"):
            _tap_vk(0xAE, 5)
            return {"changed": "volume", "value": "-10%"}
        m = re.search(r"\d{1,3}", v)
        if m:
            pct = max(0, min(100, int(m.group(0))))
            _tap_vk(0xAE, 50)
            _tap_vk(0xAF, int(round(pct / 2.0)))
            return {"changed": "volume", "value": f"{pct}%"}
        return {"error": f"Unrecognized volume value: {value}"}

    if s == "brightness":
        m = re.search(r"\d{1,3}", v)
        if not m:
            return {"error": f"Give a brightness number 0-100, got '{value}'."}
        pct = max(0, min(100, int(m.group(0))))
        cmd = f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1,{pct})"
        r = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", cmd],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if r.returncode == 0:
            return {"changed": "brightness", "value": f"{pct}%"}
        return {"error": "Brightness control isn't supported on this display (external monitor or WMI blocked)."}

    if s == "dark_mode":
        enable_dark = v in ("on", "true", "1", "dark", "enable", "enabled")
        val = 0 if enable_dark else 1
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, val)
                winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, val)
            ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "ImmersiveColorSet", 2, 1000, None)
            return {"changed": "dark_mode", "value": "on" if enable_dark else "off"}
        except Exception as e:
            return {"error": f"Failed to toggle theme: {e}"}

    if s == "wifi":
        state = "enabled" if v in ("on", "true", "1", "enable", "enabled") else "disabled"
        r = subprocess.run(
            ["netsh", "interface", "set", "interface", "Wi-Fi", f"admin={state}"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if r.returncode == 0:
            return {"changed": "wifi", "value": state}
        os.startfile("ms-settings:network-wifi")
        if not _is_admin():
            return {"opened_setting": "Wi-Fi", "note": "Run Fiora as Administrator to toggle Wi-Fi silently; opened Wi-Fi settings instead."}
        return {"error": (r.stderr or r.stdout or "Could not toggle Wi-Fi").strip()}

    if s == "power_plan":
        plans = {
            "balanced": "381b4222-f694-41f0-9685-ff5bb260df2e",
            "high_performance": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
            "high": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
            "performance": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
            "power_saver": "a1841308-3541-4fab-bc81-f71556f20b4a",
            "saver": "a1841308-3541-4fab-bc81-f71556f20b4a",
        }
        guid = plans.get(v)
        if not guid:
            return {"error": "Power plan must be balanced, high_performance, or power_saver."}
        r = subprocess.run(
            ["powercfg", "/setactive", guid],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if r.returncode == 0:
            return {"changed": "power_plan", "value": v}
        return {"error": (r.stderr or "That power plan isn't enabled on this PC.").strip()}

    if s in ("bluetooth", "night_light", "airplane_mode"):
        uri_map = {
            "bluetooth": "ms-settings:bluetooth",
            "night_light": "ms-settings:nightlight",
            "airplane_mode": "ms-settings:network-airplanemode",
        }
        os.startfile(uri_map[s])
        return {"opened_setting": s, "note": f"Opened {s.replace('_', ' ')} settings page."}

    return {"error": f"Unsupported setting: {setting}"}


def power_control(action, immediate=False):
    a = (action or "").strip().lower()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    if a == "lock":
        ctypes.windll.user32.LockWorkStation()
        return {"power_action": "locked"}
    if a == "sleep":
        threading.Timer(0.6, lambda: ctypes.windll.powrprof.SetSuspendState(0, 0, 0)).start()
        return {"power_action": "sleeping"}
    if a == "hibernate":
        subprocess.Popen(["shutdown", "/h"], creationflags=flags)
        return {"power_action": "hibernating"}
    if a == "cancel":
        r = subprocess.run(["shutdown", "/a"], capture_output=True, text=True, creationflags=flags)
        return {"power_action": "cancelled" if r.returncode == 0 else "no_shutdown_pending"}
    if a in ("shutdown", "restart"):
        delay = 1 if immediate else 15
        flag = "/s" if a == "shutdown" else "/r"
        subprocess.Popen(["shutdown", flag, "/t", str(delay)], creationflags=flags)
        return {"power_action": a, "delay_sec": delay}

    return {"error": f"Unknown power action: {action}"}


def execute_sys_tool(fn_name, fn_args):
    if fn_name == "open_any_app":
        return open_any_app(fn_args.get("app_name", ""))
    if fn_name == "open_windows_settings":
        return open_windows_settings(fn_args.get("page", "home"))
    if fn_name == "change_windows_setting":
        return change_windows_setting(fn_args.get("setting", ""), fn_args.get("value", ""))
    if fn_name == "power_control":
        return power_control(fn_args.get("action", ""), immediate=bool(fn_args.get("immediate", False)))
    return {"error": f"Unknown system tool: {fn_name}"}


def try_instant_sys_command(user_text):
    """Sub-second local router (<0.1s) for clear single-intent OS commands before calling Gemini."""
    t = re.sub(r"^(?:hey\s+fiora|fiora|please|can you|could you)\s*,?\s*", "", (user_text or "").strip(), flags=re.I)
    t = t.rstrip(".!?").strip()
    low = t.lower()

    # 0. Instant invisible keyboard & scroll (<0.05s, zero LLM latency)
    m_type = re.fullmatch(r"type\s+(?!of\b)(.+?)(?:\s+and\s+(?:press|hit)\s+enter)?", t, flags=re.I)
    if m_type:
        from fiora_ui_tools import type_text as _type_text
        want_enter = bool(re.search(r"\s+and\s+(?:press|hit)\s+enter$", t, flags=re.I))
        txt = m_type.group(1).strip()
        if txt:
            _type_text(txt, press_enter=want_enter)
            return ("Typed it and hit enter." if want_enter else "Typed it."), "Instant Keyboard"

    m_key = re.fullmatch(r"(?:press|hit)\s+([a-z0-9_+\-\s]{1,24})", low)
    if m_key:
        from fiora_ui_tools import press_keys as _press_keys
        res = _press_keys(m_key.group(1).strip())
        if res.get("pressed"):
            return f"Pressed {res['pressed']}.", "Instant Keyboard"

    m_scr = re.fullmatch(r"scroll\s+(up|down)(?:\s+(\d{1,2}))?", low)
    if m_scr:
        from fiora_ui_tools import scroll_screen as _scroll_screen
        _scroll_screen(m_scr.group(1), clicks=int(m_scr.group(2) or 5))
        return f"Scrolled {m_scr.group(1)}.", "Instant Keyboard"

    # Let Gemini handle compound commands ("close chrome and open...")
    if any(sep in low for sep in (" and ", " then ", " also ")):
        return None

    # 1. Power commands
    if re.fullmatch(r"cancel\s+(?:the\s+)?(?:shut\s*down|restart|reboot)", low):
        res = power_control("cancel")
        msg = "Shutdown canceled." if res.get("power_action") == "cancelled" else "No shutdown was scheduled."
        return msg, "Instant OS"
    if re.fullmatch(r"lock(?:\s+(?:my\s+)?(?:pc|computer|laptop|screen))?", low):
        power_control("lock")
        return "Locked your PC.", "Instant OS"
    if re.fullmatch(r"(?:put\s+(?:my\s+)?(?:pc|computer|laptop)\s+to\s+)?sleep(?:\s+(?:my\s+)?(?:pc|computer|laptop))?", low) and "fiora" not in low and "go sleep" not in low:
        power_control("sleep")
        return "Putting your PC to sleep.", "Instant OS"
    m_pwr = re.fullmatch(r"(shut\s*down|power\s*off|turn\s*off|restart|reboot)(?:\s+(?:my\s+)?(?:pc|computer|laptop))?(?:\s+(now|immediately))?", low)
    if m_pwr:
        act = "restart" if m_pwr.group(1) in ("restart", "reboot") else "shutdown"
        imm = bool(m_pwr.group(2))
        power_control(act, immediate=imm)
        if imm:
            return f"{'Restarting' if act == 'restart' else 'Shutting down'} right now.", "Instant OS"
        return f"{'Restarting' if act == 'restart' else 'Shutting down'} in 15 seconds. Say cancel shutdown to stop it.", "Instant OS"

    # 2. Direct setting changes
    m_vol = re.fullmatch(r"(?:set\s+)?volume(?:\s+to)?\s+(\d{1,3})%?", low)
    if m_vol:
        res = change_windows_setting("volume", m_vol.group(1))
        return f"Volume set to {res.get('value')}.", "Instant OS"
    if re.fullmatch(r"(mute|unmute)(?:\s+(?:volume|audio|sound|pc))?", low):
        change_windows_setting("volume", low.split()[0])
        return "Toggled mute.", "Instant OS"
    m_br = re.fullmatch(r"(?:set\s+)?brightness(?:\s+to)?\s+(\d{1,3})%?", low)
    if m_br:
        res = change_windows_setting("brightness", m_br.group(1))
        return (f"Brightness set to {res['value']}." if res.get("changed") else res.get("error", "Failed.")), "Instant OS"
    m_dk = re.fullmatch(r"(?:turn\s+(on|off)|enable|disable|switch\s+to)\s+(dark|light)\s+mode", low)
    if m_dk:
        want_dark = (m_dk.group(2) == "dark" and m_dk.group(1) != "off" and not low.startswith("disable")) or (m_dk.group(2) == "light" and (m_dk.group(1) == "off" or low.startswith("disable")))
        change_windows_setting("dark_mode", "on" if want_dark else "off")
        return f"Switched to {'dark' if want_dark else 'light'} mode.", "Instant OS"
    m_wf = re.fullmatch(r"(?:turn\s+(on|off)|enable|disable)\s+wi-?fi", low)
    if m_wf:
        want_on = m_wf.group(1) == "on" or low.startswith("enable")
        res = change_windows_setting("wifi", "on" if want_on else "off")
        if res.get("changed"):
            return f"Wi-Fi {'enabled' if want_on else 'disabled'}.", "Instant OS"
        return res.get("note") or res.get("error", "Opened Wi-Fi settings."), "Instant OS"

    # 3. Open Settings / Open Any App (sub-second!)
    m_open = re.fullmatch(r"(?:open|launch|start)\s+(?:the\s+|my\s+)?(.+)", low)
    if m_open:
        target = m_open.group(1).strip()
        if target in ('it', 'itt', 'that', 'this', 'them', 'him', 'her', 'one', 'up', 'now', 'app', 'the app', 'file', 'exe') or len(target) <= 2:
            return None
        if any(web in target for web in ("youtube", "http", ".com", "in chrome", "website", "search")):
            return None
        if "setting" in target or target in SETTINGS_URIS:
            res = open_windows_settings(target)
            if res.get("opened_setting"):
                return f"Opened {res['opened_setting']} settings.", "Instant OS"
        match, score = _match_app(target)
        min_score = 92 if len(target) <= 4 else 82
        if match and score >= min_score:
            res = open_any_app(target)
            if res.get("launched"):
                return f"Opened {res['launched']}.", "Instant OS"

    return None
