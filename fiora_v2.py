# _FIORA_SINGLE_INSTANCE_GUARD: prevents duplicate pythonw.exe instances from fighting over mouse/mic
import ctypes as _ct_si, os as _os_si, time as _tm_si
_k32_si = _ct_si.windll.kernel32
_FIORA_MUTEX = None
for _ in range(10):
    _h_si = _k32_si.CreateMutexW(None, False, "Local\\FioraV2SingleInstanceMutex")
    if _k32_si.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        if _h_si:
            _k32_si.CloseHandle(_h_si)
        _tm_si.sleep(0.25)
    else:
        _FIORA_MUTEX = _h_si
        break
if _FIORA_MUTEX is None:
    _os_si._exit(0)

# _FIORA_HEADLESS_GUARD: safe logging & idle stdin when launched silently via pythonw.exe
import os as _os_h, sys as _sys_h, time as _time_h
if _sys_h.stdout is None or _sys_h.stderr is None:
    _log_f = open(_os_h.path.join(_os_h.path.dirname(_os_h.path.abspath(__file__)), "fiora.log"), "a", encoding="utf-8", buffering=1)
    if _sys_h.stdout is None:
        _sys_h.stdout = _log_f
    if _sys_h.stderr is None:
        _sys_h.stderr = _log_f
if _sys_h.stdin is None:
    class _SilentStdin:
        def readline(self, *a, **kw):
            while True:
                _time_h.sleep(86400)
        def isatty(self):
            return False
    _sys_h.stdin = _SilentStdin()

from fiora_orb import start_orb, start_abort_hotkey, set_orb_state, hard_stop_audio
import inspect
import os
import re
import socket
import sys
import tempfile
import threading
import time

# Force IPv4 so Deepgram / Fish Audio never stall on Windows IPv6 timeouts
_orig_getaddrinfo = socket.getaddrinfo
def _ipv4_only(*args, **kwargs):
    res = _orig_getaddrinfo(*args, **kwargs)
    v4 = [r for r in res if r[0] == socket.AF_INET]
    return v4 if v4 else res
socket.getaddrinfo = _ipv4_only

import numpy as np
from openai import OpenAI
from providers import PROVIDERS
from stt_engine import wrap_whisper_client
from screen_watcher import ScreenWatcher, get_active_window_info, handle_instant_media_command
from fiora_agent import FioraAgent, _close_or_minimize
from fiora_mic import SmartMic, matches_wake_word, matches_sleep_phrase, SAMPLE_RATE, _get_wake_cfg
from fiora_voice import FioraVoice
from fiora_tools import ToolExecutor
from fiora_brain import FioraBrain

try:
    from voice_lock import init_voice_lock, verify_speaker
except Exception:
    init_voice_lock = None
    verify_speaker = None

VOICE_LOCK_THRESHOLD = 0.70


def _build_stt_client():
    """Builds the 4-tier STT client (Deepgram Nova-3 -> Gemini Transcribe 1 -> Groq -> Local)."""
    raw_groq = None
    for p in PROVIDERS:
        if isinstance(p, dict) and "groq.com" in str(p.get("url", p.get("base_url", ""))).lower():
            key = str(p.get("key") or p.get("api_key") or "").strip()
            if key:
                raw_groq = OpenAI(api_key=key, base_url="https://api.groq.com/openai/v1")
                break
    return wrap_whisper_client(raw_groq)


def _safe_verify_speaker(pcm_int16, wav_bytes, sr=SAMPLE_RATE):
    """Passes exact raw PCM int16 bytes to Farex's voice_lock.verify_speaker."""
    if verify_speaker is None:
        return True, 1.0
    try:
        raw_bytes = np.asarray(pcm_int16, dtype=np.int16).tobytes()
        thresh = float(_get_wake_cfg().get('voice_lock_threshold', VOICE_LOCK_THRESHOLD))
        ok, score = verify_speaker(raw_bytes, thresh)
        return bool(ok), float(score)
    except Exception as e:
        print(f"[Voice Lock Warning] {e}")
        return True, 1.0

def _try_ultra_fast_path(text, agent):
    """0.01s zero-LLM fast path ONLY for unambiguous media keys & close/minimize phrases."""
    if getattr(agent, "_pending", None) and time.time() <= agent._pending.get("expires", 0):
        return None

    media = handle_instant_media_command(text)
    if media:
        return media

    low = re.sub(r"[^\w\s]", " ", (text or "").lower())
    low = re.sub(r"\s+", " ", low).strip()
    if len(low.split()) <= 8:
        m = re.search(
            r"\b(close|minimize|minimise)\s+(?:the\s+|this\s+|that\s+)?(it|this|window|app|whatsapp|chrome|discord|spotify|minecraft|edge|notepad|calculator|steam|vlc|vscode)\b",
            low,
        )
        if m:
            verb = "minimize" if m.group(1).startswith("min") else "close"
            target = m.group(2)
            return _close_or_minimize(verb, target, getattr(agent, "_last_app", ""))
    return None

def _start_wake_hotkey(on_toggle):
    """Global Windows hotkey Alt+Shift+F (fallback Ctrl+Alt+Space) to toggle Fiora awake/standby."""
    import ctypes
    from ctypes import wintypes

    MOD_ALT = 0x0001
    MOD_CONTROL = 0x0002
    MOD_SHIFT = 0x0004
    MOD_NOREPEAT = 0x4000
    WM_HOTKEY = 0x0312
    HOTKEY_ID = 4201

    def _loop():
        u32 = ctypes.windll.user32
        u32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        u32.RegisterHotKey.restype = wintypes.BOOL
        u32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.UnregisterHotKey.restype = wintypes.BOOL
        u32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        u32.GetMessageW.restype = wintypes.BOOL

        combos = [
            ("Alt+Shift+F", MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, 0x46),
            ("Ctrl+Alt+Space", MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x20),
        ]
        bound = None
        for label, mods, vk in combos:
            if u32.RegisterHotKey(None, HOTKEY_ID, mods, vk):
                bound = label
                break
        if not bound:
            print("[Hotkey Warning] Could not register Alt+Shift+F or Ctrl+Alt+Space.")
            return

        print(f"[Hotkey] Press {bound} anytime to toggle Fiora ONLINE / STANDBY (mic OFF in standby)")
        msg = wintypes.MSG()
        try:
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    try:
                        on_toggle()
                    except Exception as e:
                        print(f"[Hotkey Error] {e}")
        finally:
            u32.UnregisterHotKey(None, HOTKEY_ID)

    threading.Thread(target=_loop, daemon=True, name="FioraWakeHotkey").start()


def main():
    print("\n========================================================")
    print("  FIORA V2 ? Unified Tool-Calling Voice Companion")
    print("========================================================")

    if init_voice_lock is not None:
        try:
            init_voice_lock()
            print("[Voice Lock] Loaded Farex speaker profile")
        except Exception as e:
            print(f"[Voice Lock] Init skipped: {e}")

    stt = _build_stt_client()
    mic = SmartMic(SAMPLE_RATE)
    voice = FioraVoice("fiora_voice.wav", volume=0.72, mic=mic)
    agent = FioraAgent(speak_fn=voice.speak, speak_lock=voice.lock)

    state = {"awake": False, "running": True}
    turn_lock = threading.Lock()

    def _go_sleep():
        state["awake"] = False
        mic.set_muted(True)
        set_orb_state("standby")

    def _on_vision_comment(app, title, comment):
        brain.record_external_turn(f"[Screen context: {app} ? {title[:80]}]", comment)

    watcher = ScreenWatcher(
        speak_fn=voice.speak,
        speak_lock=voice.lock,
        on_comment=_on_vision_comment,
    )
    executor = ToolExecutor(agent=agent, watcher=watcher, on_sleep=_go_sleep)
    brain = FioraBrain(executor=executor, get_window_fn=get_active_window_info)

    agent.start()
    watcher.start()
    mic.start()
    mic.set_muted(True)  # Hotkey-only standby

    print(f"[Mic] Ready (noise floor={mic.noise_floor:.0f}, pre-roll=720ms, pause=1.30s)")
    print("[Status] STANDBY ? Say 'Wake up Fiora' (or type 'wake' in terminal)\n")
    start_abort_hotkey()

    def _beep_async(freq, dur=65):
        def _b():
            try:
                import winsound
                winsound.Beep(freq, dur)
            except Exception:
                pass
        threading.Thread(target=_b, daemon=True).start()

    def _set_awake(flag, announce=False):
        if flag:
            state["awake"] = True
            state["mic_muted"] = False
            mic.set_muted(False)
            watcher.note_activity()
            set_orb_state("listening")
            _beep_async(880, 65)
            print("[Status: ONLINE | Press Alt+Shift+F to sleep]")
            if announce:
                threading.Thread(
                    target=lambda: voice.speak("I'm here, Farex."),
                    daemon=True,
                ).start()
        else:
            state["awake"] = False
            mic.set_muted(True)
            hard_stop_audio()
            set_orb_state("standby")
            _beep_async(520, 65)
            print("[Status: STANDBY | Mic OFF -- Press Alt+Shift+F to wake]")

    _start_wake_hotkey(lambda: _set_awake(not state["awake"], announce=True))
    def _orb_cmd(c):
        if c == "wake":
            _set_awake(True, announce=False)
        elif c == "sleep":
            _set_awake(False, announce=False)
        elif c == "mic":
            state["mic_muted"] = not state.get("mic_muted", False)
            mic.set_muted(state["mic_muted"])
            set_orb_state("muted" if state["mic_muted"] else ("listening" if state.get("awake") else "standby"))
        elif c == "log":
            import os as _os_l
            _lp = _os_l.path.abspath("fiora.log")
            if not _os_l.path.exists(_lp):
                open(_lp, "a", encoding="utf-8").close()
            _os_l.startfile(_lp)
        elif c == "restart":
            import os as _os_r, subprocess as _sp_r, sys as _sys_r
            _sp_r.Popen([_sys_r.executable, _os_r.path.abspath(__file__)])
            _os_r._exit(0)
        elif c == "quit":
            import os as _os_q
            hard_stop_audio()
            _os_q._exit(0)
    start_orb(on_action=_orb_cmd)
    from fiora_monitor import start_pc_monitor
    start_pc_monitor(
        on_alert=lambda msg: (print(f"Fiora [Alert]: {msg}"), voice.speak(msg)),
        should_speak=lambda: bool(state.get("awake")) and not bool(state.get("mic_muted", False)),
    )

    # Optional terminal typing thread so you can also type commands anytime
    def _stdin_worker():
        while state["running"]:
            try:
                cmd = input().strip()
            except EOFError:
                return
            if not cmd:
                continue
            if cmd.lower() in ("quit", "exit"):
                state["running"] = False
                os._exit(0)
            if cmd.lower() in ("wake", "wake up"):
                _set_awake(True, announce=True)
                continue
            if cmd.lower() == "sleep":
                _set_awake(False, announce=False)
                continue
            if cmd.lower() == "mic":
                state["mic_muted"] = not state.get("mic_muted", False)
                mic.set_muted(state["mic_muted"])
                print("[Mic] MUTED (type 'mic' again to unmute)" if state["mic_muted"] else "[Mic] LIVE")
                continue
            state["awake"] = True
            _handle_user_text(cmd)

    def _handle_user_text(user_text):
        with turn_lock:
            watcher.set_busy(True)
            try:
                _handle_user_text_inner(user_text)
            finally:
                watcher.set_busy(False)

    def _handle_user_text_inner(user_text):
        try:
            print(f"You: {user_text}")

            if matches_sleep_phrase(user_text):
                state["awake"] = False
                reply = "Going on standby. Press Alt Shift F whenever you want me back."
                brain.record_external_turn(user_text, reply)
                voice.speak(reply, on_ready=lambda v: print(f"Fiora: {reply}\n[Status: STANDBY | Voice: {v:.2f}s]"))
                mic.set_muted(True)
                set_orb_state("standby")
                return

            # 0.01s instant path for bare media/window keys (still synced to brain memory!)
            fast = _try_ultra_fast_path(user_text, agent)
            if fast:
                brain.record_external_turn(user_text, fast)
                voice.speak(fast, on_ready=lambda v: print(f"Fiora: {fast}\n[Brain: Instant Win32 | Voice: {v:.2f}s]"))
                return

            # Unified FRIDAY-style native tool-calling brain
            import queue as _sq, threading as _st
            from fiora_ui_tools import is_aborted as _is_aborted
            _tts_q = _sq.Queue()
            _v_first = [0.0]
            set_orb_state("thinking")
            def _tts_worker():
                first = True
                while True:
                    _s = _tts_q.get()
                    if _s is None:
                        break
                    if _is_aborted():
                        continue
                    set_orb_state("speaking")
                    if first:
                        first = False
                        voice.speak(_s, on_ready=lambda v: _v_first.__setitem__(0, v))
                    else:
                        voice.speak(_s)
            _tw = _st.Thread(target=_tts_worker, daemon=True)
            _tw.start()
            reply, prov, dt = brain.think_stream(user_text, on_sentence=_tts_q.put)
            _tts_q.put(None)
            _tw.join()
            print(f"Fiora: {reply}\n[Brain: {prov} ({dt:.2f}s) | First Voice: {_v_first[0]:.2f}s]")
            set_orb_state("listening" if state.get("awake") else "standby")
        finally:
            pass

    def _chat_bridge_worker():
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind(("127.0.0.1", 47821))
            srv.listen(5)
            srv.settimeout(1.0)
            print("[Chat Bridge] Ready on 127.0.0.1:47821 (run 'python chat.py' to type to Fiora)", flush=True)
        except Exception as e:
            print(f"[Chat Bridge] Skipped: {e}", flush=True)
            srv.close()
            return

        while state["running"]:
            try:
                conn, _addr = srv.accept()
            except socket.timeout:
                continue
            except Exception:
                break
            try:
                conn.settimeout(5.0)
                raw = b""
                while b"\n" not in raw and len(raw) < 16384:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    raw += chunk
                cmd = raw.decode("utf-8", errors="ignore").strip()
                if not cmd:
                    conn.sendall(b"EMPTY\n")
                    continue
                low = cmd.lower()
                if low in ("wake", "wake up"):
                    _set_awake(True, announce=True)
                    conn.sendall(b"[Status: ONLINE | Mic LIVE]\n")
                elif low in ("sleep", "go sleep"):
                    _set_awake(False, announce=False)
                    conn.sendall(b"[Status: STANDBY | Mic OFF]\n")
                elif low == "mic":
                    state["mic_muted"] = not state.get("mic_muted", False)
                    mic.set_muted(state["mic_muted"])
                    set_orb_state("muted" if state["mic_muted"] else ("listening" if state.get("awake") else "standby"))
                    out = "[Mic: MUTED]\n" if state["mic_muted"] else "[Mic: LIVE]\n"
                    conn.sendall(out.encode("utf-8"))
                else:
                    print(f"You (typed): {cmd}", flush=True)
                    _handle_user_text(cmd)
                    sys.stdout.flush()
                    conn.sendall(b"DONE\n")
            except Exception as e:
                try:
                    conn.sendall(f"[Error] {e}\n".encode("utf-8"))
                except Exception:
                    pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        srv.close()

    threading.Thread(target=_chat_bridge_worker, daemon=True, name="FioraChatBridge").start()

    if sys.stdin and sys.stdin.isatty():
        threading.Thread(target=_stdin_worker, daemon=True, name="FioraCLI").start()

    try:
        while state["running"]:
            if not state["awake"]:
                time.sleep(0.12)
                continue
            wcfg = _get_wake_cfg()
            pause_win = float(wcfg.get("awake_pause_sec", 1.35)) if state["awake"] else float(wcfg.get("standby_pause_sec", 0.75))
            max_win = 18.0 if state["awake"] else 4.5
            pcm, wav_bytes = mic.listen_utterance(pause_sec=pause_win, max_sec=max_win, min_speech_sec=0.34)
            if not state["awake"]:
                continue

            is_owner, score = _safe_verify_speaker(pcm, wav_bytes, SAMPLE_RATE)
            if not is_owner:
                pass  # Quietly ignore background noise so terminal stays clean
                continue

            try:
                res = stt.audio.transcriptions.create(
                    file=("audio.wav", wav_bytes, "audio/wav"),
                    model="whisper-large-v3-turbo",
                    language="en",
                )
                text = (getattr(res, "text", None) or (res.get("text") if isinstance(res, dict) else str(res)) or "").strip()
            except Exception as e:
                print(f"[STT Error] {e}")
                continue

            if not text or len(re.sub(r"[^a-zA-Z0-9]", "", text)) < 2:
                continue

            print(f"[Voice Lock: {score:.3f}] [Heard]: {text}")

            if not state["awake"]:
                if matches_wake_word(text):
                    state["awake"] = True
                    watcher.note_activity()
                    reply = "I'm up, Farex. What's the move?"
                    brain.record_external_turn(text, reply)
                    voice.speak(reply, on_ready=lambda v: print(f"Fiora: {reply}\n[Status: ONLINE | Voice: {v:.2f}s]"))
                continue

            _handle_user_text(text)
    except KeyboardInterrupt:
        print("\nShutting down Fiora V2...")
    finally:
        state["running"] = False
        watcher.stop()
        agent.stop()
        mic.stop()
        voice.close()


if __name__ == "__main__":
    main()
