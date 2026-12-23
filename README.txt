============================================================
              Legacy Agent (legacy-agent) v0.0.1
        THE POWER YOU REMEMBER. THE FUTURE YOU IMAGINE.
    Lightweight 32-bit Terminal AI Client · Featuring Rusty
============================================================

Legacy Agent is a lightweight, zero-external-dependency terminal
AI chat client and tool-using agent designed to run smoothly on
legacy 32-bit and 64-bit systems (e.g. 1 CPU core, 512 MB - 1 GB RAM).
Default Persona: Rusty   (helpful "paperclip" in hiding)

SYSTEM REQUIREMENTS:
--------------------
- Python 3.7+ (32-bit or 64-bit)
- No pip packages required! (Uses Python standard library only)
- Windows (XP/7/8/10/11, Server) or Linux (AntiX, Debian, Ubuntu, etc.)

HOW TO RUN:
-----------
On Windows:
  Double-click `start.bat` (or open cmd and run: start.bat)
  Or run: python legacy_agent.py --show-logo

On Linux:
  Run in terminal:
    chmod +x start.sh
    ./start.sh
  Or run directly:
    python3 legacy_agent.py

KEY COMMANDS IN CHAT:
---------------------
  /models          Browse & select models (interactive arrow keys)
  /model [name]    Switch model or filter by name
  /endpoint [url]  View, test, or switch API server URL live
  /key [token]     View, set, or clear Bearer API key (Groq, OpenRouter, etc.)
  /status          Active system hardware, RAM, CPU & telemetry (winreg/proc)
  /btop            Launch btop graphical monitor (press 'q' to return to chat)
  /chats           Browse, load, or delete saved chats (interactive)
  /load [name]     Load a previous chat session
  /save [name]     Save current chat session to history
  /title [name]    Rename current conversation title
  /delete [name]   Delete a saved chat from history
  /skills          Skills manager (list, on/off, new, suggest from chat)
  /role [name]     Switch role preset (rusty, coder, sysadmin, winadmin, concise)
  /system [text]   View or set custom system prompt
  /logo            Display Rusty's mascot banner logo
  /agent on|off    Enable or disable agentic tool use (run commands, files)
  /auto on|off     Toggle auto-approve for safe read tools (read_file, list_dir, web)
  /undo            Pop and discard the last chat turn
  /copy            Copy last assistant response to OS clipboard
  /export [file]   Export chat session to formatted Markdown (.md)
  /context [val]   View or set context token limit (e.g. 4096, 8192)
  /temp [val]      View or adjust generation temperature (e.g. 0.2, 0.7)
  /tokens [val]    View or adjust max response tokens (e.g. 1024, 2048)
  /paste           Enter multi-line paste mode (finish with '.')
  /compact         Summarize older messages to save context memory
  /clear           Clear current conversation
  /retry           Re-send the last user prompt
  !<cmd>           Run a local shell command (use '!cd <dir>' to navigate)
  /help            Show commands, safety information, and documentation
  /quit            Exit application (safely prompts to save or discard chat)

TERMINAL NAVIGATION & HISTORY:
------------------------------
- Tab key: Auto-completes commands (/m<Tab>), models, roles, skills, and chat files
- Up/Down arrows: Cycles prompt history across sessions (stored in ~/.legacy-agent/history)

MULTI-LINE INPUT:
-----------------
- Shift+Enter (in supported terminals)
- Trailing backslash (\) + Enter to continue on next line
- Triple-quotes (""") to open and close multi-line code blocks
- /paste command for pasting large code blocks or logs

NOTES:
------
- Configuration is stored in:
    Linux:   ~/.legacy-agent/config.json
    Windows: %USERPROFILE%\.legacy-agent\config.json
- Skills are stored in:
    Linux:   ~/.legacy-agent/skills/
    Windows: %USERPROFILE%\.legacy-agent\skills/
  (Backward-compatible with legacy ~/.lmchat directory)
============================================================
