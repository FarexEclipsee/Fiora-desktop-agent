import time
from openai import OpenAI

# ==========================================
# PASTE YOUR KEYS HERE
# ==========================================
import json, os

_SECRETS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "providers_secrets.json")
_SECRETS = json.load(open(_SECRETS_FILE, encoding="utf-8")) if os.path.exists(_SECRETS_FILE) else {}

GROQ_KEY       = _SECRETS.get("GROQ_KEY") or os.getenv("GROQ_KEY", "")
OPENROUTER_KEY = _SECRETS.get("OPENROUTER_KEY") or os.getenv("OPENROUTER_KEY", "")
NVIDIA_KEY     = _SECRETS.get("NVIDIA_KEY") or os.getenv("NVIDIA_KEY", "")
GEMINI_KEYS    = _SECRETS.get("GEMINI_KEYS") or [k for k in os.getenv("GEMINI_KEYS", "").split(",") if k]
CUSTOM_URL     = _SECRETS.get("CUSTOM_URL") or os.getenv("CUSTOM_URL", "")
CUSTOM_KEY     = _SECRETS.get("CUSTOM_KEY") or os.getenv("CUSTOM_KEY", "")
CUSTOM_MODEL   = _SECRETS.get("CUSTOM_MODEL") or os.getenv("CUSTOM_MODEL", "auto")


# ==========================================
# AUTO-FAILOVER STACK (Ordered fastest-first)
# ==========================================
PROVIDERS = [
    # --- Tier 1: Groq (0.2s - 1.1s) ---
    {
        "name": "Groq - GPT OSS 120B",
        "url": "https://api.groq.com/openai/v1",
        "key": GROQ_KEY,
        "model": "openai/gpt-oss-120b",
    },
    {
        "name": "Groq - Qwen 3.8 27B",
        "url": "https://api.groq.com/openai/v1",
        "key": GROQ_KEY,
        "model": "qwen/qwen3.8-27b",
    },
    {
        "name": "Groq - GPT OSS 20B",
        "url": "https://api.groq.com/openai/v1",
        "key": GROQ_KEY,
        "model": "openai/gpt-oss-20b",
    },
]

# --- Tier 2: Fast Gemini Flash-Lite (1.4s) ---
for i, gkey in enumerate(GEMINI_KEYS, start=1):
    PROVIDERS.append({
        "name": f"Gemini 3.5 Flash-Lite (Key {i})",
        "url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "key": gkey,
        "model": "gemini-3.5-flash-lite",
    })

# --- Tier 3: Fast Free Backups (2.0s) ---
PROVIDERS.extend([
    {
        "name": "OpenRouter Free Router",
        "url": "https://openrouter.ai/api/v1",
        "key": OPENROUTER_KEY,
        "model": "openrouter/free",
    },
    {
        "name": "NVIDIA - Nemotron 3.5 Lightning",
        "url": "https://integrate.api.nvidia.com/v1",
        "key": NVIDIA_KEY,
        "model": "nvidia/nemotron-3.5-lightning-30b-a3b",
    },
])

# --- Tier 4: Heavy Gemini Backups (4s+) ---
for label, model_id in (
    ("Gemini 4 Hydrogen", "gemini-4-hydrogen"),
    ("Gemini 3.8 Flash", "gemini-3.8-flash"),
):
    for i, gkey in enumerate(GEMINI_KEYS, start=1):
        PROVIDERS.append({
            "name": f"{label} (Key {i})",
            "url": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "key": gkey,
            "model": model_id,
        })

# --- Tier 5: Custom / FreeLLMAPI ---
PROVIDERS.append({
    "name": "Custom API",
    "url": CUSTOM_URL,
    "key": CUSTOM_KEY,
    "model": CUSTOM_MODEL,
})

if __name__ == "__main__":
    print("Testing your configured API keys...\n")
    tested = 0
    for p in PROVIDERS:
        if not p["key"] or p["key"].startswith("PASTE_") or p["url"].startswith("PASTE_"):
            continue
        tested += 1
        t0 = time.time()
        try:
            client = OpenAI(api_key=p["key"], base_url=p["url"], timeout=20)
            res = client.chat.completions.create(
                model=p["model"],
                messages=[{"role": "user", "content": "Reply with just the word OK."}],
                max_tokens=512,
            )
            txt = (res.choices[0].message.content or "").strip()
            if not txt:
                raise ValueError("Empty reply")
            print(f"  [OK]   {p['name']} ({time.time() - t0:.1f}s)")
        except Exception as e:
            print(f"  [FAIL] {p['name']} -> {type(e).__name__}: {e}")

    if tested == 0:
        print("No keys pasted yet! Open providers.py and replace at least one PASTE_... value.")