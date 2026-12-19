<div align="center">

# Fiora — Autonomous Multimodal Desktop AI Agent

**A hands-free, OS-level AI agent for Windows combining real-time voice, speaker verification, live screen vision, multi-LLM routing, persistent memory, and desktop UI automation.**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-Windows%2011-0078D6?style=for-the-badge&logo=windows&logoColor=white)
![Architecture](https://img.shields.io/badge/Architecture-Multimodal%20Agent-8A2BE2?style=for-the-badge)
![Status](https://img.shields.io/badge/Status-Active%20Development-2EA44F?style=for-the-badge)

</div>

---

## Table of Contents

- [Overview](#overview)
- [Why Fiora?](#why-fiora)
- [Core Capabilities](#core-capabilities)
- [System Architecture](#system-architecture)
- [Module Breakdown](#module-breakdown)
- [Security & Privacy Design](#security--privacy-design)
- [Installation & Setup](#installation--setup)
- [Running Fiora](#running-fiora)
- [Roadmap](#roadmap)
- [Author](#author)

---

## Overview

**Fiora** is an autonomous desktop assistant engineered from the ground up in Python for Windows. Instead of living inside a browser tab as a passive text chatbot, Fiora operates directly on the operating system—listening continuously via microphone, verifying the speaker's voiceprint, reading live screen context, routing reasoning across multiple LLM providers, and executing real desktop actions.

The project is built around modular subsystems so each layer (STT, TTS, Vision, Memory, Provider Routing, and UI Automation) can be upgraded or swapped independently without rewriting the core orchestrator.

---

## Why Fiora?

Most personal AI projects stop at a single API call wrapped in a terminal loop. Fiora tackles the harder systems-engineering problems behind a true **computer-use agent**:

- **Low-Latency Voice Loop:** Continuous microphone monitoring with Whisper-based transcription, voice activity handling, and low-latency speech synthesis.
- **Provider Resilience:** Automatic fallback and multi-key rotation across Groq, Google Gemini, OpenRouter, NVIDIA, and custom OpenAI-compatible endpoints to avoid single-provider rate limits.
- **Speaker Verification:** Voiceprint lock (`voice_lock.py`) ensures Fiora distinguishes its owner from background voices or media playback.
- **Real OS Control:** Direct interaction with Windows UI elements, applications, clipboard state, system controls, and custom multi-step automation routines.
- **Zero-Clutter Background Execution:** Designed to run silently via `Start_Fiora_Silent.vbs` with a lightweight floating overlay instead of occupying a console window.

---

## Core Capabilities

### 1. Multi-LLM Provider Routing
- Unified provider abstraction in `providers.py` supporting **Groq**, **Gemini (with multi-key rotation)**, **OpenRouter**, **NVIDIA**, and **custom endpoints**.
- Keeps fast conversational responses on ultra-low-latency models while routing heavier reasoning or vision tasks to capable multimodal models.

### 2. Real-Time Voice Pipeline & Speaker Lock
- **Input (`fiora_mic.py`, `stt_engine.py`):** Captures audio continuously and transcribes speech via Whisper/Groq pipelines.
- **Speaker Lock (`voice_lock.py`):** Compares incoming speech against a local voiceprint to prevent accidental triggers from other people or videos.
- **Output (`fiora_voice.py`, `fish_tts.py`, `nano_worker.py`, `clone_voice.py`):** Supports expressive TTS synthesis, Fish Audio API integration, and local ONNX/voice-cloning workers.

### 3. Screen Vision & Context Awareness
- **On-Demand Vision (`vision_agent.py`):** Captures the active screen to answer visual questions, debug errors, or guide UI interactions.
- **Ambient Monitoring (`screen_watcher.py`, `fiora_monitor.py`):** Tracks active window/screen state so Fiora understands what the user is working on in real time.

### 4. OS-Level & UI Automation
- **Agent Loop (`fiora_agent.py`, `fiora_tools.py`, `tools.py`):** Structured tool-calling layer bridging natural-language intent to executable actions.
- **UI & System Tools (`fiora_ui_tools.py`, `fiora_sys_tools.py`):** Launches desktop/web apps with smart fallbacks, inspects Windows UI trees, controls system settings, and automates keyboard/mouse workflows.
- **Macros & Routines (`fiora_macros.py`, `fiora_macros.json`, `fiora_minecraft_routine.py`):** Supports user-defined macro bindings and specialized multi-step automation routines.

### 5. Persistent Memory & Clipboard Intelligence
- **Long-Term Memory (`fiora_memory.py`):** Persists user preferences, context, and facts locally across sessions.
- **Clipboard Awareness (`fiora_clipboard.py`):** Tracks clipboard changes so Fiora can immediately summarize, translate, or act on copied content.

---

## System Architecture

~~~text
                     +-----------------------------------+
                     |         INPUT INTERFACES          |
                     |  Mic (STT) | Hotkeys | Screen/Clip|
                     +-----------------+-----------------+
                                       |
                                       v
                     +-----------------------------------+
                     |      VOICE LOCK & ORCHESTRATOR    |
                     |     (fiora_v2.py / voice_lock)    |
                     +-----------------+-----------------+
                                       |
                                       v
                     +-----------------------------------+
                     |       CORE BRAIN & MEMORY         |
                     |  (fiora_brain.py / fiora_memory)  |
                     +--------+-----------------+--------+
                              |                 |
                              v                 v
               +--------------------+   +--------------------+
               |  MULTI-LLM ROUTER  |   |   VISION PIPELINE  |
               |   (providers.py)   |   |  (vision_agent.py) |
               +--------------------+   +--------------------+
                              |
                              v
                     +-----------------------------------+
                     |      AGENT & TOOL EXECUTION       |
                     |  UI Automation | Sys Tools | Macro|
                     +-----------------+-----------------+
                                       |
                                       v
                     +-----------------------------------+
                     |         OUTPUT INTERFACES         |
                     |  TTS Voice Engine | Floating Orb  |
                     +-----------------------------------+
~~~

---

## Module Breakdown

| Module | Layer | Responsibility |
| :--- | :--- | :--- |
| `fiora_v2.py` | Orchestration | Main runtime, single-instance mutex, global hotkeys, and event loop |
| `fiora_brain.py` | Reasoning | Core conversational loop, prompt orchestration, and tool dispatch |
| `providers.py` | LLM Routing | Multi-provider client management, fallback logic, and key loading |
| `fiora_agent.py` | Autonomy | Multi-step task planning and agentic execution loop |
| `fiora_ui_tools.py` | Automation | Windows UI Automation (UIA), window focus, and input actions |
| `fiora_sys_tools.py` | System | OS-level utilities, app launching, volume/system controls |
| `fiora_tools.py` / `tools.py` | Tools | Core tool registry and web/app fallback handlers |
| `vision_agent.py` | Vision | Screenshot capture and multimodal visual analysis |
| `screen_watcher.py` | Context | Passive screen/window awareness and state tracking |
| `fiora_mic.py` / `stt_engine.py` | Audio In | Microphone capture, silence detection, and speech-to-text |
| `voice_lock.py` | Security | Local voiceprint verification to authenticate the primary speaker |
| `fiora_voice.py` / `fish_tts.py` | Audio Out | Speech synthesis, playback queue, and Fish TTS integration |
| `nano_worker.py` / `clone_voice.py` | Local TTS | Local voice model worker and reference voice cloning utilities |
| `fiora_orb.py` | UI Overlay | Always-on-top floating desktop status indicator |
| `fiora_memory.py` | Memory | Persistent JSON-backed long-term memory manager |
| `fiora_clipboard.py` | Context | Real-time clipboard monitoring and context injection |
| `fiora_macros.py` / `fiora_macros.json` | Macros | Custom shortcut and command macro definitions |
| `fiora_monitor.py` | Telemetry | Runtime health and pause/resume state monitoring |
| `fiora_minecraft_routine.py` | Routine | Specialized multi-step desktop automation workflow |
| `Start_Fiora_Silent.vbs` | Launcher | Launches Fiora headlessly with no visible terminal window |
| `Toggle_AutoStart.bat` | Launcher | Registers or removes Fiora from Windows startup |

---

## Security & Privacy Design

Because Fiora operates at the OS level and handles personal data, sensitive assets are strictly isolated from version control:

- **Externalized Credentials:** All API keys are loaded at runtime from `providers_secrets.json` (or environment variables) and excluded via `.gitignore`. Only `providers_secrets.example.json` is tracked.
- **Local-Only Personal State:** Long-term memory (`fiora_memory.json`), contacts, voiceprints (`voiceprint.pt`), audio recordings, logs, and browser profiles never leave the local machine.
- **Speaker Authentication:** `voice_lock.py` gates sensitive voice commands against a locally stored speaker embedding.

---

## Installation & Setup

### Prerequisites
- **OS:** Windows 10 / Windows 11
- **Python:** 3.10 or higher
- **API Keys:** At least one supported LLM provider key (Groq, Gemini, OpenRouter, NVIDIA, or custom OpenAI-compatible endpoint)

### 1. Clone the Repository
~~~bash
git clone https://github.com/FarexEclipsee/Fiora-desktop-agent.git
cd Fiora-desktop-agent
~~~

### 2. Create a Virtual Environment & Install Dependencies
~~~powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install openai requests pillow pyautogui psutil
~~~
*(Install additional optional packages for local voice/STT/vision modules such as `torch`, `onnxruntime`, `sounddevice`, or `faster-whisper` depending on which audio backend you enable.)*

### 3. Configure API Keys
Copy the template secrets file and fill in your credentials:
~~~powershell
Copy-Item providers_secrets.example.json providers_secrets.json
~~~

Example `providers_secrets.json`:
~~~json
{
  "GROQ_KEY": "YOUR_GROQ_KEY_HERE",
  "OPENROUTER_KEY": "YOUR_OPENROUTER_KEY_HERE",
  "NVIDIA_KEY": "YOUR_NVIDIA_KEY_HERE",
  "GEMINI_KEYS": [
    "YOUR_GEMINI_KEY_1",
    "YOUR_GEMINI_KEY_2"
  ],
  "CUSTOM_URL": "",
  "CUSTOM_KEY": "",
  "CUSTOM_MODEL": "auto"
}
~~~

---

## Running Fiora

| Mode | Command / File | Behavior |
| :--- | :--- | :--- |
| **Standard (Debug Console)** | `python fiora_v2.py` or `start_fiora.bat` | Runs with live console logs for development and debugging |
| **Silent Background Mode** | Double-click `Start_Fiora_Silent.vbs` | Runs completely hidden with no terminal window |
| **Windows Auto-Start** | Run `Toggle_AutoStart.bat` | Toggles automatic startup on Windows boot |

---

## Roadmap

- [x] Multi-provider LLM router with Gemini key rotation and fallback
- [x] End-to-end voice pipeline (STT + TTS + local voice cloning)
- [x] Speaker verification (`voice_lock.py`)
- [x] Screen vision & Windows UI/system tool-calling
- [x] Silent background launcher & auto-start toggle
- [ ] **Dynamic Island Desktop UI** — Migrating `fiora_orb.py` to a frameless, always-on-top Dynamic Island pill built with `pywebview` + HTML/CSS/JS
- [ ] **Standalone Desktop Packaging** — Bundling into a clean Windows `.exe` with a system tray controller
- [ ] **Architecture Walkthrough & Demo Media** — Adding live demo GIFs showing voice-to-desktop execution

---

## Author

Built and maintained by **[FarexEclipsee](https://github.com/FarexEclipsee)** — aspiring AI Engineer focused on multimodal systems, autonomous agents, and desktop-native AI interfaces.
