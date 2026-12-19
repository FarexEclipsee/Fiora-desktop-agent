import base64
import ctypes
import io
import json
import re
import time
import winsound

import numpy as np
import pyautogui
from openai import OpenAI
from PIL import Image, ImageDraw

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.04

_VISION_ROUTES = []
_COOLDOWNS = {}
_CLIENTS = {}

VISION_KEYWORDS = (
    "gemini", "vision", "-vl", "vl-", "pixtral", "gpt-4o", "4o", "claude", "gemma-3", "omni",
)

SYSTEM_PROMPT = """You are Fiora's fast Computer-Use Vision Agent on Windows 11.
You see a screenshot with a 0-to-1000 coordinate grid (x: 0=left..1000=right, y: 0=top..1000=bottom).
A red crosshair marks where your PREVIOUS click landed so you can verify or adjust accuracy.

Respond with ONLY ONE compact JSON object (no markdown, no extra text):
- {"action": "click", "x": 500, "y": 300, "reason": "short target"}
- {"action": "double_click", "x": 500, "y": 300, "reason": "..."}
- {"action": "right_click", "x": 500, "y": 300, "reason": "..."}
- {"action": "type", "text": "text", "press_enter": true, "clear_first": false, "x": 500, "y": 300, "reason": "..."}
- {"action": "hotkey", "keys": ["ctrl", "t"], "reason": "..."}
- {"action": "key", "key": "enter", "reason": "..."}
- {"action": "scroll", "amount": -500, "x": 500, "y": 500, "reason": "..."}
- {"action": "wait", "seconds": 1.5, "reason": "..."}
- {"action": "done", "reason": "short confirmation"}
- {"action": "fail", "reason": "why impossible"}

Rules:
1. Prefer hotkeys over tiny icons (["ctrl","t"], ["ctrl","l"], ["alt","tab"]).
2. For personal items (YouTube playlists, history, library, Drive, DMs), navigate the user's sidebar/library—never use public search.
3. Read visible text carefully (items may have emojis or slang, e.g. "Ahh..." for "A H H").
4. Scroll down if the target isn't visible yet.
5. Never repeat the exact same click if the screen didn't change—adjust coords, scroll, or use a shortcut.
6. Return "done" only when the goal is visibly achieved on screen.
"""


def set_vision_providers(providers: list[dict]):
    global _VISION_ROUTES
    routes = []
    seen = set()

    def add(name, key, url, model):
        if not key or key.startswith("PASTE_") or not url or url.startswith("PASTE_"):
            return
        sig = (url.rstrip("/"), model)
        if sig not in seen:
            seen.add(sig)
            routes.append({"name": name, "key": key, "url": url, "model": model})

    # Fast Gemini 2.5 Flash & Flash-Lite routes (thinking disabled -> ~0.8s/step)
    for p in providers:
        if "generativelanguage.googleapis.com" in p.get("url", ""):
            add("Gemini 2.5 Flash (Vision)", p["key"], p["url"], "gemini-2.5-flash")
            add("Gemini 2.5 Flash-Lite (Vision)", p["key"], p["url"], "gemini-2.5-flash-lite")
            add(p["name"] + " (Vision)", p["key"], p["url"], p["model"])

    # Any other live vision-capable route from providers.py
    for p in providers:
        if "groq.com" in p.get("url", ""):
            continue
        m = p.get("model", "").lower()
        if any(kw in m for kw in VISION_KEYWORDS):
            add(p["name"] + " (Vision)", p["key"], p["url"], p["model"])

    _VISION_ROUTES = routes


def _get_client(p: dict) -> OpenAI:
    sig = (p["url"], p["key"])
    client = _CLIENTS.get(sig)
    if client is None:
        client = OpenAI(api_key=p["key"], base_url=p["url"], timeout=16)
        _CLIENTS[sig] = client
    return client


def _capture_annotated(last_click: tuple[int, int] | None = None) -> tuple[str, np.ndarray]:
    raw_img = pyautogui.screenshot().convert("RGB")
    thumb = np.asarray(raw_img.resize((48, 27), Image.Resampling.NEAREST), dtype=np.float32)

    w, h = raw_img.size
    if w > 1024:
        nh = int(round(h * (1024.0 / w)))
        img = raw_img.resize((1024, nh), Image.Resampling.BILINEAR)
    else:
        img = raw_img

    iw, ih = img.size
    draw = ImageDraw.Draw(img, "RGBA")

    for tick in range(100, 1000, 100):
        gx = int(round((tick / 1000.0) * iw))
        gy = int(round((tick / 1000.0) * ih))
        draw.line([(gx, 0), (gx, ih)], fill=(0, 220, 255, 50), width=1)
        draw.line([(0, gy), (iw, gy)], fill=(0, 220, 255, 50), width=1)
        draw.rectangle([gx + 2, 2, gx + 26, 14], fill=(0, 0, 0, 150))
        draw.text((gx + 4, 3), str(tick), fill=(0, 255, 255, 230))
        draw.rectangle([2, gy + 2, 26, gy + 14], fill=(0, 0, 0, 150))
        draw.text((4, gy + 3), str(tick), fill=(0, 255, 255, 230))

    if last_click is not None:
        cx = int(round((last_click[0] / 1000.0) * iw))
        cy = int(round((last_click[1] / 1000.0) * ih))
        r = 12
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 40, 40, 235), width=3)
        draw.line([(cx - r - 5, cy), (cx + r + 5, cy)], fill=(255, 40, 40, 235), width=2)
        draw.line([(cx, cy - r - 5), (cx, cy + r + 5)], fill=(255, 40, 40, 235), width=2)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=68)
    return base64.b64encode(buf.getvalue()).decode("ascii"), thumb


def _extract_json(text: str) -> dict:
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", text or "", flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE).strip()
    try:
        return json.loads(cleaned)
    except Exception:
        m = re.search(r"\{[\s\S]*\}", cleaned)
        if m:
            return json.loads(m.group(0))
        raise ValueError(f"Invalid JSON from vision model: {cleaned[:140]}")


def _call_vision(user_prompt: str, img_b64: str) -> tuple[dict, str]:
    now = time.time()
    if not _VISION_ROUTES:
        raise RuntimeError("No vision-capable API routes available in providers.py.")

    order = [i for i in range(len(_VISION_ROUTES)) if _COOLDOWNS.get(i, 0) <= now] or list(range(len(_VISION_ROUTES)))

    last_err = None
    for idx in order:
        p = _VISION_ROUTES[idx]
        try:
            client = _get_client(p)
            kwargs = {
                "model": p["model"],
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": user_prompt},
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}},
                        ],
                    },
                ],
                "max_tokens": 220,
                "temperature": 0.1,
            }
            if "generativelanguage.googleapis.com" in p["url"]:
                ml = p["model"].lower()
                if "2.5-flash" in ml:
                    kwargs["reasoning_effort"] = "none"
                elif ("gemini-3" in ml or "gemini-4" in ml) and "flash" in ml:
                    kwargs["reasoning_effort"] = "minimal"

            res = client.chat.completions.create(**kwargs)
            raw = (res.choices[0].message.content or "").strip()
            data = _extract_json(raw)
            _COOLDOWNS.pop(idx, None)
            return data, p["name"]
        except Exception as e:
            last_err = e
            _COOLDOWNS[idx] = time.time() + 60
            print(f"  [Eyes route skipped: {p['name']} ({type(e).__name__}: {str(e)[:80]})]")

    raise RuntimeError(f"All vision models failed: {last_err}")


def _to_screen_xy(x, y) -> tuple[int, int]:
    sw, sh = pyautogui.size()
    nx = max(0.0, min(1000.0, float(x)))
    ny = max(0.0, min(1000.0, float(y)))
    return int(round((nx / 1000.0) * sw)), int(round((ny / 1000.0) * sh))


def run_screen_task(goal: str, max_steps: int = 14) -> str:
    history = []
    prev_thumb = None
    last_click = None
    stagnant_steps = 0

    for step in range(1, max_steps + 1):
        t0 = time.time()
        try:
            img_b64, thumb = _capture_annotated(last_click)
        except Exception:
            print("  [Eyes paused] Windows UAC / Secure Desktop active -- approve or cancel manually, waiting...")
            try:
                winsound.Beep(880, 120)
            except Exception:
                pass
            resumed = False
            for _ in range(40):
                time.sleep(0.5)
                try:
                    img_b64, thumb = _capture_annotated(last_click)
                    resumed = True
                    break
                except Exception:
                    continue
            if not resumed:
                return "Paused too long waiting on Windows UAC / Secure Desktop."
            print("  [Eyes resumed] Desktop accessible again.")
            time.sleep(0.5)
            img_b64, thumb = _capture_annotated(last_click)

        change_note = ""
        if prev_thumb is not None:
            diff = float(np.mean(np.abs(thumb - prev_thumb)))
            if diff < 1.5:
                stagnant_steps += 1
                change_note = (
                    f"\nWARNING: Screen barely changed (diff={diff:.1f}, stagnant={stagnant_steps}). "
                    "Check the red crosshair and adjust coords, scroll, or use a hotkey instead of repeating!"
                )
            else:
                stagnant_steps = 0
        prev_thumb = thumb

        hist_text = "\n".join(history[-5:]) if history else "None yet."
        prompt = (
            f"GOAL: {goal}\n"
            f"STEP: {step}/{max_steps}\n"
            f"HISTORY:\n{hist_text}{change_note}\n"
            "Return the SINGLE next JSON action."
        )

        try:
            cmd, model_name = _call_vision(prompt, img_b64)
        except Exception as e:
            return f"Vision agent error: {e}"

        act = str(cmd.get("action", "")).lower().strip()
        reason = str(cmd.get("reason", "")).strip()
        print(f"  [Eyes {step}/{max_steps} | {model_name} | {time.time() - t0:.2f}s] {act}: {reason}")

        if act == "done":
            return f"Done: {reason or goal}"
        if act == "fail":
            return f"Could not finish: {reason}"

        try:
            if act in ("click", "double_click", "right_click"):
                gx, gy = int(cmd["x"]), int(cmd["y"])
                px, py = _to_screen_xy(gx, gy)
                last_click = (gx, gy)
                if act == "click":
                    pyautogui.click(px, py)
                elif act == "double_click":
                    pyautogui.doubleClick(px, py)
                else:
                    pyautogui.rightClick(px, py)
                history.append(f"Step {step}: {act} ({gx},{gy}) -> {reason}")
                time.sleep(0.4)

            elif act == "type":
                if cmd.get("x") is not None and cmd.get("y") is not None:
                    gx, gy = int(cmd["x"]), int(cmd["y"])
                    px, py = _to_screen_xy(gx, gy)
                    last_click = (gx, gy)
                    pyautogui.click(px, py)
                    time.sleep(0.15)
                if cmd.get("clear_first"):
                    pyautogui.hotkey("ctrl", "a")
                    pyautogui.press("backspace")
                text = str(cmd.get("text", ""))
                if text:
                    pyautogui.write(text, interval=0.0)
                if cmd.get("press_enter"):
                    pyautogui.press("enter")
                history.append(f"Step {step}: type '{text}' -> {reason}")
                time.sleep(0.5)

            elif act == "hotkey":
                keys = [str(k).lower() for k in (cmd.get("keys") or [])]
                last_click = None
                if keys:
                    pyautogui.hotkey(*keys)
                history.append(f"Step {step}: hotkey {keys} -> {reason}")
                time.sleep(0.4)

            elif act == "key":
                k = str(cmd.get("key", "")).lower()
                last_click = None
                if k:
                    pyautogui.press(k)
                history.append(f"Step {step}: key '{k}' -> {reason}")
                time.sleep(0.35)

            elif act == "scroll":
                amt = int(cmd.get("amount", -500))
                if cmd.get("x") is not None and cmd.get("y") is not None:
                    px, py = _to_screen_xy(cmd["x"], cmd["y"])
                    pyautogui.moveTo(px, py)
                last_click = None
                pyautogui.scroll(amt)
                history.append(f"Step {step}: scroll {amt} -> {reason}")
                time.sleep(0.35)

            elif act == "wait":
                secs = min(5.0, max(0.3, float(cmd.get("seconds", 1.5))))
                last_click = None
                time.sleep(secs)
                history.append(f"Step {step}: wait {secs}s -> {reason}")

            else:
                history.append(f"Step {step}: unknown action '{act}'")
                time.sleep(0.25)

        except pyautogui.FailSafeException:
            return "Aborted: FailSafe triggered."
        except Exception as e:
            history.append(f"Step {step}: error ({e})")
            time.sleep(0.3)

    return f"Reached max screen steps ({max_steps})."