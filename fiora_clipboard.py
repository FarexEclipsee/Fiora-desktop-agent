import concurrent.futures
import ctypes
import io
import time

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002

_k32 = ctypes.windll.kernel32
_u32 = ctypes.windll.user32

_k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
_k32.GlobalAlloc.restype = ctypes.c_void_p
_k32.GlobalLock.argtypes = [ctypes.c_void_p]
_k32.GlobalLock.restype = ctypes.c_void_p
_k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
_k32.GlobalUnlock.restype = ctypes.c_bool
_k32.GlobalFree.argtypes = [ctypes.c_void_p]
_k32.GlobalFree.restype = ctypes.c_void_p

_u32.OpenClipboard.argtypes = [ctypes.c_void_p]
_u32.OpenClipboard.restype = ctypes.c_bool
_u32.CloseClipboard.argtypes = []
_u32.CloseClipboard.restype = ctypes.c_bool
_u32.EmptyClipboard.argtypes = []
_u32.EmptyClipboard.restype = ctypes.c_bool
_u32.GetClipboardData.argtypes = [ctypes.c_uint]
_u32.GetClipboardData.restype = ctypes.c_void_p
_u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
_u32.SetClipboardData.restype = ctypes.c_void_p

CLIPBOARD_TOOL_NAMES = {"read_clipboard", "write_clipboard", "solve_screen_doubt"}

CLIPBOARD_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "read_clipboard",
            "description": (
                "Read whatever text, code, error traceback, or question Farex currently has copied "
                "on his Windows clipboard."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_clipboard",
            "description": (
                "Copy text, fixed code, a formula, or a message directly onto Farex's Windows clipboard "
                "so he can paste it with Ctrl+V."
            ),
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string", "description": "Exact text to copy to clipboard."}},
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "solve_screen_doubt",
            "description": (
                "Capture a sharp high-res screenshot to read and solve a JEE Physics/Chemistry/Math "
                "question, debug code/tracebacks on screen, or explain complex text/diagrams currently visible."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "What Farex wants solved, debugged, or explained from the screen.",
                    },
                    "copy_solution": {
                        "type": "boolean",
                        "description": "Set true to also copy the concise answer/code fix onto the clipboard.",
                    },
                },
                "required": ["question"],
            },
        },
    },
]


def _open_clip_retry():
    for _ in range(6):
        if _u32.OpenClipboard(None):
            return True
        time.sleep(0.025)
    return False


def read_clipboard():
    if not _open_clip_retry():
        return {"error": "Clipboard is busy right now."}
    try:
        h = _u32.GetClipboardData(_CF_UNICODETEXT)
        if not h:
            return {"text": "", "note": "Clipboard has no plain text."}
        ptr = _k32.GlobalLock(h)
        if not ptr:
            return {"error": "Failed to lock clipboard memory."}
        try:
            txt = ctypes.wstring_at(ptr)
        finally:
            _k32.GlobalUnlock(h)
        return {"text": txt[:6000], "chars": len(txt), "truncated": len(txt) > 6000}
    finally:
        _u32.CloseClipboard()


def write_clipboard(text):
    raw = (str(text or "") + "\0").encode("utf-16-le")
    h = _k32.GlobalAlloc(_GMEM_MOVEABLE, len(raw))
    if not h:
        return {"error": "GlobalAlloc failed."}
    ptr = _k32.GlobalLock(h)
    if not ptr:
        _k32.GlobalFree(h)
        return {"error": "GlobalLock failed."}
    ctypes.memmove(ptr, raw, len(raw))
    _k32.GlobalUnlock(h)

    if not _open_clip_retry():
        _k32.GlobalFree(h)
        return {"error": "Clipboard is busy right now."}
    try:
        _u32.EmptyClipboard()
        if not _u32.SetClipboardData(_CF_UNICODETEXT, h):
            _k32.GlobalFree(h)
            return {"error": "SetClipboardData failed."}
        return {"copied": True, "chars": len(str(text or ""))}
    finally:
        _u32.CloseClipboard()


def solve_screen_doubt(question, copy_solution=False, gemini_keys=None):
    from PIL import Image, ImageGrab
    from google.genai import types
    from fiora_ui_tools import _get_vision_client, _VISION_POOL, is_aborted

    if not gemini_keys:
        return {"error": "No Gemini API key available for screen solving."}

    img = ImageGrab.grab().convert("RGB")
    w, h = img.size
    if w > 1600:
        nh = max(1, int(round(h * 1600.0 / w)))
        resample = getattr(Image, "Resampling", Image).LANCZOS
        img = img.resize((1600, nh), resample)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=86)
    jpg_bytes = buf.getvalue()

    prompt = (
        f"Farex is looking at this screen and asks: {question}\n"
        "Read all relevant equations, numbers, options, or code tracebacks carefully.\n"
        "Solve or explain accurately and clearly in concise spoken-friendly steps (no raw LaTeX delimiters or markdown tables). "
        "State the final answer or exact code fix clearly at the end."
    )

    last_err = None
    for model_name in ("gemini-3.8-flash", "gemini-3.5-flash-lite"):
        for key in gemini_keys:
            if is_aborted():
                return {"aborted": True}
            try:
                client = _get_vision_client(key)
                cfg = types.GenerateContentConfig(temperature=0.2, max_output_tokens=650)
                contents = [prompt, types.Part.from_bytes(data=jpg_bytes, mime_type="image/jpeg")]
                resp = _VISION_POOL.submit(
                    client.models.generate_content, model=model_name, contents=contents, config=cfg
                ).result(timeout=14.0)
                ans = (getattr(resp, "text", None) or "").strip()
                if ans:
                    out = {"solution": ans, "model": model_name}
                    if copy_solution:
                        write_clipboard(ans)
                        out["copied_to_clipboard"] = True
                    return out
            except Exception as e:
                last_err = e
                if "503" in str(e).lower() or isinstance(e, concurrent.futures.TimeoutError):
                    break

    return {"error": f"Screen solver failed ({type(last_err).__name__}: {str(last_err)[:80]})"}


def execute_clipboard_tool(fn_name, fn_args, gemini_keys=None):
    if fn_name == "read_clipboard":
        return read_clipboard()
    if fn_name == "write_clipboard":
        return write_clipboard(fn_args.get("text", ""))
    if fn_name == "solve_screen_doubt":
        return solve_screen_doubt(
            fn_args.get("question", ""),
            copy_solution=bool(fn_args.get("copy_solution", False)),
            gemini_keys=gemini_keys,
        )
    return {"error": f"Unknown clipboard tool: {fn_name}"}
