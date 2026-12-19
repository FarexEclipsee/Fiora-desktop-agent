import base64
import ctypes
import difflib
import io
import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime
import pyautogui
from openai import OpenAI

# Match screenshot coordinates 1:1 on Windows display scaling (125%/150%)
try:
    ctypes.windll.user32.SetProcessDPIAware()
except Exception:
    pass

pyautogui.FAILSAFE = True  # Slam mouse to top-left corner anytime to abort
pyautogui.PAUSE = 0.25

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
APP_CACHE = {}
VISION_PROVIDERS = []

def set_providers(providers: list):
    """Automatically builds vision endpoints from the API keys you already added."""
    VISION_PROVIDERS.clear()
    seen = set()
    for p in providers:
        key = p.get("key", "")
        url = p.get("url", "")
        if not key or key.startswith("PASTE_"):
            continue
        if "generativelanguage.googleapis.com" in url:
            model = "gemini-4-hydrogen"
        elif "api.groq.com" in url:
            model = "qwen/qwen3.8-27b"
        else:
            model = p.get("model", "")
        sig = (url, model)
        if sig not in seen:
            seen.add(sig)
            VISION_PROVIDERS.append({
                "name": f"{p.get('name', 'Vision')} (Eyes)",
                "url": url,
                "key": key,
                "model": model,
            })

def refresh_apps():
    APP_CACHE.clear()
    try:
        ps_cmd = (
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
            "Get-StartApps | ConvertTo-Json -Compress"
        )
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            text=True, encoding="utf-8", errors="ignore", creationflags=CREATE_NO_WINDOW,
        )
        items = json.loads(out) if out.strip() else []
        if isinstance(items, dict):
            items = [items]
        for item in items:
            name = (item.get("Name") or "").strip()
            app_id = (item.get("AppID") or "").strip()
            if name and app_id:
                APP_CACHE[name.lower()] = ("start", app_id, name)
    except Exception:
        pass

    for folder in (
        os.path.join(os.environ.get("USERPROFILE", ""), "Desktop"),
        r"C:\Users\Public\Desktop",
    ):
        if not os.path.isdir(folder):
            continue
        for fname in os.listdir(folder):
            if fname.lower().endswith((".lnk", ".exe", ".url", ".bat")):
                clean = os.path.splitext(fname)[0].strip()
                if clean.lower() not in APP_CACHE:
                    APP_CACHE[clean.lower()] = ("file", os.path.join(folder, fname), clean)
    return len(APP_CACHE)

def _find_app(query: str, allow_refresh: bool = True):
    if not APP_CACHE:
        refresh_apps()
    q = re.sub(r"\b(the|app|application|please)\b", "", query.lower()).strip()
    if not q:
        return None
    q_compact = q.replace(" ", "")

    if q in APP_CACHE:
        return APP_CACHE[q]
    for k, val in APP_CACHE.items():
        if k.replace(" ", "") == q_compact:
            return val

    word_hits = [k for k in APP_CACHE if re.search(rf"\b{re.escape(q)}\b", k)]
    if word_hits:
        return APP_CACHE[min(word_hits, key=len)]

    if len(q_compact) >= 4:
        sub_hits = [k for k in APP_CACHE if q_compact in k.replace(" ", "")]
        if sub_hits:
            return APP_CACHE[min(sub_hits, key=len)]

    close = difflib.get_close_matches(q, list(APP_CACHE.keys()), n=1, cutoff=0.72)
    if close:
        return APP_CACHE[close[0]]

    if allow_refresh:
        refresh_apps()
        return _find_app(query, allow_refresh=False)
    return None

def _hunt_app_candidates(name: str):
    """Searches Start Menu, Desktop, AppData, Program Files, Downloads, and Registry."""
    q = re.sub(r"\.(exe|lnk|url)$", "", name.strip(), flags=re.I).strip().lower()
    if not q:
        return []

    candidates = []
    seen = set()

    def add(score, kind, target, label):
        key = (kind, target.lower())
        if key not in seen:
            seen.add(key)
            candidates.append((score, kind, target, label))

    # 1. Existing APP_CACHE
    m = _find_app(name)
    if m:
        add(100, m[0], m[1], m[2])

    # 2. Start Menu & Desktop shortcuts (.lnk / .url / .exe)
    shortcut_roots = [
        os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
        os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), r"Microsoft\Windows\Start Menu\Programs"),
        os.path.join(os.environ.get("USERPROFILE", ""), "Desktop"),
        r"C:\Users\Public\Desktop",
    ]
    for root in shortcut_roots:
        if not os.path.isdir(root):
            continue
        for dirpath, _, files in os.walk(root):
            for fn in files:
                if not fn.lower().endswith((".lnk", ".url", ".exe")):
                    continue
                stem = os.path.splitext(fn)[0].lower()
                if q == stem:
                    add(95, "file", os.path.join(dirpath, fn), os.path.splitext(fn)[0])
                elif q in stem or stem in q:
                    add(80, "file", os.path.join(dirpath, fn), os.path.splitext(fn)[0])

    # 3. Installed program folders & Downloads (.exe)
    exe_roots = [
        (os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"), 3),
        (os.environ.get("LOCALAPPDATA", ""), 2),
        (r"C:\Program Files", 2),
        (r"C:\Program Files (x86)", 2),
        (os.path.join(os.environ.get("USERPROFILE", ""), "Downloads"), 1),
    ]
    skip_words = ("unins", "setup", "install", "update", "helper", "crash", "service")
    for base_dir, max_depth in exe_roots:
        if not os.path.isdir(base_dir):
            continue
        base_depth = base_dir.rstrip("\\/").count(os.sep)
        for dirpath, dirnames, files in os.walk(base_dir):
            if dirpath.count(os.sep) - base_depth >= max_depth:
                dirnames[:] = []
            for fn in files:
                if not fn.lower().endswith(".exe"):
                    continue
                stem = os.path.splitext(fn)[0].lower()
                if any(w in stem for w in skip_words):
                    continue
                if q == stem:
                    add(85, "file", os.path.join(dirpath, fn), os.path.splitext(fn)[0])
                elif q in stem:
                    add(70, "file", os.path.join(dirpath, fn), os.path.splitext(fn)[0])

    # 4. Windows Registry App Paths
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths") as k:
                    i = 0
                    while True:
                        try:
                            sub = winreg.EnumKey(k, i)
                            i += 1
                        except OSError:
                            break
                        stem = os.path.splitext(sub)[0].lower()
                        if q == stem or q in stem:
                            with winreg.OpenKey(k, sub) as sk:
                                val, _ = winreg.QueryValueEx(sk, "")
                                exe_p = str(val).strip().strip('"')
                                if exe_p and os.path.exists(exe_p):
                                    add(88, "file", exe_p, os.path.splitext(sub)[0])
            except OSError:
                pass
    except Exception:
        pass

    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates


def open_app(name: str) -> str:
    raw_name = name.strip()
    candidates = _hunt_app_candidates(raw_name)
    failures = []

    for _, kind, target, display_name in candidates:
        try:
            if kind == "start":
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{target}"])
                return f"Opened {display_name}."
            else:
                if not os.path.exists(target):
                    failures.append(f"{target} does not exist")
                    continue
                os.startfile(target)
                APP_CACHE[display_name.lower()] = ("file", target, display_name)
                if failures:
                    return (
                        f"First path failed ({failures[0]}), so I searched your system "
                        f"and launched {display_name} from {target}."
                    )
                return f"Opened {display_name}."
        except Exception as e:
            failures.append(f"{target} failed ({e})")

    # Try direct OS launch if user gave a command/path
    try:
        os.startfile(raw_name)
        return f"Opened {raw_name}."
    except Exception as e:
        if os.path.sep in raw_name or raw_name.lower().endswith(".exe"):
            failures.append(f"Direct path {raw_name} failed ({e})")

    # Plan B: Smart web fallback for known web/desktop apps if no working local binary exists
    web_fallbacks = {
        "gemini": "https://gemini.google.com",
        "chatgpt": "https://chatgpt.com",
        "youtube": "https://www.youtube.com",
        "whatsapp": "https://web.whatsapp.com",
        "spotify": "https://open.spotify.com",
        "discord": "https://discord.com/app",
        "gmail": "https://mail.google.com",
        "github": "https://github.com",
    }
    key = raw_name.lower().replace(".exe", "").strip()
    if key in web_fallbacks:
        _open_in_chrome(web_fallbacks[key])
        reason = "; ".join(failures) if failures else f"no working local {raw_name} app was found on disk"
        return (
            f"Couldn't launch local {raw_name} ({reason}), "
            f"so I opened {web_fallbacks[key]} in Chrome as a fallback."
        )

    reason = f" Tried: {'; '.join(failures)}." if failures else ""
    return f"Couldn't find or open '{raw_name}' anywhere in Start Menu, Program Files, AppData, or Downloads.{reason}"

def _open_in_chrome(url: str):
    chrome_paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\Application\chrome.exe"),
    ]
    for path in chrome_paths:
        if os.path.exists(path):
            subprocess.Popen([path, url])
            return
    webbrowser.open(url)

def open_url(query: str) -> str:
    q = query.strip()
    url = q if q.startswith("http") else f"https://www.google.com/search?q={urllib.parse.quote(q)}"
    _open_in_chrome(url)
    return f"Opened {url} in Chrome."

def play_youtube(query: str) -> str:
    """Finds the creator's exact latest upload (via channel RSS) or top video and plays it in Chrome."""
    q = query.strip()
    clean_q = re.sub(r"\b(latest|newest|new|recent|video|by|from)\b", "", q, flags=re.I).strip() or q
    headers = {"User-Agent": "Mozilla/5.0"}
    search_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(clean_q)}"

    try:
        req = urllib.request.Request(search_url, headers=headers)
        html = urllib.request.urlopen(req, timeout=8).read().decode("utf-8", errors="ignore")

        if re.search(r"\b(latest|newest|new|recent)\b", q, flags=re.I):
            ch_match = re.search(r'"channelRenderer":\{"channelId":"(UC[\w-]{22})"', html)
            if ch_match:
                rss_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={ch_match.group(1)}"
                rss = urllib.request.urlopen(urllib.request.Request(rss_url, headers=headers), timeout=8).read().decode("utf-8", errors="ignore")
                vid_match = re.search(r"<yt:videoId>([\w-]{11})</yt:videoId>", rss)
                if vid_match:
                    url = f"https://www.youtube.com/watch?v={vid_match.group(1)}"
                    _open_in_chrome(url)
                    return f"Playing latest video from {clean_q}."

        vid_match = re.search(r'"videoId":"([\w-]{11})"', html)
        if vid_match:
            url = f"https://www.youtube.com/watch?v={vid_match.group(1)}"
            _open_in_chrome(url)
            return f"Playing {clean_q} on YouTube."
    except Exception:
        pass

    _open_in_chrome(search_url)
    return f"Opened YouTube search for {q}."

def join_mc_server(server: str) -> str:
    """Connects Minecraft Bedrock directly to a server via minecraft:// deep link."""
    presets = {
        "hive": ("geo.hivebedrock.network", "19132"),
        "the hive": ("geo.hivebedrock.network", "19132"),
        "cubecraft": ("mco.cubecraft.net", "19132"),
        "lifeboat": ("mco.lbsg.net", "19132"),
        "galaxite": ("play.galaxite.net", "19132"),
    }
    s = server.lower().strip()
    if s in presets:
        host, port = presets[s]
    elif ":" in s:
        host, port = s.split(":", 1)
    else:
        host, port = s, "19132"
    os.startfile(f"minecraft://connect/?serverUrl={host}&serverPort={port}")
    return f"Connecting Minecraft to {host}:{port}."

def wait_seconds(secs: str) -> str:
    try:
        t = min(max(float(secs), 0.5), 25.0)
    except ValueError:
        t = 3.0
    time.sleep(t)
    return f"Waited {t:.0f}s."

def take_screenshot(_: str = "") -> str:
    filename = f"screenshot_{datetime.now().strftime('%H%M%S')}.png"
    pyautogui.screenshot(filename)
    return f"Saved screenshot as {filename}."

def volume(direction: str) -> str:
    d = direction.lower().strip()
    if "up" in d:
        for _ in range(5): pyautogui.press("volumeup")
        return "Turned volume up."
    if "down" in d:
        for _ in range(5): pyautogui.press("volumedown")
        return "Turned volume down."
    if "mute" in d:
        pyautogui.press("volumemute")
        return "Toggled mute."
    return "Didn't catch the volume direction."

def media(action: str) -> str:
    a = action.lower().strip()
    if "pause" in a or "play" in a:
        pyautogui.press("playpause")
        return "Toggled playback."
    if "next" in a or "skip" in a:
        pyautogui.press("nexttrack")
        return "Skipped track."
    if "prev" in a or "back" in a:
        pyautogui.press("prevtrack")
        return "Went to previous track."
    return "Didn't catch that media command."

def _ask_vision(img_b64: str, goal: str, past_steps: list) -> dict:
    prompt = f"""You control a Windows PC screen to accomplish this goal: "{goal}"
Steps already taken: {past_steps if past_steps else "None yet"}

Look at the screenshot and choose the SINGLE next action.
Coordinates (x, y) MUST be integers from 0 to 1000 (0,0 = top-left, 1000,1000 = bottom-right).
Reply with ONLY valid JSON (no markdown, no extra text):
- {{"action": "click", "x": 500, "y": 500, "reason": "short description"}}
- {{"action": "double_click", "x": 500, "y": 500, "reason": "short description"}}
- {{"action": "type", "text": "hello", "enter": true, "reason": "short description"}}
- {{"action": "press", "key": "enter", "reason": "short description"}}
- {{"action": "wait", "seconds": 3, "reason": "waiting for app to load"}}
- {{"action": "done", "reason": "goal is already completed"}}
- {{"action": "fail", "reason": "cannot complete goal"}}"""

    for vp in VISION_PROVIDERS:
        try:
            client = OpenAI(api_key=vp["key"], base_url=vp["url"], timeout=25)
            res = client.chat.completions.create(
                model=vp["model"],
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}},
                    ],
                }],
                max_tokens=1024,
            )
            raw = (res.choices[0].message.content or "").strip()
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                return json.loads(match.group(0))
        except Exception as e:
            print(f"[{vp['name']} skipped: {type(e).__name__}]")
    return {"action": "fail", "reason": "No vision API responded."}

def screen_task(goal: str) -> str:
    """Looks at the screen and clicks/types step-by-step until the goal is done."""
    if not VISION_PROVIDERS:
        return "Vision isn't configured yet."

    screen_w, screen_h = pyautogui.size()
    past_steps = []

    for step in range(1, 9):
        img = pyautogui.screenshot()
        img.thumbnail((1280, 1280))
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=75)
        img_b64 = base64.b64encode(buf.getvalue()).decode()

        decision = _ask_vision(img_b64, goal, past_steps)
        act = decision.get("action", "fail")
        reason = decision.get("reason", "")
        print(f"  [Eyes {step}/8] {act}: {reason}")
        past_steps.append(f"{act} ({reason})")

        if act == "done":
            return f"Done: {reason}"
        if act == "fail":
            return f"Stopped: {reason}"
        if act in ("click", "double_click"):
            x = int(float(decision.get("x", 500)) / 1000.0 * screen_w)
            y = int(float(decision.get("y", 500)) / 1000.0 * screen_h)
            pyautogui.moveTo(x, y, duration=0.2)
            if act == "double_click":
                pyautogui.doubleClick()
            else:
                pyautogui.click()
            time.sleep(1.2)
        elif act == "type":
            pyautogui.write(str(decision.get("text", "")), interval=0.03)
            if decision.get("enter"):
                pyautogui.press("enter")
            time.sleep(1.0)
        elif act == "press":
            pyautogui.press(str(decision.get("key", "enter")))
            time.sleep(1.0)
        elif act == "wait":
            time.sleep(min(float(decision.get("seconds", 3)), 10.0))

    return "Reached max screen steps."

def try_local_command(text: str):
    t = text.lower().strip()
    if any(w in t for w in (" and ", " then ", " after ")):
        return None

    for prefix in ("open ", "launch ", "start "):
        if t.startswith(prefix):
            app_query = t[len(prefix):].strip()
            if 1 <= len(app_query.split()) <= 3 and _find_app(app_query):
                return open_app(app_query)

    if t in ("volume up", "louder"): return volume("up")
    if t in ("volume down", "quieter"): return volume("down")
    if t in ("mute", "unmute"): return volume("mute")
    if t in ("screenshot", "take a screenshot"): return take_screenshot()
    if t in ("pause", "play", "pause music", "resume music"): return media("playpause")
    if t in ("next song", "skip song", "next track"): return media("next")
    return None

ACTIONS = {
    "open_app": open_app,
    "open_url": open_url,
    "play_youtube": play_youtube,
    "join_mc_server": join_mc_server,
    "wait": wait_seconds,
    "screen_task": screen_task,
    "screenshot": take_screenshot,
    "volume": volume,
    "media": media,
}