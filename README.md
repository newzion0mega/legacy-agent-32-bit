# Legacy Agent (legacy-agent) v0.0.1

<div align="center">

  <img src="promo_assets/brand_logo_card.png" alt="Legacy Agent Logo" width="550"/>

  <h3>THE POWER YOU REMEMBER. THE FUTURE YOU IMAGINE.</h3>
  <p><strong>Modern AI. Vintage Silicon. Featuring Rusty, your 32-bit terminal assistant.</strong></p>
  <p><a href="https://portfolio-v1-tau-topaz.vercel.app/"><strong>portfolio-v1-tau-topaz.vercel.app</strong></a></p>

[![Python Version](https://img.shields.io/badge/python-3.7%2B-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0%20pip%20packages-brightgreen.svg)]()
[![Archive Size](https://img.shields.io/badge/archive%20size-35.7%20KB-orange.svg)]()
[![RAM Footprint](https://img.shields.io/badge/idle%20RAM-~14%20MB-purple.svg)]()
[![Architecture](https://img.shields.io/badge/arch-x86%2032--bit%20%7C%2064--bit%20%7C%20ARM-red.svg)]()

</div>

---

## 🌟 Overview

**Legacy Agent** is a lightweight, zero-external-dependency terminal AI chat client and autonomous tool-using agent designed to run smoothly on legacy 32-bit and 64-bit systems (e.g. 1 CPU core, 512 MB – 1 GB RAM).

Give your Pentium 4, your K6, your beloved classic machine the spark of intelligence. The box runs **NO inference locally**—it is a thin client that talks to an OpenAI-compatible server (LM Studio, Ollama, vLLM, LocalAI, Groq, OpenRouter) over the network and executes local tools on your behalf when agent mode is enabled.

<div align="center">
  <img src="promo_assets/retro_magazine_ad_robot.jpg" alt="Legacy Agent Retro Ad" width="850"/>
</div>

---

## ⚡ Highlights

- **Breathe New Life into Older Processors**: Real-time AI processing and tool interaction on 32-bit x86 (Pentium, K6, Atom, Celeron), 64-bit, and ARM hardware.
- **Zero Pip Dependencies**: Runs entirely on the Python Standard Library (`urllib.request`, `json`, `subprocess`, `termios`/`msvcrt`). No virtual environments, no broken wheels.
- **Microscopic Size**: The entire distribution (`legacy_agent.zip`) is **35.7 KB**—meaning you can fit ~40 copies on a single 1.44 MB 3.5" floppy disk.
- **Verified on 2002 Hardware**: Tested on a **2002 Dell Latitude C640 (32-bit Pentium 4-M)** running **antiX Linux** (246 MB / 997 MB total system RAM used), streaming 26B weights (`gemma-4-26b`) at **143.8 tok/s** over LAN.
- **Meet Rusty**: Features **Rusty**, a weathered retro paperclip assistant (`--show-logo` / `/logo`) rendered in 256-color ANSI art.
- **Seamless Integration with Legacy OSs**: Works out of the box on Windows XP SP3, 7, 8, 10, 11, Windows Server, and 32-bit Linux (AntiX, Debian, Alpine, Puppy Linux).
- **Interactive TUI**: Arrow-key model selection, multi-turn chat browser with autosave, dynamic Markdown skills manager, and single-pass live syntax highlighting.
- **Autonomous Tool Calling**: Supports local shell execution (`run_shell`), file read/write (`read_file`, `write_file`), directory inspection (`list_dir`), and clean text web fetching (`web_fetch`) with default-deny human verification.
- **Live Hardware Telemetry**: Instant CPU, process RSS, and memory reporting via `/status` and hot-swap integration with the `btop` graphical terminal monitor (`/btop`).

<div align="center">
  <img src="promo_assets/retro_magazine_ad_operator.jpg" alt="Future-Proof Your Past" width="850"/>
</div>

---

## 📊 Spec Comparison

| Feature | Legacy Agent v0.0.1 | Typical Modern AI Desktop App |
| :--- | :--- | :--- |
| **Download Size** | **35.7 KB** (Zip) | 150 MB – 500 MB+ |
| **Memory (Idle RSS)** | **~14 MB** | 450 MB – 1.4 GB |
| **External Dependencies** | **0** (Python stdlib only) | 100+ NPM packages, Chromium runtime |
| **Cold Start Time** | **< 85 ms** | 3 – 8 seconds |
| **Floppy Disk Compatible** | **Yes (1.44 MB holds ~40 copies)** | ❌ No |
| **Runs on 32-bit Hardware**| **Yes (Native x86 i386 / i686)** | ❌ No (64-bit only) |
| **Windows XP / 7 Support** | **Yes (VT-100 & CP437 fallbacks)** | ❌ Windows 10/11 only |

---

## 🚀 Quickstart

### 1. Download & Extract
Download `legacy_agent.zip` (35.7 KB) or clone this repository:
```bash
git clone https://github.com/newzion0mega/legacy-agent-32-bit.git
cd legacy-agent-32-bit
```

### 2. Run Instantly

#### On Windows:
Double-click `start.bat` or run:
```cmd
start.bat
```

#### On Linux / macOS / Raspberry Pi:
```bash
chmod +x start.sh
./start.sh
```
*(Or execute directly with `python3 legacy_agent.py`)*

---

## ⌨️ Interactive Commands

| Command | Description |
| :--- | :--- |
| `/models` | Interactive arrow-key model browser and live switcher |
| `/model [name]` | Switch model directly or filter by name |
| `/endpoint [url]` | View, test, or switch API server URL live |
| `/key [token]` | Set or clear Bearer API key (for Groq, OpenRouter, OpenAI) |
| `/status` | Active hardware telemetry (RAM, CPU, Process RSS, OS) |
| `/btop` | Launch graphical `btop` monitor (`q` to return to chat) |
| `/chats` | Interactive arrow-key saved chat browser and loader |
| `/load [name]` | Load a previous chat session |
| `/save [name]` | Save current conversation |
| `/title [name]` | Rename the current session title |
| `/delete [name]` | Delete a saved session from disk |
| `/skills` | Skills manager: list, toggle, create, or suggest from chat |
| `/role [name]` | Switch system role (`rusty`, `coder`, `sysadmin`, `winadmin`, `concise`) |
| `/system [text]` | Set custom system prompt |
| `/logo` | Display Rusty's interlocking LA & paperclip ASCII banner |
| `/agent on\|off` | Toggle autonomous tool use mode (default: off) |
| `/auto on\|off` | Toggle auto-approval for safe read tools (default: off) |
| `/undo` | Pop and discard the last chat turn |
| `/copy` | Copy last assistant response to system clipboard |
| `/export [file]` | Export conversation to formatted Markdown (`.md`) |
| `/context [val]` | View or set context token limit (e.g. 4096, 8192) |
| `/temp [val]` | View or set generation temperature |
| `/tokens [val]` | View or set max generation tokens |
| `/paste` | Enter multi-line paste mode (finish with '.') |
| `/compact` | Summarize older conversation turns to save context |
| `/clear` | Clear current conversation history |
| `/retry` | Re-send your last user prompt |
| `!<cmd>` | Execute a local shell command directly (e.g. `!dir` or `!cd ..`) |
| `/help` | View comprehensive command help & safety details |
| `/quit` | Safely exit (prompts to save or discard conversation) |

---

## 🛡️ Safety & Agentic Tools

When agent mode is enabled (`/agent on`), Legacy Agent equips the AI with structured function-calling tools:

1. `run_shell`: Execute shell commands on the local operating system.
2. `read_file`: Inspect contents of files on disk.
3. `write_file`: Create or edit files.
4. `list_dir`: Traverse filesystem hierarchies.
5. `web_fetch`: Scrape clean text from HTTP/HTTPS URLs.

**Human-in-the-Loop Protection:**  
By default, every single tool call prompts the operator for approval:
```text
  [Tool Call] run_shell: netstat -ano
  Approve execution? [y/N]: 
```
Safe diagnostic commands (`ls`, `dir`, `echo`, `ipconfig`, `systeminfo`, `cat`, etc.) and read-only tools can be automatically approved by enabling `/auto on`.

---

## 🌐 Portfolio

Check out more projects on my portfolio: **[portfolio-v1-tau-topaz.vercel.app](https://portfolio-v1-tau-topaz.vercel.app/)**
