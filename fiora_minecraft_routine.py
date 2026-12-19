import ctypes
from ctypes import wintypes
import json
import os
import re
import subprocess
import threading
import time

REQUIRED_PACKS = ["Lavender"]

_LAST_USER_UTTERANCE = ""
_ROUTINE_LOCK = threading.Lock()


def set_last_utterance(text):
    global _LAST_USER_UTTERANCE
    _LAST_USER_UTTERANCE = str(text or "")


def _utterance_allows_full_mc(text):
    low = (text or "").lower()
    return bool(re.search(r"\b(minecraft|hive|live\s+server|heart|flarial|farex\s+client|kg\s*up|mod|mods|pack|packs|lavender|server)\b", low))


def _utterance_allows_join_only(text):
    low = (text or "").lower()
    return bool(re.search(r"\b(join|hive|server|play|active|pack|packs|suspect|minecraft)\b", low))


MINECRAFT_TOOL_NAMES = {"play_minecraft_hive", "join_hive_server"}
MINECRAFT_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "play_minecraft_hive",
            "description": (
                "Run Farex's fast 6-phase Minecraft startup routine: refresh KG UP mods, close Chrome ad, "
                "verify Dreams in Lavender on disk, launch Flarial -> Minecraft, and join The Hive."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "extra_packs": {
                        "type": "string",
                        "description": "Optional comma-separated extra resource pack names to verify alongside Lavender.",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "join_hive_server",
            "description": (
                "Join The Hive server directly inside an ALREADY-OPEN Minecraft Bedrock window "
                "(skips KG UP Mod Installer, Flarial, and resource pack checks)."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

_u32 = ctypes.windll.user32
_ENUM_PROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
_WM_CLOSE = 0x0010

_u32.IsWindowVisible.argtypes = [wintypes.HWND]
_u32.IsWindowVisible.restype = wintypes.BOOL
_u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_u32.GetWindowTextLengthW.restype = ctypes.c_int
_u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u32.GetWindowTextW.restype = ctypes.c_int
_u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_u32.GetWindowRect.restype = wintypes.BOOL
_u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_u32.PostMessageW.restype = wintypes.BOOL

_BROWSER_KEYWORDS = ("google chrome", "chrome", "microsoft edge", "edge", "brave", "firefox", "opera")


def _get_visible_windows():
    wins = {}

    def _cb(hwnd, _lp):
        if _u32.IsWindowVisible(hwnd):
            n = _u32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                _u32.GetWindowTextW(hwnd, buf, n + 1)
                t = buf.value.strip()
                if t:
                    wins[int(hwnd)] = t
        return True

    _u32.EnumWindows(_ENUM_PROC(_cb), 0)
    return wins


def _find_window_hwnd(keywords, exclude=()):
    for hwnd, title in _get_visible_windows().items():
        low = title.lower()
        if any(ex in low for ex in exclude):
            continue
        if any(k in low for k in keywords):
            return hwnd, title
    return None, None


def is_minecraft_running():
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq Minecraft.Windows.exe"],
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).decode("utf-8", errors="ignore").lower()
        if "minecraft.windows.exe" in out:
            return True
    except Exception:
        pass
    hwnd, _ = _find_window_hwnd(("minecraft",), exclude=("mod installer", "launcher"))
    return hwnd is not None


def is_connected_to_hive_udp():
    """Deterministic check: returns True when Minecraft.Windows.exe has an active UDP socket on port 19132."""
    try:
        import psutil
        mc_pids = {
            p.info["pid"]
            for p in psutil.process_iter(["pid", "name"])
            if (p.info.get("name") or "").lower() == "minecraft.windows.exe"
        }
        if not mc_pids:
            return False
        for conn in psutil.net_connections(kind="udp"):
            if conn.pid in mc_pids and conn.raddr and getattr(conn.raddr, "port", None) == 19132:
                return True
    except Exception:
        pass
    return False


def ensure_resource_packs_on_disk(pack_keywords):
    """
    0-ms pre-launch check: reads Minecraft Bedrock's resource_packs manifests and
    ensures matching packs (e.g. 'Dreams in Lavender') are active in global_resource_packs.json
    before Minecraft even launches! Returns list of verified pack names.
    """
    local_app = os.environ.get("LOCALAPPDATA", "")
    com_mojang = os.path.join(
        local_app,
        r"Packages\Microsoft.MinecraftUWP_8wekyb3d8bbwe\LocalState\games\com.mojang",
    )
    rp_dir = os.path.join(com_mojang, "resource_packs")
    mcpe_dir = os.path.join(com_mojang, "minecraftpe")
    cfg_path = os.path.join(mcpe_dir, "global_resource_packs.json")

    if not os.path.isdir(rp_dir) or not os.path.isdir(mcpe_dir):
        return []

    found_entries = []
    kw_low = [k.lower().strip() for k in pack_keywords if k.strip()]

    for entry in os.listdir(rp_dir):
        p_folder = os.path.join(rp_dir, entry)
        if not os.path.isdir(p_folder):
            continue
        manifest_path = os.path.join(p_folder, "manifest.json")
        if not os.path.isfile(manifest_path):
            continue
        try:
            raw = open(manifest_path, encoding="utf-8-sig").read()
            # Strip // line comments if present in Bedrock manifests
            raw_clean = re.sub(r"//.*", "", raw)
            data = json.loads(raw_clean)
            hdr = data.get("header") or {}
            name = str(hdr.get("name") or entry)
            uuid = str(hdr.get("uuid") or "").strip()
            ver = hdr.get("version")
            hay = f"{entry} {name}".lower()
            if uuid and isinstance(ver, list) and any(k in hay for k in kw_low):
                found_entries.append((name, {"pack_id": uuid, "version": ver}))
        except Exception:
            continue

    if not found_entries:
        return []

    try:
        current = []
        if os.path.isfile(cfg_path):
            current = json.loads(open(cfg_path, encoding="utf-8-sig").read() or "[]")
            if not isinstance(current, list):
                current = []

        existing_ids = {str(item.get("pack_id", "")).lower() for item in current if isinstance(item, dict)}
        changed = False
        verified_names = []
        for name, item in found_entries:
            verified_names.append(name)
            if item["pack_id"].lower() not in existing_ids:
                current.insert(0, item)
                existing_ids.add(item["pack_id"].lower())
                changed = True

        if changed:
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(current, f, indent=2)
            print(f"  [MC Routine] Activated on disk in global_resource_packs.json: {', '.join(verified_names)}")
        else:
            print(f"  [MC Routine] Already active on disk in global_resource_packs.json: {', '.join(verified_names)}")
        return verified_names
    except Exception:
        return []


def _get_window_rect(hwnd):
    if not hwnd:
        return None
    rect = wintypes.RECT()
    if _u32.GetWindowRect(wintypes.HWND(int(hwnd)), ctypes.byref(rect)):
        if (rect.right - rect.left) >= 250 and (rect.bottom - rect.top) >= 200:
            return rect.left, rect.top, rect.right, rect.bottom
    return None


def _click_kg_up_phantom(main_hwnd, which):
    import numpy as np
    from fiora_ui_tools import _phantom_window_click, capture_window_image, non_intrusive_click

    label = "UNINSTALL MODS" if which == "uninstall" else "INSTALL MODS"
    rect = _get_window_rect(main_hwnd)
    img = capture_window_image(main_hwnd)

    if img is not None and rect is not None:
        x0, y0, _, _ = rect
        rw, rh = img.size
        by0, by1 = int(rh * 0.30), int(rh * 0.80)
        bx0, bx1 = (int(rw * 0.48), int(rw * 0.96)) if which == "uninstall" else (int(rw * 0.04), int(rw * 0.52))
        crop = np.asarray(img.crop((bx0, by0, bx1, by1)))
        if crop.size > 0:
            r = crop[:, :, 0].astype(np.int16)
            g = crop[:, :, 1].astype(np.int16)
            b = crop[:, :, 2].astype(np.int16)
            if which == "uninstall":
                mask = (r > 170) & (g < 85) & (b < 120) & ((r - g) > 100)
            else:
                mask = (b > 180) & (g > 115) & (r < 75) & ((b - r) > 115)
            ys, xs = np.where(mask)
            if len(xs) >= 250:
                rel_x = bx0 + int(np.median(xs))
                rel_y = by0 + int(np.median(ys))
                px, py = x0 + rel_x, y0 + rel_y
                if _phantom_window_click(main_hwnd, px, py):
                    return {"clicked": label, "method": "phantom_bg_color", "pixel": [px, py]}
                non_intrusive_click(main_hwnd, rel_x, rel_y)
                return {"clicked": label, "method": "cursor_restore_color", "pixel": [px, py]}

    if rect:
        x0, y0, x1, y1 = rect
        rw, rh = x1 - x0, y1 - y0
        rx, ry = (0.70, 0.52) if which == "uninstall" else (0.31, 0.52)
        rel_x, rel_y = int(rw * rx), int(rh * ry)
        px, py = x0 + rel_x, y0 + rel_y
        if _phantom_window_click(main_hwnd, px, py):
            return {"clicked": label, "method": "phantom_bg_layout", "pixel": [px, py]}
        non_intrusive_click(main_hwnd, rel_x, rel_y)
        return {"clicked": label, "method": "cursor_restore_layout", "pixel": [px, py]}

    return {"error": f"Could not locate {label} button."}


def _wait_and_dismiss_popup_phantom(main_hwnd, initial_hwnds, timeout=3.5):
    from fiora_ui_tools import is_aborted

    deadline = time.time() + timeout
    dismissed = 0
    while time.time() < deadline:
        if is_aborted():
            return False
        popups = [
            (h, t) for h, t in _get_visible_windows().items()
            if h not in initial_hwnds
            and h != main_hwnd
            and t.lower() not in ("tk", "fiora")
            and "program manager" not in t.lower()
            and "subsystem for android" not in t.lower()
            and not any(b in t.lower() for b in _BROWSER_KEYWORDS)
        ]
        if popups:
            ph, pt = popups[-1]
            print(f"  [MC Routine] Dismissing popup '{pt}'...")
            _u32.PostMessageW(wintypes.HWND(int(ph)), 0x0100, 0x0D, 0)
            time.sleep(0.025)
            _u32.PostMessageW(wintypes.HWND(int(ph)), 0x0101, 0x0D, 0)
            time.sleep(0.2)
            dismissed += 1
            deadline = min(deadline, time.time() + 0.8)
            continue
        if dismissed > 0:
            break
        time.sleep(0.12)
    return True


def find_kg_up_installer():
    home = os.path.expanduser("~")
    doc_roots = [
        os.path.join(home, "Documents"),
        os.path.join(home, "OneDrive", "Documents"),
    ]
    candidate_dirs = []
    for root in doc_roots:
        if not os.path.isdir(root):
            continue
        exact = os.path.join(root, "KG UP Mod Installer v26.30+")
        if os.path.isdir(exact):
            candidate_dirs.append(exact)
        try:
            for entry in os.listdir(root):
                full = os.path.join(root, entry)
                low = entry.lower()
                if os.path.isdir(full) and "kg" in low and ("mod" in low or "26.30" in low or "up" in low):
                    if full not in candidate_dirs:
                        candidate_dirs.append(full)
        except OSError:
            pass

    for folder in candidate_dirs:
        best, best_score = None, -1
        for dp, _, files in os.walk(folder):
            for fn in files:
                low = fn.lower()
                if not low.endswith((".exe", ".lnk", ".bat", ".cmd")) or "unins" in low:
                    continue
                score = 0
                if "kg-up-v26_30+" in low or "kg-up-v26_30" in low:
                    score += 100
                elif "kg" in low and ("26" in low or "up" in low):
                    score += 75
                elif "mod" in low or "installer" in low:
                    score += 45
                if low.endswith(".exe"):
                    score += 20
                if score > best_score:
                    best_score = score
                    best = os.path.join(dp, fn)
        if best:
            return folder, best
    return None, None


def _close_kg_up_and_browser_ads(initial_windows, exe_name=None, proc=None):
    from fiora_ui_tools import is_aborted

    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=0.8)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    if exe_name and exe_name.lower().endswith(".exe"):
        subprocess.run(
            ["taskkill", "/IM", exe_name, "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    closed_ad = False
    deadline = time.time() + 3.0

    while time.time() < deadline:
        if is_aborted():
            return
        cur_wins = _get_visible_windows()
        action_taken = False

        for hwnd, title in cur_wins.items():
            low = title.lower()
            is_browser = any(b in low for b in _BROWSER_KEYWORDS)
            is_kgup = any(k in low for k in ("kg up", "kg-up", "mod installer", "sucesso", "aviso"))

            if (hwnd not in initial_windows) and (is_browser or is_kgup):
                print(f"  [MC Routine 3/6] Closing ad/installer window: '{title[:65]}'")
                _u32.PostMessageW(wintypes.HWND(hwnd), _WM_CLOSE, 0, 0)
                action_taken = True
                if is_browser:
                    closed_ad = True

            elif (hwnd in initial_windows) and is_browser:
                orig_title = initial_windows.get(hwnd, "")
                if title != orig_title:
                    print(f"  [MC Routine 3/6] Closing Chrome ad tab: '{title[:65]}'")
                    _u32.PostMessageW(wintypes.HWND(hwnd), 0x0100, 0x11, 0)
                    _u32.PostMessageW(wintypes.HWND(hwnd), 0x0100, 0x57, 0)
                    time.sleep(0.025)
                    _u32.PostMessageW(wintypes.HWND(hwnd), 0x0101, 0x57, 0)
                    _u32.PostMessageW(wintypes.HWND(hwnd), 0x0101, 0x11, 0)
                    time.sleep(0.25)
                    action_taken = True
                    closed_ad = True

        if closed_ad and not action_taken:
            break
        if closed_ad:
            deadline = min(deadline, time.time() + 0.7)
        time.sleep(0.2)


def _fast_ocr_hive_loop(mc_hwnd, max_seconds=12.0):
    """
    Tier-1/2 zero-network fast path: uses Windows native OCR to click
    Play -> Servers -> The Hive -> Join Server in ~1-2 seconds without cloud vision!
    Returns True if UDP port 19132 connects, False if fallback to Gemini Vision is needed.
    """
    from fiora_ui_tools import capture_target_pil, is_aborted, non_intrusive_click, wait_seconds, win_ocr_find_text

    deadline = time.time() + max_seconds
    clicked_stages = set()

    while time.time() < deadline:
        if is_aborted():
            return False
        if not _u32.IsWindow(wintypes.HWND(int(mc_hwnd))):
            return False
        if is_connected_to_hive_udp():
            return True

        img, _ = capture_target_pil(target_hwnd=mc_hwnd)

        # Ordered from deepest stage to earliest so we jump straight forward
        if "join" not in clicked_stages:
            hit = win_ocr_find_text(img, ["Join Server"])
            if hit:
                non_intrusive_click(mc_hwnd, hit[0], hit[1])
                clicked_stages.add("join")
                print("  [MC Fast-Path] Local OCR clicked 'Join Server'")
                wait_seconds(1.2)
                continue

        if "hive" not in clicked_stages:
            hit = win_ocr_find_text(img, ["The Hive"])
            if hit:
                non_intrusive_click(mc_hwnd, hit[0], hit[1])
                clicked_stages.add("hive")
                print("  [MC Fast-Path] Local OCR clicked 'The Hive'")
                wait_seconds(0.45)
                continue

        if "servers" not in clicked_stages:
            hit = win_ocr_find_text(img, ["Servers"])
            if hit:
                non_intrusive_click(mc_hwnd, hit[0], hit[1])
                clicked_stages.add("servers")
                print("  [MC Fast-Path] Local OCR clicked 'Servers'")
                wait_seconds(0.55)
                continue

        if "play" not in clicked_stages:
            hit = win_ocr_find_text(img, ["Play"])
            if hit:
                non_intrusive_click(mc_hwnd, hit[0], hit[1])
                clicked_stages.add("play")
                print("  [MC Fast-Path] Local OCR clicked 'Play'")
                wait_seconds(0.55)
                continue

        wait_seconds(0.35)

    return is_connected_to_hive_udp()


def join_hive_only(gemini_keys, packs_verified_on_disk=False, packs_str="Lavender"):
    from fiora_ui_tools import automate_screen_task, is_aborted, wait_seconds

    if is_aborted():
        return {"aborted": True}

    mc_hwnd, _ = _find_window_hwnd(("minecraft",), exclude=("mod installer", "launcher"))
    if not mc_hwnd and not is_minecraft_running():
        return {"error": "Minecraft window was closed?stopped joining The Hive."}

    # Try Tier-2 local OCR fast-path first if packs were already verified on disk
    if mc_hwnd and packs_verified_on_disk:
        print("  [MC Routine 6/6] Running local OCR fast-path to join The Hive...")
        if _fast_ocr_hive_loop(mc_hwnd, max_seconds=10.0):
            return {
                "automation_done": True,
                "summary": "Connected to The Hive?Dreams in Lavender is active, have fun Farex!",
            }

    print("  [MC Routine 6/6] Running Vision state-machine fallback for The Hive...")
    goal = (
        "Minecraft Bedrock is open. Join 'The Hive' server in minimum steps:\n"
        "- If 'Loading Resource Packs' or splash screen is visible, wait 2s.\n"
        "- Click 'Play' -> click 'Servers' tab -> click 'The Hive' -> click 'Join Server'.\n"
        "- Return action='done' as soon as Minecraft shows 'Connecting to external server', 'Locating server', or The Hive lobby."
    )
    if not packs_verified_on_disk:
        goal = (
            f"Minecraft Bedrock is on Main Menu. First verify {packs_str} ('Dreams in Lavender') is active:\n"
            f"1. Click 'Settings' -> 'Global Resources' -> 'Active'. If {packs_str} is listed, send key 'esc'. "
            f"Otherwise click 'My Packs' -> click Lavender -> click 'Activate' -> send key 'esc'.\n"
            f"2. Once back on Main Menu, click 'Play' -> 'Servers' -> 'The Hive' -> 'Join Server'.\n"
            f"Return action='done' as soon as connecting or inside The Hive lobby."
        )

    res_hv = automate_screen_task(
        goal,
        max_steps=15,
        gemini_keys=gemini_keys,
        target_hwnd=mc_hwnd,
        background_mode=True,
    )
    if res_hv.get("aborted"):
        return {"aborted": True}
    if res_hv.get("error"):
        if "closed" in res_hv["error"].lower() or not is_minecraft_running():
            return {"error": "You closed the Minecraft window, so I stopped the Hive routine."}
        return {"error": f"Failed joining The Hive: {res_hv['error']}"}

    return {
        "automation_done": True,
        "summary": "All done, Farex?mods refreshed, Chrome ad closed, Dreams in Lavender active, and you're joining The Hive!",
    }


def run_minecraft_hive_routine(gemini_keys, extra_packs=None):
    from fiora_sys_tools import open_any_app
    from fiora_ui_tools import automate_screen_task, click_on_screen, is_aborted, wait_seconds
    try:
        from fiora_monitor import set_monitor_paused
    except Exception:
        set_monitor_paused = lambda _x: None

    if not _ROUTINE_LOCK.acquire(blocking=False):
        return {"error": "Minecraft routine is already running?say 'stop' if you want to cancel it."}

    packs = list(REQUIRED_PACKS)
    if extra_packs:
        for p in re.split(r"[,&]+", str(extra_packs)):
            p = p.strip()
            if p and p.lower() not in {x.lower() for x in packs}:
                packs.append(p)
    packs_str = ", ".join(packs)

    set_monitor_paused(True)
    try:
        # ----------------------------------------------------------------------
        # PRE-CHECK (0 ms): Verify/Activate Dreams in Lavender on disk right now
        # ----------------------------------------------------------------------
        verified_disk_packs = ensure_resource_packs_on_disk(packs)
        packs_ok_on_disk = bool(verified_disk_packs)

        # ----------------------------------------------------------------------
        # PHASE 1: Launch KG-UP-v26_30+
        # ----------------------------------------------------------------------
        print("  [MC Routine 1/6] Locating KG UP Mod Installer v26.30+...")
        folder, exe_path = find_kg_up_installer()
        if not exe_path:
            return {"error": "Couldn't find 'KG-UP-v26_30+' inside Documents\\KG UP Mod Installer v26.30+."}

        initial_windows = _get_visible_windows()
        initial_hwnds = set(initial_windows.keys())
        proc = None
        exe_name = os.path.basename(exe_path)
        print(f"  [MC Routine 1/6] Launching {exe_path}")
        try:
            if exe_path.lower().endswith(".exe"):
                proc = subprocess.Popen([exe_path], cwd=folder)
            else:
                os.startfile(exe_path)
        except OSError:
            os.startfile(exe_path)

        main_hwnd = None
        for _ in range(25):
            if is_aborted():
                return {"aborted": True}
            h, _ = _find_window_hwnd(("kg up", "kg-up", "minecraft mod installer", "mod installer"))
            if h:
                main_hwnd = h
                break
            new_wins = [
                (wh, wt) for wh, wt in _get_visible_windows().items()
                if wh not in initial_hwnds
                and wt.lower() not in ("tk", "fiora")
                and "program manager" not in wt.lower()
                and "subsystem for android" not in wt.lower()
                and not any(b in wt.lower() for b in _BROWSER_KEYWORDS)
            ]
            if new_wins:
                main_hwnd = new_wins[0][0]
                break
            wait_seconds(0.2)
        wait_seconds(0.35)

        # ----------------------------------------------------------------------
        # PHASE 2: Phantom UNINSTALL MODS -> INSTALL MODS
        # ----------------------------------------------------------------------
        if is_aborted():
            return {"aborted": True}
        print("  [MC Routine 2/6] Clicking UNINSTALL MODS...")
        res_un = _click_kg_up_phantom(main_hwnd, "uninstall")
        if res_un.get("error"):
            return {"error": res_un["error"]}
        print(f"  [MC Routine 2/6] UNINSTALL MODS clicked ({res_un['method']})")
        _wait_and_dismiss_popup_phantom(main_hwnd, initial_hwnds, timeout=3.5)
        wait_seconds(0.25)

        if is_aborted():
            return {"aborted": True}
        print("  [MC Routine 2/6] Clicking INSTALL MODS...")
        res_in = _click_kg_up_phantom(main_hwnd, "install")
        if res_in.get("error"):
            return {"error": res_in["error"]}
        print(f"  [MC Routine 2/6] INSTALL MODS clicked ({res_in['method']})")
        _wait_and_dismiss_popup_phantom(main_hwnd, initial_hwnds, timeout=4.0)

        # ----------------------------------------------------------------------
        # PHASE 3: Close KG UP Mod Installer + Chrome ad
        # ----------------------------------------------------------------------
        if is_aborted():
            return {"aborted": True}
        print("  [MC Routine 3/6] Closing mod installer and Chrome ad...")
        _close_kg_up_and_browser_ads(initial_windows, exe_name=exe_name, proc=proc)

        # ----------------------------------------------------------------------
        # PHASE 4: Launch Flarial -> Launch Minecraft -> Wait for Main Menu
        # ----------------------------------------------------------------------
        if is_aborted():
            return {"aborted": True}
        print("  [MC Routine 4/6] Starting Flarial & Minecraft...")
        if not is_minecraft_running():
            open_any_app("Flarial")
            flarial_hwnd = None
            for _ in range(20):
                if is_aborted():
                    return {"aborted": True}
                fh, _ = _find_window_hwnd(("flarial",))
                if fh:
                    flarial_hwnd = fh
                    break
                wait_seconds(0.25)
            wait_seconds(0.6)

            for attempt in range(2):
                if is_aborted():
                    return {"aborted": True}
                if is_minecraft_running():
                    break
                clk = click_on_screen(
                    "Launch",
                    gemini_keys=gemini_keys,
                    target_hwnd=flarial_hwnd,
                    phantom=False,
                )
                if clk.get("aborted"):
                    return {"aborted": True}
                print(f"  [MC Routine 4/6] Flarial launch click {attempt + 1}: {clk.get('clicked') or clk.get('error')}")
                for _ in range(12):
                    if is_aborted():
                        return {"aborted": True}
                    if is_minecraft_running():
                        break
                    wait_seconds(0.6)
                if is_minecraft_running():
                    break

            if is_minecraft_running():
                print("  [MC Routine 4/6] Minecraft booting?waiting locally for splash screen...")
                wait_seconds(3.5)

        mc_hwnd = None
        for _ in range(15):
            if is_aborted():
                return {"aborted": True}
            mh, _ = _find_window_hwnd(("minecraft",), exclude=("mod installer", "launcher"))
            if mh:
                mc_hwnd = mh
                break
            if not is_minecraft_running():
                return {"error": "You closed Minecraft while it was loading, so I stopped the routine."}
            wait_seconds(0.4)

        # Poll locally with WinRT OCR for "Play" button before spending any Vision API call
        from fiora_ui_tools import capture_target_pil, win_ocr_find_text
        menu_ready = False
        for _ in range(14):
            if is_aborted():
                return {"aborted": True}
            if not is_minecraft_running() or (mc_hwnd and not _u32.IsWindow(wintypes.HWND(int(mc_hwnd)))):
                return {"error": "You closed the Minecraft window, so I stopped the routine."}
            if mc_hwnd:
                img, _ = capture_target_pil(target_hwnd=mc_hwnd)
                if win_ocr_find_text(img, ["Play"]):
                    menu_ready = True
                    print("  [MC Routine 4/6] Main Menu detected via local OCR!")
                    break
            wait_seconds(0.6)

        if not menu_ready:
            res_mc = automate_screen_task(
                "Confirm Minecraft Bedrock is on its Main Menu (Play, Settings, Dressing Room). "
                "- If still loading/splash screen, use action='wait' with seconds=2. "
                "- Return action='done' as soon as the Minecraft Main Menu is visible.",
                max_steps=8,
                gemini_keys=gemini_keys,
                target_hwnd=mc_hwnd,
                background_mode=True,
            )
            if res_mc.get("aborted"):
                return {"aborted": True}
            if res_mc.get("error"):
                if "closed" in res_mc["error"].lower() or not is_minecraft_running():
                    return {"error": "You closed the Minecraft window, so I stopped the routine."}
                return {"error": f"Failed launching Minecraft: {res_mc['error']}"}

        # ----------------------------------------------------------------------
        # PHASE 5 & 6: Join The Hive (packs already verified on disk when found)
        # ----------------------------------------------------------------------
        return join_hive_only(
            gemini_keys=gemini_keys,
            packs_verified_on_disk=packs_ok_on_disk,
            packs_str=packs_str,
        )
    finally:
        set_monitor_paused(False)
        _ROUTINE_LOCK.release()


def execute_minecraft_tool(fn_name, fn_args, gemini_keys=None):
    if fn_name == "join_hive_server":
        if not _utterance_allows_join_only(_LAST_USER_UTTERANCE):
            return {"error": "Ignored: Farex did not ask to join a Minecraft server."}
        return join_hive_only(gemini_keys=gemini_keys)
    if fn_name == "play_minecraft_hive":
        if not _utterance_allows_full_mc(_LAST_USER_UTTERANCE):
            return {"error": "Ignored: Farex did not ask to launch Minecraft."}
        return run_minecraft_hive_routine(
            gemini_keys=gemini_keys,
            extra_packs=fn_args.get("extra_packs"),
        )
    return {"error": f"Unknown Minecraft tool: {fn_name}"}
