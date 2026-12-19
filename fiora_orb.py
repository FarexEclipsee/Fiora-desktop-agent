import ctypes
from ctypes import wintypes
import math
import queue
import threading
import time

_STATE_Q = queue.Queue()
_CURRENT_STATE = "standby"
_ORB_STARTED = False
_HOTKEY_STARTED = False

# (target_width, target_height, border_color, bar_primary, bar_accent)
_STYLES = {
    "standby":   (112, 24, "#1e293b", "#475569", "#64748b"),
    "listening": (176, 34, "#06b6d4", "#22d3ee", "#a5f3fc"),
    "thinking":  (192, 34, "#7c3aed", "#a78bfa", "#ddd6fe"),
    "speaking":  (220, 38, "#10b981", "#34d399", "#38bdf8"),
    "muted":     (120, 24, "#dc2626", "#ef4444", "#fca5a5"),
}


def set_orb_state(state_name):
    global _CURRENT_STATE
    s = state_name if state_name in _STYLES else "standby"
    _CURRENT_STATE = s
    try:
        _STATE_Q.put_nowait(s)
    except Exception:
        pass


def hard_stop_audio():
    try:
        from fiora_ui_tools import trigger_abort
        trigger_abort()
    except Exception:
        pass
    try:
        from fiora_sing import stop_singing
        stop_singing()
    except Exception:
        pass
    try:
        import sounddevice as sd
        sd.stop()
    except Exception:
        pass


def start_abort_hotkey(on_abort=None):
    """Registers global Ctrl+Alt+X hotkey via Win32 RegisterHotKey."""
    global _HOTKEY_STARTED
    if _HOTKEY_STARTED:
        return
    _HOTKEY_STARTED = True

    def _loop():
        user32 = ctypes.windll.user32
        MOD_ALT = 0x0001
        MOD_CONTROL = 0x0002
        MOD_NOREPEAT = 0x4000
        VK_X = 0x58
        WM_HOTKEY = 0x0312
        if not user32.RegisterHotKey(None, 91, MOD_ALT | MOD_CONTROL | MOD_NOREPEAT, VK_X):
            return
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == WM_HOTKEY and msg.wParam == 91:
                    hard_stop_audio()
                    if on_abort:
                        try:
                            on_abort()
                        except Exception:
                            pass
                    set_orb_state("listening")
                    print("\n[Abort] Ctrl+Alt+X -> stopped speech & active chain.")
        finally:
            user32.UnregisterHotKey(None, 91)

    threading.Thread(target=_loop, daemon=True).start()


def start_orb(on_action=None):
    """Launches a MacBook Dynamic Island-style vibrating pill at top-center below the webcam."""
    global _ORB_STARTED
    if _ORB_STARTED:
        return
    _ORB_STARTED = True

    def _ui_thread():
        try:
            import tkinter as tk
        except Exception:
            return

        try:
            root = tk.Tk()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            bg_key = "#010203"
            root.configure(bg=bg_key)
            root.attributes("-transparentcolor", bg_key)

            MAX_W, MAX_H = 244, 48
            sw = root.winfo_screenwidth()

            def recenter():
                x0 = (sw - MAX_W) // 2
                root.geometry(f"{MAX_W}x{MAX_H}+{x0}+6")

            recenter()

            cv = tk.Canvas(root, width=MAX_W, height=MAX_H, bg=bg_key, highlightthickness=0)
            cv.pack()

            # Layered pill shapes (outer border + dark notch body) reused every frame for zero flicker
            outer_l = cv.create_oval(0, 0, 0, 0, fill="#1e293b", outline="")
            outer_r = cv.create_oval(0, 0, 0, 0, fill="#1e293b", outline="")
            outer_m = cv.create_rectangle(0, 0, 0, 0, fill="#1e293b", outline="")

            inner_l = cv.create_oval(0, 0, 0, 0, fill="#090b10", outline="")
            inner_r = cv.create_oval(0, 0, 0, 0, fill="#090b10", outline="")
            inner_m = cv.create_rectangle(0, 0, 0, 0, fill="#090b10", outline="")

            # Left status LED dot + 13 symmetrical vibrating waveform bars
            led = cv.create_oval(0, 0, 0, 0, fill="#475569", outline="")
            NUM_BARS = 13
            bars = [
                cv.create_line(0, 0, 0, 0, fill="#475569", width=3, capstyle=tk.ROUND)
                for _ in range(NUM_BARS)
            ]

            anim = {
                "state": _CURRENT_STATE,
                "w": 112.0,
                "h": 24.0,
                "t": 0.0,
            }
            drag = {"x": 0, "y": 0}

            def on_down(e):
                drag["x"], drag["y"] = e.x, e.y

            def on_move(e):
                nx = root.winfo_x() + e.x - drag["x"]
                ny = root.winfo_y() + e.y - drag["y"]
                root.geometry(f"+{nx}+{ny}")

            def fire(cmd):
                if cmd == "stop":
                    hard_stop_audio()
                if on_action:
                    try:
                        on_action(cmd)
                    except Exception:
                        pass

            menu = tk.Menu(root, tearoff=0)
            menu.add_command(label="Wake Fiora", command=lambda: fire("wake"))
            menu.add_command(label="Sleep Fiora", command=lambda: fire("sleep"))
            menu.add_command(label="Toggle Mic Mute", command=lambda: fire("mic"))
            menu.add_command(label="Stop / Abort (Ctrl+Alt+X)", command=lambda: fire("stop"))
            menu.add_separator()
            menu.add_command(label="Snap Back to Top Center", command=recenter)
            menu.add_command(label="Open Live Log", command=lambda: fire("log"))
            menu.add_command(label="Restart Fiora", command=lambda: fire("restart"))
            menu.add_command(label="Hide Island", command=root.destroy)
            menu.add_command(label="Quit Fiora", command=lambda: fire("quit"))

            def on_rclick(e):
                try:
                    menu.tk_popup(e.x_root, e.y_root)
                finally:
                    menu.grab_release()

            cv.bind("<Button-1>", on_down)
            cv.bind("<B1-Motion>", on_move)
            cv.bind("<Double-Button-1>", lambda _e: fire("stop"))
            cv.bind("<Button-3>", on_rclick)

            def _set_pill(l_id, r_id, m_id, x0, y0, x1, y1, color):
                h = max(4.0, y1 - y0)
                rad = h / 2.0
                cv.coords(l_id, x0, y0, x0 + h, y1)
                cv.coords(r_id, x1 - h, y0, x1, y1)
                cv.coords(m_id, x0 + rad, y0, x1 - rad, y1)
                cv.itemconfig(l_id, fill=color)
                cv.itemconfig(r_id, fill=color)
                cv.itemconfig(m_id, fill=color)

            def tick():
                while True:
                    try:
                        anim["state"] = _STATE_Q.get_nowait()
                    except queue.Empty:
                        break

                st = anim["state"]
                tw, th, border_col, c1, c2 = _STYLES.get(st, _STYLES["standby"])
                anim["t"] += 0.14
                t = anim["t"]

                # Smooth spring-like expansion/collapse
                anim["w"] += (tw - anim["w"]) * 0.22
                anim["h"] += (th - anim["h"]) * 0.22

                # Subtle energetic vibration on the pill itself while speaking
                vib_w = (math.sin(t * 5.7) * 3.5 + math.cos(t * 9.3) * 1.8) if st == "speaking" else 0.0
                vib_h = (math.sin(t * 7.1) * 1.4) if st == "speaking" else 0.0
                w = max(90.0, min(MAX_W - 6.0, anim["w"] + vib_w))
                h = max(20.0, min(MAX_H - 4.0, anim["h"] + vib_h))

                cx = MAX_W / 2.0
                cy = 4.0 + h / 2.0
                x0, y0, x1, y1 = cx - w / 2.0, cy - h / 2.0, cx + w / 2.0, cy + h / 2.0

                _set_pill(outer_l, outer_r, outer_m, x0, y0, x1, y1, border_col)
                _set_pill(inner_l, inner_r, inner_m, x0 + 1.8, y0 + 1.8, x1 - 1.8, y1 - 1.8, "#090b10")

                # Left glowing indicator dot
                dot_r = 3.2 if st != "speaking" else (3.2 + 0.9 * abs(math.sin(t * 4.0)))
                dot_x = x0 + h / 2.0 + 3.0
                cv.coords(led, dot_x - dot_r, cy - dot_r, dot_x + dot_r, cy + dot_r)
                cv.itemconfig(led, fill=c1)

                # Symmetrical 13-bar vibrating audio waveform
                mid = (NUM_BARS - 1) / 2.0
                spacing = 8.0 if w >= 150 else 5.2
                wave_cx = cx + 6.0
                max_amp = max(2.0, (h - 12.0) / 2.0)

                for i, bid in enumerate(bars):
                    bx = wave_cx + (i - mid) * spacing
                    # Taper bars naturally toward the edges like a voice waveform
                    env = max(0.22, 1.0 - 0.72 * (abs(i - mid) / (mid + 0.4)))

                    if st == "speaking":
                        burst = 0.58 + 0.42 * math.sin(t * 2.1 + 0.5 * math.sin(t * 0.9))
                        wave = abs(
                            math.sin(t * 3.8 + i * 0.85) * 0.62
                            + math.sin(t * 7.3 - i * 1.35) * 0.38
                        )
                        amp = max(2.2, max_amp * env * (0.28 + 0.72 * wave * burst))
                        bar_col = c2 if (i % 2 == 1 and wave > 0.55) else c1
                    elif st == "listening":
                        wave = 0.5 + 0.5 * math.sin(t * 1.9 + i * 0.45)
                        amp = max(1.8, max_amp * 0.52 * env * (0.35 + 0.65 * wave))
                        bar_col = c2 if abs(i - mid) <= 2 else c1
                    elif st == "thinking":
                        # Traveling violet pulse sweeping left -> right
                        pos = (math.sin(t * 1.5) * 0.5 + 0.5) * (NUM_BARS - 1)
                        dist = abs(i - pos)
                        glow = max(0.15, 1.0 - dist * 0.28)
                        amp = max(1.8, max_amp * 0.78 * glow)
                        bar_col = c2 if dist < 1.6 else c1
                    elif st == "muted":
                        amp = 1.2
                        bar_col = c1
                    else:  # standby
                        amp = 1.3 + 0.7 * abs(math.sin(t * 0.6 + i * 0.5)) * env
                        bar_col = c1

                    cv.coords(bid, bx, cy - amp, bx, cy + amp)
                    cv.itemconfig(bid, fill=bar_col)

                root.after(33, tick)

            root.after(33, tick)
            root.mainloop()
        except Exception:
            pass

    threading.Thread(target=_ui_thread, daemon=True).start()
