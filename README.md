# Fiora — Autonomous Multimodal Desktop AI Agent

![Python](https://img.shields.io/badge/Python-3.10%2B-blue?style=flat-square&logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-Windows%2011-0078D6?style=flat-square&logo=windows&logoColor=white)
![Status](https://img.shields.io/badge/Status-Active%20Development-brightgreen?style=flat-square)

**Fiora** is an autonomous, multimodal desktop AI agent built for Windows. Designed to go beyond standard chat wrappers, Fiora combines real-time voice interaction, speaker verification, live screen vision, persistent memory, multi-LLM provider routing, and OS-level UI automation into a single hands-free assistant.

---

## Key Capabilities

- **Multi-LLM Provider Routing** (`providers.py`, `fiora_brain.py`) — Dynamically routes requests across Groq, Gemini (with multi-key rotation), OpenRouter, NVIDIA, and custom OpenAI-compatible endpoints for low-latency responses and fallback resilience.
- **Real-Time Voice & Speaker Lock** (`fiora_mic.py`, `stt_engine.py`, `fiora_voice.py`, `fish_tts.py`, `voice_lock.py`) — End-to-end voice pipeline with Whisper-based STT, custom voice synthesis/cloning, and speaker verification so Fiora responds specifically to its owner.
- **Screen Vision & Awareness** (`vision_agent.py`, `screen_watcher.py`) — Captures and interprets on-screen context to assist with active windows, apps, and visual tasks.
- **OS-Level & UI Automation** (`fiora_agent.py`, `fiora_ui_tools.py`, `fiora_sys_tools.py`, `fiora_macros.py`) — Executes system commands, interacts with Windows UI elements, monitors the clipboard (`fiora_clipboard.py`), and triggers custom automation routines.
- **Persistent Memory & Background Execution** (`fiora_memory.py`, `fiora_orb.py`, `Start_Fiora_Silent.vbs`) — Retains context across sessions, runs silently without a terminal window, and supports Windows auto-start (`Toggle_AutoStart.bat`).

---

## Architecture Overview

| Module | Responsibility |
| :--- | :--- |
| `fiora_v2.py` | Main orchestrator, hotkeys, mutex lock, and event loop |
| `fiora_brain.py` / `providers.py` | Core reasoning loop and multi-provider LLM client |
| `fiora_agent.py` / `fiora_*_tools.py` | Tool calling, Windows UI automation, and system controls |
| `vision_agent.py` / `screen_watcher.py` | Screen capture and visual understanding pipeline |
| `fiora_mic.py` / `stt_engine.py` | Continuous microphone capture and speech-to-text |
| `fiora_voice.py` / `fish_tts.py` / `nano_worker.py` | Text-to-speech playback and local voice synthesis |
| `voice_lock.py` | Speaker verification / voiceprint matching |
| `fiora_orb.py` | Floating desktop overlay UI |
| `fiora_memory.py` / `fiora_clipboard.py` | Long-term memory store and clipboard context tracking |

---

## Quick Start (Windows)

### 1. Clone the Repository
~~~bash
git clone https://github.com/FarexEclipsee/Fiora-desktop-agent.git
cd Fiora-desktop-agent
~~~

### 2. Configure API Keys
Copy the example secrets template and add your own API keys (real credentials are gitignored and never tracked):
~~~powershell
Copy-Item providers_secrets.example.json providers_secrets.json
~~~
Edit `providers_secrets.json` with your keys (Groq, Gemini, OpenRouter, NVIDIA, or custom endpoint).

### 3. Run Fiora
- **Standard mode:** Run `start_fiora.bat` or `python fiora_v2.py`
- **Silent background mode:** Run `Start_Fiora_Silent.vbs`
- **Auto-start on boot:** Run `Toggle_AutoStart.bat`

---

## Roadmap

- [x] Multi-provider LLM fallback & key rotation
- [x] Real-time voice pipeline + speaker verification lock
- [x] Screen vision & Windows UI/system tool-calling
- [ ] **Dynamic Island Desktop UI** — Replacing the legacy orb with a lightweight, frameless top-center overlay (`pywebview` + HTML/CSS)
- [ ] Standalone `.exe` packaging & system tray controller
- [ ] Demo GIF / architecture diagram

---

## Author

Built by **[FarexEclipsee](https://github.com/FarexEclipsee)**
