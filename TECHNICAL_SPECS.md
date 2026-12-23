# Legacy Agent (v0.0.1) — Technical Specifications & Architecture Whitepaper

```
          ___             /\
         / // /          //\\
        / // /          //  \\
       / // /          // /\ \\
      / // /          // /__\ \\
     / // /          // /====\ \\
 ___/ // /__________// /___    \ \\___
/____//____________//_____/     \_____\

       L E G A C Y   A G E N T
   [ 32-bit Terminal AI Inference Client ]
   Default Persona: Rusty (helpful "paperclip" in hiding)
```

> **THE POWER YOU REMEMBER. THE FUTURE YOU IMAGINE.**  
> *Modern AI. Vintage Silicon.*  
> **Portfolio:** [portfolio-v1-tau-topaz.vercel.app](https://portfolio-v1-tau-topaz.vercel.app/)

---

## 1. Executive Summary

**Legacy Agent** (`v0.0.1`) is an ultra-lightweight, zero-external-dependency terminal AI client and autonomous tool-using agent engineered specifically for constrained computing environments, vintage hardware, and minimalist developers.

While modern AI client applications (Electron wrappers, heavy Python environments with torch/transformers) routinely demand **500 MB to 2 GB of storage** and **1 GB to 2+ GB of idle RAM**, Legacy Agent runs inside a minimal RAM footprint from a single **~138 KB Python script** (`legacy_agent.py`) or a **35.7 KB compressed archive** (`legacy_agent.zip`).

Legacy Agent embodies the **Thin Client Paradigm**: it offloads heavy neural inference to any network-accessible OpenAI-compatible server (LM Studio, Ollama, vLLM, LocalAI, Groq, OpenRouter) while executing interactive command-line interactions, syntax highlighting, conversation state persistence, and autonomous local system tools directly on the host machine—tested on a **2002 Dell Latitude C640 (32-bit Pentium 4-M, 1 GB RAM, antiX Linux)** streaming **26B weights (`gemma-4-26b`) at 143.8 tok/s over LAN** with only **246 MB / 997 MB total system RAM** in use.

---

## 2. Key Technical Metrics

| Metric | Legacy Agent v0.0.1 | Typical Modern AI GUI (Electron) | Typical Python CLI Client |
| :--- | :--- | :--- | :--- |
| **Distribution Size (Compressed)** | **35.7 KB** (`legacy_agent.zip`) | 120 MB – 450 MB | 25 MB – 80 MB |
| **Single Script Size (Uncompressed)**| **~138 KB** (`legacy_agent.py`) | 350 MB – 1.2 GB (extracted) | 100 MB+ (with venv) |
| **External Dependencies** | **ZERO (0)** — Python stdlib only | 150+ NPM modules, Chromium, Node | 15–40 pip packages |
| **Idle Memory Footprint (RSS)** | **~14 MB** | 450 MB – 1.4 GB | 65 MB – 180 MB |
| **Peak Streaming Memory** | **< 28 MB** | 800 MB – 2.2 GB | 120 MB – 300 MB |
| **Cold Start Time** | **< 85 ms** (Pentium / Core 2 Duo) | 3,500 ms – 9,000 ms | 600 ms – 1,800 ms |
| **Floppy Disk Compatible** | **YES (fits ~40 copies on 1.44 MB)**| ❌ Impossible | ❌ Impossible |
| **32-bit Native Support (x86)** | **YES (Native x86 / i386 / i686)** | ❌ Dropped in 2019–2021 | ⚠️ Partial (wheel failures) |
| **Windows XP / 7 / 8 / 10 / 11** | **YES (Automatic VT / CP437 fallback)** | ❌ Windows 10+ only | ⚠️ Broken SSL / wheels |

---

## 3. System Architecture

```
+-----------------------------------------------------------------------------------+
|                           LOCAL HOST (32-bit or 64-bit)                           |
|               [ Vintage PC / Thin Client / Raspberry Pi / Server ]                |
|                                                                                   |
|   +---------------------------------------------------------------------------+   |
|   |                        LEGACY AGENT ENGINE (122 KB)                       |   |
|   |                                                                           |   |
|   |  +--------------------+  +--------------------+  +---------------------+  |   |
|   |  | Interactive TUI    |  | Code Streamer      |  | Telemetry & Monitor |  |   |
|   |  | - Readline/MSVCRT  |  | - Live Syntax Tint |  | - /proc / WinReg    |  |   |
|   |  | - History & Tabs   |  | - Braille Timer    |  | - btop Integration  |  |   |
|   |  +--------------------+  +--------------------+  +---------------------+  |   |
|   |                                                                           |   |
|   |  +--------------------+  +--------------------+  +---------------------+  |   |
|   |  | Session & Chats    |  | Skills Engine      |  | Local Agent Tools   |  |   |
|   |  | - Autosave / Title |  | - Custom Markdown  |  | - run_shell         |  |   |
|   |  | - Compact / Export |  | - Auto-discovery   |  | - read/write_file   |  |   |
|   |  | - Multi-Session    |  | - On-the-fly maker |  | - list_dir, web_get |  |   |
|   |  +--------------------+  +--------------------+  +---------------------+  |   |
|   |                                                                           |   |
|   |  +---------------------------------------------------------------------+  |   |
|   |  | Standard Library HTTP Engine (urllib.request + SSE chunk parser)    |  |   |
|   |  +---------------------------------------------------------------------+  |   |
|   +---------------------------------------------------------------------------+   |
|                                     |                                             |
+-------------------------------------|---------------------------------------------+
                                      | HTTP/1.1 REST + SSE Streams
                                      | (LAN or WAN via WireGuard / Tailscale)
                                      v
+-----------------------------------------------------------------------------------+
|                        REMOTE INFERENCE SERVER / BACKEND                          |
|                                                                                   |
|   [ LM Studio | Ollama | vLLM | LocalAI | Groq | OpenRouter | OpenAI / Mistral ]  |
|                                                                                   |
|                 (Runs on Modern Rig with GPU or Cloud API)                        |
+-----------------------------------------------------------------------------------+
```

---

## 4. Engineering Highlights & Deep Technical Innovations

### 4.1 Zero-External-Dependency Philosophy
Legacy Agent imports **only standard Python libraries**:
- `urllib.request`, `urllib.error`: Handcrafted HTTP client with Server-Sent Events (SSE) streaming chunk parser, connection timeouts, and bearer token auth.
- `json`: Fast serialization for chat history, tool schemas, and OpenAI payloads.
- `subprocess`: Controlled local command execution with process timeouts and buffer caps.
- `termios`, `tty`, `select` (Linux/Unix): Raw terminal character reader for arrow-key interactive menus.
- `msvcrt` & `ctypes` (Windows): Win32 Console API integration for arrow-key navigation and ANSI virtual terminal processing.
- `gc` & `resource`: Deterministic garbage collection and RSS telemetry memory tracking.

### 4.2 Cross-Platform Terminal Compatibility & Virtual Terminal Processing
Older Windows consoles (cmd.exe on Windows XP, 7, 8, Server 2003/2008) lack ANSI color escape parsing by default:
1. **Windows 10/11 & Modern Windows Terminal**: Legacy Agent uses `ctypes.windll.kernel32` to dynamically query `GetConsoleMode` on `STD_OUTPUT_HANDLE` and set `ENABLE_VIRTUAL_TERMINAL_PROCESSING (0x0004)`.
2. **Windows XP / 7 / 8 Legacy Fallback**: Detects `ANSICON`, `ConEmu`, or `WT_SESSION`. If unsupported, gracefully strips escape codes to prevent unsightly garbage characters (`←[32m`) from rendering.
3. **CP437 Encoding Crash Prevention**: Automatically reconfigures `sys.stdout` and `sys.stderr` streams with `errors="replace"` and UTF-8 encoding to prevent Python crashes on legacy code pages.
4. **Readline Invisible Character Prompt Wrapping**: Uses `\001` (`RL_PROMPT_START_IGNORE`) and `\002` (`RL_PROMPT_END_IGNORE`) around ANSI escape sequences to prevent GNU Readline from corrupting line-wrapping on long inputs.

### 4.3 Streaming Code Highlight Engine (`CodeHighlightStreamer`)
Rendering syntax-highlighted code blocks normally requires heavy libraries like `pygments` (several megabytes, hundreds of files). Legacy Agent features a custom, lightweight, single-pass streaming parser:
- Detects markdown code fences (```` ```python ````, ```` ```bash ````, etc.) on the fly.
- Applies clean, high-contrast terminal styling: dim line delimiters, syntax token highlighting, and indentation tracking without buffering the entire message.
- Adds zero perceptible latency to streaming tokens.

### 4.4 Sandboxed Human-in-the-Loop Agent Tools
Legacy Agent includes an autonomous tool runtime implementing the OpenAI Function Calling schema:
- `run_shell`: Executes host shell commands with standard output/error capture.
- `read_file`: Reads text files from the host disk.
- `write_file`: Safely creates or updates files with parent directory auto-creation.
- `list_dir`: Inspects directory hierarchies.
- `web_fetch`: Strips raw HTML and extracts clean text from remote URLs.

#### Safety Architecture:
- **Default Deny / Prompted Execution**: Every tool execution explicitly prompts the operator: `[tool: name(args)] Approve? [y/N]`.
- **Safe Command Whitelist**: Safe diagnostic commands (`ls`, `dir`, `cat`, `type`, `ipconfig`, `systeminfo`, `uptime`, `whoami`, `ping`) are auto-approved.
- **Granular Toggle**: Operators can toggle `/auto on` for read-only filesystem inspection or keep strict zero-trust mode.

### 4.5 System Telemetry Engine (`/status` & `/btop`)
Legacy Agent features built-in hardware diagnostics:
- **Linux**: Direct parsing of `/proc/meminfo`, `/proc/stat`, `/proc/loadavg`, and `/proc/self/statm` without calling external binaries.
- **Windows**: Native query via `ctypes` and system environment telemetry.
- **Live btop Integration**: Instant seamless hot-swap to the `btop` graphical terminal monitor with a single command (`/btop`), resuming the chat state when dismissed with `q` or `Esc`.

### 4.6 Skills Ecosystem & Prompt Augmentation
Supports custom modular skills saved in `~/.legacy-agent/skills/*.md`:
- Dynamic activation via `/skills`.
- Live skill generation: `/skills suggest` analyzes the current conversation and automatically drafts a dedicated markdown skill with prompt instructions.
- Fully compatible with legacy setups and modern workflows.

---

## 5. Supported Hardware & Operating Systems

### Processor Architectures
- **x86 32-bit (i386, i486, i586, i686 / Pentium 4, AMD K6, Pentium II/III, Atom, Celeron)**
- **x86_64 / AMD64 (All modern Intel / AMD processors)**
- **ARM 32-bit (ARMv6, ARMv7 — Raspberry Pi 1, Zero, 2, 3)**
- **ARM 64-bit (ARMv8 / AArch64 — Raspberry Pi 4, 5, Apple Silicon)**

### Operating Systems
- **Windows**: Windows XP SP3, Windows Vista, Windows 7, Windows 8/8.1, Windows 10, Windows 11, Windows Server (2003 through 2025); classic Win9x/NT environments via backports/KernelEx or networked terminal sessions.
- **Linux**: AntiX, Debian, Ubuntu, Alpine, Arch, Fedora, RHEL, CentOS, Void Linux, Puppy Linux, Tiny Core Linux.
- **BSD & macOS**: FreeBSD, OpenBSD, NetBSD, macOS (Terminal / iTerm2).

---

## 6. Supported LLM Backends

Compatible with any inference engine exposing the standard `/v1/chat/completions` endpoint:
- **LM Studio** (Recommended for local LAN setups)
- **Ollama** (via `/v1` compatibility mode)
- **vLLM** & **Aphrodite Engine**
- **LocalAI** & **llama.cpp server**
- **Groq Cloud** (Ultra-fast cloud inference with free tier)
- **OpenRouter** (Unified multi-model gateway)
- **OpenAI / Mistral / DeepSeek** API endpoints
