import datetime
import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
import webbrowser

import screen_watcher as sw
import fiora_agent as fa

try:
    from ddgs import DDGS
except ImportError:
    DDGS = None


def _find_chrome_exe():
    candidates = [
        os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), r"Google\Chrome\Application\chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), r"Google\Chrome\Application\chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\Application\chrome.exe"),
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return shutil.which("chrome") or shutil.which("chrome.exe")


def _open_in_chrome(url):
    """Opens a URL directly inside Google Chrome (bypasses broken Windows YouTube PWA app!)."""
    chrome = _find_chrome_exe()
    if chrome:
        subprocess.Popen([chrome, "--new-tab", url])
        time.sleep(0.3)
        m = fa._find_window("chrome")
        if m:
            fa._focus_window(m[0])
        return True
    webbrowser.open(url)
    return False


def _resolve_youtube_watch_url(query):
    """Finds the top playable YouTube watch URL in ~0.4s so videos actually autoplay."""
    search_url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(query)
    req = urllib.request.Request(
        search_url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        m = re.search(r'"videoId":"([A-Za-z0-9_-]{11})"', html)
        if m:
            return f"https://www.youtube.com/watch?v={m.group(1)}"
    except Exception:
        pass
    return search_url


TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "tune_fiora",
            "description": "Live-tunes Fiora's voice (volume, speed, warmth_eq, tag_cooldown_sec), wake sensitivity (voice_lock_threshold, mic_trigger_mult, awake_pause_sec), or routine check-in notes/frequency/quiet_hours when Farex asks to adjust how she sounds or behaves.",
            "parameters": {
                "type": "object",
                "properties": {
                    "volume": {"type": "number", "description": "Voice volume 0.35 to 1.0"},
                    "speed": {"type": "number", "description": "Voice speed 0.85 to 1.20 (1.0 is default)"},
                    "warmth_eq": {"type": "boolean"},
                    "tag_cooldown_sec": {"type": "number", "description": "Seconds between [chuckle]/[sigh] tags"},
                    "voice_lock_threshold": {"type": "number", "description": "Speaker lock threshold 0.62 (looser) to 0.78 (stricter)"},
                    "mic_trigger_mult": {"type": "number", "description": "Mic sensitivity 1.8 (sensitive) to 3.2 (noise-resistant)"},
                    "awake_pause_sec": {"type": "number", "description": "Seconds of silence before Fiora finishes listening (0.9 to 2.2)"},
                    "min_gap_sec": {"type": "number", "description": "Min seconds between spontaneous screen check-ins"},
                    "max_gap_sec": {"type": "number", "description": "Max seconds between spontaneous screen check-ins"},
                    "add_routine_note": {"type": "string", "description": "New routine item or study goal to remember for check-ins"},
                    "quiet_hours_start": {"type": "string", "description": "HH:MM 24h format e.g. 23:30"},
                    "quiet_hours_end": {"type": "string", "description": "HH:MM 24h format e.g. 07:30"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "play_youtube",
            "description": "Opens YouTube directly inside Google Chrome and plays a requested video, song, mix, OR opens Farex's YouTube section (playlists, liked, watch_later, history, home) and clicks play.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Song, video, artist, or playlist name to play (leave empty if opening a personal YouTube section)."},
                    "section": {
                        "type": "string",
                        "enum": ["none", "playlists", "liked", "watch_later", "history", "home"],
                        "description": "Personal YouTube section to open inside Chrome (use 'playlists' when Farex asks for his playlists/daily section).",
                    },
                    "autoplay": {"type": "boolean", "description": "Set true to automatically click and start playing the first video/playlist."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "media_control",
            "description": "Instantly controls media playback or system volume on Windows (pauses/plays, next, previous, mute, volume).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["play_pause", "next", "previous", "mute", "volume_up", "volume_down"],
                    }
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "window_control",
            "description": "Closes, minimizes, or focuses an open Windows application (e.g. whatsapp, chrome, discord, spotify, minecraft, or current).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["close", "minimize", "focus"]},
                    "app_name": {"type": "string", "description": "App name like 'whatsapp', 'chrome', or 'current'."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_app_or_url",
            "description": "Opens a desktop app (Chrome, WhatsApp, Minecraft, Discord, Spotify, VS Code, Notepad, Calculator, Settings) or opens a website URL as a tab inside Google Chrome.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "App name or URL to open."},
                },
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "queue_whatsapp_message",
            "description": "Prepares a WhatsApp message to ANY contact and queues it for Farex's 1-word voice confirmation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "contact": {"type": "string", "description": "Contact name or phone number (e.g. 'Falko', 'Mom')."},
                    "message": {"type": "string", "description": "Exact message text (fix STT typos like 'high' -> 'hi')."},
                },
                "required": ["contact", "message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "queue_instagram_dm",
            "description": "Prepares an Instagram DM to a contact or username and queues it for Farex's confirmation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "contact": {"type": "string", "description": "Contact name or Instagram @username."},
                    "message": {"type": "string", "description": "Exact DM text to send."},
                },
                "required": ["contact", "message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "confirm_pending_action",
            "description": "Executes or cancels the queued WhatsApp or Instagram message when Farex confirms ('send it', 'stand it', 'yeah') or cancels ('no', 'cancel').",
            "parameters": {
                "type": "object",
                "properties": {
                    "send": {"type": "boolean", "description": "true to send now, false to cancel."},
                },
                "required": ["send"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_contact",
            "description": "Saves or updates a contact's spelling, phone number, Instagram handle, or voice alias.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "phone": {"type": "string"},
                    "instagram": {"type": "string"},
                    "alias": {"type": "string"},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_timer",
            "description": "Sets a live spoken countdown timer that alerts Farex out loud when done.",
            "parameters": {
                "type": "object",
                "properties": {
                    "seconds": {"type": "integer", "description": "Duration in seconds."},
                    "label": {"type": "string", "description": "Short label for the timer."},
                },
                "required": ["seconds"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_appointment",
            "description": "Books an appointment or reminder on Farex's schedule and optionally opens Google Calendar in Chrome.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "iso_time": {"type": "string", "description": "Local datetime formatted strictly as 'YYYY-MM-DD HH:MM'."},
                    "open_gcal": {"type": "boolean", "description": "true for appointments/meetings, false for simple reminders."},
                },
                "required": ["title", "iso_time"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_schedule",
            "description": "Lists upcoming timers, reminders, and booked appointments.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Max items to return (default 5)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "look_at_screen",
            "description": "Takes a live screenshot of Farex's monitor to answer questions about what is on screen.",
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "What Farex asked about his screen."},
                },
                "required": ["question"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "toggle_screen_watching",
            "description": "Turns proactive background screen watching ON or OFF (privacy mode).",
            "parameters": {
                "type": "object",
                "properties": {
                    "enabled": {"type": "boolean"},
                },
                "required": ["enabled"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Searches the web for live facts/news to answer out loud, OR opens a Google/YouTube search page in Chrome.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "mode": {"type": "string", "enum": ["answer", "open_youtube", "open_google"]},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather_and_time",
            "description": "Gets current local date, time, and live weather.",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "City name (default Delhi)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "go_to_sleep",
            "description": "Puts Fiora into quiet standby mode until Farex says 'Wake up Fiora' again.",
            "parameters": {
                "type": "object",
                "properties": {
                    "confirm": {"type": "boolean", "description": "Always true."},
                },
            },
        },
    },
]


class ToolExecutor:
    def __init__(self, agent, watcher, on_sleep=None):
        self.agent = agent
        self.watcher = watcher
        self.on_sleep = on_sleep

    def get_pending_summary(self):
        p = getattr(self.agent, "_pending", None)
        if not p or time.time() > p.get("expires", 0):
            if p:
                self.agent._pending = None
            return ""
        ch = "Instagram DM" if p["type"] == "instagram" else "WhatsApp"
        return f'Pending {ch} to {p["label"]}: "{p["message"]}"'

    def _click_first_playable_in_chrome(self, hint="first playlist or video thumbnail"):
        time.sleep(3.2)
        jpg = fa._capture_screen_jpeg()
        prompt = (
            f'Google Chrome is open on YouTube. Find the {hint} (or a "Play all" button if visible).\n'
            f'Return ONLY JSON: {{"found": false, "x": 0, "y": 0, "title": ""}}\n'
            f'x and y are normalized 0..1000 coordinates inside the Chrome window.'
        )
        info = self.agent._vision_json(prompt, jpg) or {}
        if info.get("found") and info.get("x", 0) > 0 and info.get("y", 0) > 0:
            fa._click_norm(info["x"], info["y"])
            return True, (info.get("title") or "").strip()
        return False, ""

    def execute(self, name, args):
        args = args or {}
        try:
            if name == "tune_fiora":
                cfg_p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fiora_config.json")
                cfg = fa._load_json(cfg_p, {"wake": {}, "voice": {}, "routine": {}})
                changed = []
                for k in ("volume", "speed", "warmth_eq", "tag_cooldown_sec"):
                    if k in args and args[k] is not None:
                        cfg.setdefault("voice", {})[k] = args[k]
                        changed.append(f"{k}={args[k]}")
                for k in ("voice_lock_threshold", "mic_trigger_mult", "awake_pause_sec"):
                    if k in args and args[k] is not None:
                        cfg.setdefault("wake", {})[k] = args[k]
                        changed.append(f"{k}={args[k]}")
                for k in ("min_gap_sec", "max_gap_sec", "quiet_hours_start", "quiet_hours_end"):
                    if k in args and args[k] is not None:
                        cfg.setdefault("routine", {})[k] = args[k]
                        changed.append(f"{k}={args[k]}")
                if args.get("add_routine_note"):
                    notes = list(cfg.setdefault("routine", {}).get("notes", []))
                    notes.append(str(args["add_routine_note"]).strip())
                    cfg["routine"]["notes"] = notes[-10:]
                    changed.append("routine_notes")
                fa._save_json(cfg_p, cfg)
                return {"ok": True, "updated": changed}

            if name == "play_youtube":
                query = (args.get("query") or "").strip()
                section = (args.get("section") or "").strip().lower()
                if section == "none":
                    section = ""
                autoplay = bool(args.get("autoplay", True))

                section_urls = {
                    "playlists": "https://www.youtube.com/feed/playlists",
                    "liked": "https://www.youtube.com/playlist?list=LL",
                    "watch_later": "https://www.youtube.com/playlist?list=WL",
                    "history": "https://www.youtube.com/feed/history",
                    "home": "https://www.youtube.com",
                }

                if section in section_urls:
                    url = section_urls[section]
                    _open_in_chrome(url)
                    self.agent._last_app = "Chrome"
                    if autoplay and section in ("playlists", "liked", "watch_later", "home"):
                        hint = "first playlist thumbnail or Play all button" if section != "home" else "first recommended video or Mix thumbnail"
                        clicked, title = self._click_first_playable_in_chrome(hint)
                        if clicked:
                            return {"ok": True, "browser": "Chrome", "section": section, "playing": title or "first item"}
                    return {"ok": True, "browser": "Chrome", "opened_section": section, "url": url}

                if query:
                    watch_url = _resolve_youtube_watch_url(query)
                    _open_in_chrome(watch_url)
                    self.agent._last_app = "Chrome"
                    return {
                        "ok": True,
                        "browser": "Chrome",
                        "url": watch_url,
                        "autoplaying": ("watch?v=" in watch_url),
                        "query": query,
                    }

                _open_in_chrome("https://www.youtube.com")
                self.agent._last_app = "Chrome"
                return {"ok": True, "browser": "Chrome", "opened": "YouTube home"}

            if name == "media_control":
                act = (args.get("action") or "play_pause").lower()
                if act == "play_pause":
                    sw._tap_vk(sw._VK_MEDIA_PLAY_PAUSE)
                elif act == "next":
                    sw._tap_vk(sw._VK_MEDIA_NEXT)
                elif act == "previous":
                    sw._tap_vk(sw._VK_MEDIA_PREV)
                elif act == "mute":
                    sw._tap_vk(sw._VK_VOLUME_MUTE)
                elif act == "volume_up":
                    sw._tap_vk(sw._VK_VOLUME_UP, times=5)
                elif act == "volume_down":
                    sw._tap_vk(sw._VK_VOLUME_DOWN, times=5)
                return {"ok": True, "action": act}

            if name == "window_control":
                act = (args.get("action") or "close").lower()
                app = (args.get("app_name") or "current").strip()
                if act == "focus":
                    m = fa._find_window(app)
                    if not m:
                        return {"ok": False, "error": f"Could not find {app} open."}
                    fa._focus_window(m[0])
                    self.agent._last_app = app
                    return {"ok": True, "result": f"Focused {m[1]}"}
                target = "" if app.lower() in ("current", "it", "this", "active") else app
                msg = fa._close_or_minimize(act, target, getattr(self.agent, "_last_app", ""))
                return {"ok": "couldn't find" not in msg.lower(), "result": msg}

            if name == "open_app_or_url":
                raw = (args.get("target") or "").strip()
                low = raw.lower()
                cmd = fa.APP_MAP.get(low)
                if low in ("chrome", "google chrome"):
                    chrome = _find_chrome_exe()
                    m = fa._find_window("chrome")
                    if m:
                        fa._focus_window(m[0])
                    elif chrome:
                        subprocess.Popen([chrome])
                    else:
                        os.startfile("chrome")
                    self.agent._last_app = "Chrome"
                    return {"ok": True, "opened": "Chrome"}

                if cmd:
                    if cmd.startswith("http"):
                        _open_in_chrome(cmd)
                    else:
                        os.startfile(cmd)
                elif low.startswith("http"):
                    _open_in_chrome(raw)
                elif "." in low and " " not in low:
                    _open_in_chrome("https://" + raw)
                else:
                    subprocess.Popen(f'start "" "{raw}"', shell=True)
                self.agent._last_app = raw
                return {"ok": True, "opened": raw}

            if name == "queue_whatsapp_message":
                target = (args.get("contact") or "").strip()
                msg = (args.get("message") or "").strip()
                if not target or not msg:
                    return {"ok": False, "error": "Need both contact and message."}
                cname, info = fa._resolve_contact(target)
                phone = (info or {}).get("phone") if isinstance(info, dict) else ""
                if not phone and len(re.sub(r"\D", "", target)) >= 10:
                    phone = re.sub(r"\D", "", target)
                wa_name = (info or {}).get("whatsapp_name") if isinstance(info, dict) else ""
                label = wa_name or cname or target
                self.agent._last_contact = label
                self.agent._last_channel = "whatsapp"
                if phone:
                    self.agent._pending = {
                        "type": "whatsapp_phone",
                        "phone": phone,
                        "label": label,
                        "message": msg,
                        "expires": time.time() + 60.0,
                    }
                else:
                    self.agent._pending = {
                        "type": "whatsapp_search",
                        "search_name": label,
                        "label": label,
                        "message": msg,
                        "expires": time.time() + 60.0,
                    }
                return {"ok": True, "status": "awaiting_confirmation", "channel": "WhatsApp", "contact": label, "message": msg}

            if name == "queue_instagram_dm":
                target = (args.get("contact") or "").strip()
                msg = (args.get("message") or "").strip()
                if not target or not msg:
                    return {"ok": False, "error": "Need both contact/username and message."}
                cname, info = fa._resolve_contact(target)
                handle = (info or {}).get("instagram") if isinstance(info, dict) else ""
                if not handle:
                    if " " not in target.lstrip("@"):
                        handle = target.lstrip("@")
                    else:
                        return {"ok": False, "error": f"No Instagram username saved for {target}."}
                label = cname or handle
                self.agent._last_contact = label
                self.agent._last_channel = "instagram"
                self.agent._pending = {
                    "type": "instagram",
                    "handle": handle,
                    "label": label,
                    "message": msg,
                    "expires": time.time() + 60.0,
                }
                return {"ok": True, "status": "awaiting_confirmation", "channel": "Instagram DM", "contact": label, "message": msg}

            if name == "confirm_pending_action":
                send = bool(args.get("send", False))
                if not self.agent._pending:
                    return {"ok": False, "error": "No pending message to confirm or cancel."}
                res = self.agent.handle_pending("yes send" if send else "cancel")
                return {"ok": True, "result": res}

            if name == "save_contact":
                cname = (args.get("name") or "").strip()
                if not cname:
                    return {"ok": False, "error": "Missing contact name."}
                contacts = fa._load_json(fa.CONTACTS_FILE, {})
                key = cname.lower()
                entry = contacts.get(key, {})
                entry["whatsapp_name"] = cname
                phone = re.sub(r"\D", "", str(args.get("phone") or ""))
                ig = (args.get("instagram") or "").strip().lstrip("@")
                alias = (args.get("alias") or "").strip().lower()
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
                fa._save_json(fa.CONTACTS_FILE, contacts)
                return {"ok": True, "saved": cname}

            if name == "set_timer":
                secs = int(args.get("seconds") or 0)
                if secs <= 0:
                    return {"ok": False, "error": "Seconds must be positive."}
                label = (args.get("label") or "timer").strip()
                due = datetime.datetime.now() + datetime.timedelta(seconds=secs)
                items = fa._load_json(fa.SCHEDULE_FILE, [])
                items.append({"kind": "timer", "title": label, "iso_time": due.isoformat(timespec="seconds"), "fired": False})
                fa._save_json(fa.SCHEDULE_FILE, items)
                return {"ok": True, "seconds": secs, "label": label, "due": due.strftime("%I:%M:%S %p")}

            if name == "add_appointment":
                title = (args.get("title") or "appointment").strip()
                iso_str = (args.get("iso_time") or "").strip()
                due = datetime.datetime.strptime(iso_str[:16], "%Y-%m-%d %H:%M")
                items = fa._load_json(fa.SCHEDULE_FILE, [])
                items.append({"kind": "appointment", "title": title, "iso_time": due.isoformat(timespec="seconds"), "fired": False})
                fa._save_json(fa.SCHEDULE_FILE, items)
                opened_gcal = False
                if args.get("open_gcal", True):
                    try:
                        start = due.strftime("%Y%m%dT%H%M00")
                        end = (due + datetime.timedelta(hours=1)).strftime("%Y%m%dT%H%M00")
                        url = (
                            "https://calendar.google.com/calendar/render?action=TEMPLATE"
                            f"&text={urllib.parse.quote(title)}&dates={start}/{end}"
                        )
                        _open_in_chrome(url)
                        opened_gcal = True
                    except Exception:
                        pass
                return {"ok": True, "title": title, "when": due.strftime("%A, %b %d at %I:%M %p"), "opened_gcal": opened_gcal}

            if name == "list_schedule":
                items = [i for i in fa._load_json(fa.SCHEDULE_FILE, []) if not i.get("fired")]
                items.sort(key=lambda x: x.get("iso_time", ""))
                limit = int(args.get("limit") or 5)
                return {"ok": True, "upcoming": items[:limit]}

            if name == "look_at_screen":
                q = (args.get("question") or "What is on screen?").strip()
                ans = self.watcher.answer_question(q)
                return {"ok": True, "screen_description": ans}

            if name == "toggle_screen_watching":
                en = bool(args.get("enabled", True))
                if en:
                    self.watcher.resume()
                else:
                    self.watcher.pause()
                return {"ok": True, "screen_watching_enabled": en}

            if name == "web_search":
                q = (args.get("query") or "").strip()
                mode = (args.get("mode") or "answer").lower()
                if not q:
                    return {"ok": False, "error": "Empty query."}
                if mode == "open_youtube":
                    _open_in_chrome("https://www.youtube.com/results?search_query=" + urllib.parse.quote(q))
                    return {"ok": True, "browser": "Chrome", "opened_youtube_search": q}
                if mode == "open_google":
                    _open_in_chrome("https://www.google.com/search?q=" + urllib.parse.quote(q))
                    return {"ok": True, "browser": "Chrome", "opened_google_search": q}
                if DDGS is not None:
                    with DDGS() as ddgs:
                        res = list(ddgs.text(q, max_results=4))
                    snippets = [{"title": r.get("title", ""), "body": r.get("body", "")[:220]} for r in res]
                    return {"ok": True, "results": snippets}
                _open_in_chrome("https://www.google.com/search?q=" + urllib.parse.quote(q))
                return {"ok": True, "browser": "Chrome", "opened_google_search": q}

            if name == "get_weather_and_time":
                city = (args.get("city") or "Delhi").strip()
                now_str = datetime.datetime.now().strftime("%A, %B %d, %Y %I:%M %p")
                weather_str = "unavailable"
                try:
                    url = f"https://wttr.in/{urllib.parse.quote(city)}?format=%C+%t,+feels+like+%f"
                    req = urllib.request.Request(url, headers={"User-Agent": "Fiora/2.0"})
                    with urllib.request.urlopen(req, timeout=4) as r:
                        weather_str = r.read().decode("utf-8", errors="ignore").strip()
                except Exception:
                    pass
                return {"ok": True, "local_time": now_str, "city": city, "weather": weather_str}

            if name == "go_to_sleep":
                if self.on_sleep:
                    self.on_sleep()
                return {"ok": True, "status": "sleeping"}

            return {"ok": False, "error": f"Unknown tool: {name}"}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
