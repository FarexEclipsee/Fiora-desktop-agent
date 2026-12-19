import json
import os
import re
import subprocess

MACRO_FILE = "fiora_macros.json"

DEFAULT_MACROS = {
    "study mode": {
        "reply": "Study mode active. Distractions closed, brightness and volume dialed in, and a 50-minute focus timer is running.",
        "actions": [
            {"type": "close_app", "target": "Minecraft"},
            {"type": "close_app", "target": "Discord"},
            {"type": "setting", "setting": "brightness", "value": "70"},
            {"type": "setting", "setting": "volume", "value": "35"},
            {"type": "open_url", "target": "https://www.pw.live"},
            {"type": "timer", "minutes": 50, "label": "JEE Study Block"},
        ],
    },
    "gaming mode": {
        "reply": "Gaming mode on. Performance boosted and launching Minecraft.",
        "actions": [
            {"type": "setting", "setting": "power_plan", "value": "high_performance"},
            {"type": "setting", "setting": "volume", "value": "70"},
            {"type": "open_app", "target": "Minecraft"},
        ],
    },
    "chill mode": {
        "reply": "Chill mode on. Dark mode active, lights dimmed, volume relaxed.",
        "actions": [
            {"type": "setting", "setting": "dark_mode", "value": "on"},
            {"type": "setting", "setting": "brightness", "value": "45"},
            {"type": "setting", "setting": "volume", "value": "40"},
        ],
    },
    "night mode": {
        "reply": "Night mode on. Screen dimmed and dark mode locked in.",
        "actions": [
            {"type": "setting", "setting": "dark_mode", "value": "on"},
            {"type": "setting", "setting": "brightness", "value": "25"},
            {"type": "setting", "setting": "volume", "value": "25"},
        ],
    },
}

MACRO_TOOL_NAMES = {"run_macro", "list_macros"}
MACRO_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "run_macro",
            "description": "Execute a saved one-phrase PC routine macro such as 'study mode', 'gaming mode', 'chill mode', or 'night mode'.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "description": "Macro name."}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_macros",
            "description": "List all saved voice routine macros in fiora_macros.json.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def load_macros():
    if not os.path.exists(MACRO_FILE):
        with open(MACRO_FILE, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_MACROS, f, indent=2)
        return dict(DEFAULT_MACROS)
    try:
        data = json.load(open(MACRO_FILE, encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return dict(DEFAULT_MACROS)


def run_macro(name, executor=None):
    macros = load_macros()
    key = (name or "").strip().lower()
    spec = macros.get(key)
    if not spec:
        for k, v in macros.items():
            if key in k.lower() or k.lower() in key:
                key, spec = k, v
                break
    if not spec:
        return {"error": f"No macro named '{name}'. Available: {list(macros.keys())}"}

    from fiora_sys_tools import open_any_app, change_windows_setting

    done = []
    for act in spec.get("actions") or []:
        t = act.get("type")
        try:
            if t == "open_app":
                open_any_app(act.get("target", ""))
                done.append(f"open:{act.get('target')}")
            elif t == "open_url":
                os.startfile(act.get("target", ""))
                done.append(f"url:{act.get('target')}")
            elif t == "close_app":
                exe = act.get("target", "").strip()
                if exe:
                    if not exe.lower().endswith(".exe"):
                        exe += ".exe"
                    subprocess.run(
                        ["taskkill", "/IM", exe, "/F"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    done.append(f"close:{act.get('target')}")
            elif t == "setting":
                change_windows_setting(act.get("setting", ""), act.get("value", ""))
                done.append(f"{act.get('setting')}={act.get('value')}")
            elif t == "timer" and executor is not None:
                executor.execute("set_timer", {"minutes": act.get("minutes", 25), "label": act.get("label", "Focus")})
                done.append(f"timer:{act.get('minutes')}m")
        except Exception:
            pass
    return {"macro": key, "executed": done, "reply": spec.get("reply") or f"{key.title()} activated."}


def try_instant_macro(user_text, executor=None):
    t = re.sub(r"^(?:hey\s+fiora|fiora|please|activate|start|enable|turn\s+on|run|switch\s+to)\s+", "", (user_text or "").strip(), flags=re.I)
    low = t.rstrip(".!?").strip().lower()
    macros = load_macros()
    if low in macros:
        res = run_macro(low, executor=executor)
        return res.get("reply") or f"{low.title()} activated.", "Instant Macro"
    return None


def execute_macro_tool(fn_name, fn_args, executor=None):
    if fn_name == "run_macro":
        return run_macro(fn_args.get("name", ""), executor=executor)
    if fn_name == "list_macros":
        return {"macros": list(load_macros().keys())}
    return {"error": f"Unknown macro tool: {fn_name}"}
