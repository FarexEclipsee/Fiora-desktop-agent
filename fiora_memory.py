import datetime
import json
import os
import re
import threading

MEM_FILE = "fiora_memory.json"
ARCHIVE_CANDIDATES = ("chat_until_2026-06-26.jsonl", "old_chat_archive.jsonl")
_LOCK = threading.Lock()
_ARCHIVE_CACHE = None
_ARCHIVE_PATH = None

MEMORY_TOOL_NAMES = {"recall_old_chat", "remember_fact"}
MEMORY_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "recall_old_chat",
            "description": (
                "Search Farex's saved past chat archive (up through June 2026) locally in milliseconds "
                "for old memories, inside jokes, projects, or facts whenever he mentions something from the past."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Keywords or topic to search for."},
                    "limit": {"type": "integer", "description": "Max snippets to return (1-5, default 4)."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remember_fact",
            "description": "Save an important personal preference, routine, or fact about Farex permanently across restarts.",
            "parameters": {
                "type": "object",
                "properties": {"fact": {"type": "string", "description": "Short, clear fact to remember."}},
                "required": ["fact"],
            },
        },
    },
]

_STOP = {
    "the", "and", "for", "that", "this", "with", "you", "your", "are", "was", "were",
    "have", "has", "had", "about", "from", "what", "when", "where", "remember", "told", "said",
}


def _load_mem_raw():
    if os.path.exists(MEM_FILE):
        try:
            data = json.load(open(MEM_FILE, encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("facts", [])
                data.setdefault("recent_turns", [])
                return data
        except Exception:
            pass
    return {"facts": [], "recent_turns": []}


def _save_mem_raw(data):
    tmp = MEM_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, MEM_FILE)


def load_recent_history(limit=8):
    with _LOCK:
        turns = _load_mem_raw().get("recent_turns") or []
        return [t for t in turns[-limit:] if isinstance(t, dict) and t.get("role") in ("user", "assistant") and t.get("content")]


def save_turn(user_text, assistant_text):
    with _LOCK:
        data = _load_mem_raw()
        turns = data.get("recent_turns") or []
        if user_text:
            turns.append({"role": "user", "content": str(user_text)[:500]})
        if assistant_text:
            clean = re.sub(r"^\s*\[[^\]]+\]\s*", "", str(assistant_text)).strip()
            turns.append({"role": "assistant", "content": clean[:500]})
        data["recent_turns"] = turns[-16:]
        data["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        _save_mem_raw(data)


def remember_fact(fact):
    f_clean = str(fact or "").strip()
    if not f_clean:
        return {"error": "Empty fact."}
    with _LOCK:
        data = _load_mem_raw()
        facts = data.get("facts") or []
        if f_clean.lower() not in {x.lower() for x in facts}:
            facts.append(f_clean)
        data["facts"] = facts[-30:]
        _save_mem_raw(data)
    return {"remembered": f_clean, "total_facts": len(data["facts"])}


def get_memory_prompt_block():
    with _LOCK:
        facts = (_load_mem_raw().get("facts") or [])[-15:]
    if not facts:
        return "None saved yet."
    return "; ".join(facts)[:1000]


def _ensure_archive_loaded():
    global _ARCHIVE_CACHE, _ARCHIVE_PATH
    if _ARCHIVE_CACHE is not None:
        return _ARCHIVE_CACHE
    rows = []
    for path in ARCHIVE_CANDIDATES:
        if os.path.exists(path):
            _ARCHIVE_PATH = path
            with open(path, encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                        u = str(obj.get("user") or "")
                        a = str(obj.get("assistant") or "")
                        blob = (u + " " + a).lower()
                        rows.append({
                            "time": str(obj.get("time") or "")[:10],
                            "user": u,
                            "assistant": a,
                            "blob": blob,
                            "tokens": set(re.findall(r"[a-z0-9]{2,}", blob)),
                        })
                    except Exception:
                        pass
            break
    _ARCHIVE_CACHE = rows
    return _ARCHIVE_CACHE


def warm_archive():
    threading.Thread(target=_ensure_archive_loaded, daemon=True).start()


def recall_old_chat(query, limit=4):
    rows = _ensure_archive_loaded()
    if not rows:
        return {"error": "No chat archive file found (expected chat_until_2026-06-26.jsonl)."}
    q = str(query or "").strip().lower()
    tokens = [t for t in re.findall(r"[a-z0-9]{2,}", q) if t not in _STOP] or re.findall(r"[a-z0-9]{2,}", q)
    if not tokens:
        return {"error": "Give a clearer keyword to search the archive."}

    scored = []
    for r in rows:
        hits = sum(1 for t in tokens if t in r["tokens"])
        if hits == 0:
            continue
        score = hits * 10 + (15 if q in r["blob"] else 0)
        scored.append((score, r))

    scored.sort(key=lambda x: (-x[0], x[1]["time"]))
    n = max(1, min(5, int(limit or 4)))
    matches = []
    for _, r in scored[:n]:
        matches.append({
            "date": r["time"],
            "farex": r["user"][:220],
            "past_reply": r["assistant"][:260],
        })
    return {"archive": _ARCHIVE_PATH, "query": query, "matches": matches, "total_hits": len(scored)}


def execute_memory_tool(fn_name, fn_args):
    if fn_name == "recall_old_chat":
        return recall_old_chat(fn_args.get("query", ""), limit=int(fn_args.get("limit", 4)))
    if fn_name == "remember_fact":
        return remember_fact(fn_args.get("fact", ""))
    return {"error": f"Unknown memory tool: {fn_name}"}
