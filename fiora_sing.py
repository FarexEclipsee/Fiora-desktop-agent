import re
import shutil
import subprocess
import sys
import threading

_SING_LOCK = threading.Lock()
_SING_PROC = None

SING_TOOL_NAMES = {"sing_song", "stop_singing"}
SING_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "sing_song",
            "description": (
                "Play/sing any requested song directly through Fiora's audio output with no browser tab "
                "(uses background audio streaming when yt-dlp + ffplay are available, otherwise YouTube)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "song": {"type": "string", "description": "Song title and optional artist, e.g. 'Bad Guy Billie Eilish'."}
                },
                "required": ["song"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stop_singing",
            "description": "Immediately stop any song currently playing from sing_song.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def stop_singing():
    global _SING_PROC
    with _SING_LOCK:
        proc = _SING_PROC
        _SING_PROC = None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        return {"stopped": True}
    return {"stopped": False, "note": "No song was playing."}


def _find_ytdlp_cmd():
    exe = shutil.which("yt-dlp")
    if exe:
        return [exe]
    try:
        import yt_dlp  # noqa: F401
        return [sys.executable, "-m", "yt_dlp"]
    except Exception:
        return None


def sing_song(song, executor=None):
    global _SING_PROC
    q = (song or "").strip()
    if not q:
        return {"error": "Tell me which song to sing."}
    stop_singing()

    ytdlp = _find_ytdlp_cmd()
    ffplay = shutil.which("ffplay")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    if ytdlp and ffplay:
        try:
            cmd = ytdlp + [
                "-f", "bestaudio/best",
                "--no-playlist",
                "--print", "title",
                "-g",
                f"ytsearch1:{q} vocals OR audio",
            ]
            out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=12, creationflags=flags).decode("utf-8", errors="ignore").strip().splitlines()
            if len(out) >= 2:
                title, stream_url = out[0].strip(), out[-1].strip()
                proc = subprocess.Popen(
                    [ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet", stream_url],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags,
                )
                with _SING_LOCK:
                    _SING_PROC = proc
                return {"singing": title, "mode": "invisible_stream"}
        except Exception as e:
            pass

    # Clean fallback if yt-dlp or ffplay is not installed yet
    if executor is not None:
        res = executor.execute("play_youtube", {"query": q, "autoplay": True})
        return {
            "singing": q,
            "mode": "youtube_fallback",
            "tip": "Install yt-dlp & ffmpeg for invisible background singing.",
            "youtube": res,
        }
    return {"error": "Install yt-dlp and ffmpeg (ffplay) for background singing."}


def try_instant_sing(user_text, executor=None):
    low = (user_text or "").strip().rstrip(".!?").lower()
    if re.fullmatch(r"(?:fiora\s+)?stop\s+(?:singing|the\s+song|music)", low):
        stop_singing()
        return "Stopped.", "Instant Sing"
    m = re.fullmatch(r"(?:hey\s+fiora,?\s+|fiora,?\s+)?sing\s+(?:me\s+)?(.+?)(?:\s+for\s+me)?", (user_text or "").strip().rstrip(".!?"), flags=re.I)
    if m:
        song = m.group(1).strip()
        if song and len(song.split()) <= 10 and song.lower() not in ("a song", "something", "for me"):
            res = sing_song(song, executor=executor)
            if res.get("singing"):
                return f"Singing {res['singing']}. Say stop singing whenever you want me to stop.", "Instant Sing"
    return None


def execute_sing_tool(fn_name, fn_args, executor=None):
    if fn_name == "sing_song":
        return sing_song(fn_args.get("song", ""), executor=executor)
    if fn_name == "stop_singing":
        return stop_singing()
    return {"error": f"Unknown sing tool: {fn_name}"}
