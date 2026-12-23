#!/usr/bin/env python3
"""LEGACY AGENT — 32-bit inference agent / terminal chat client.

Single file, stdlib only. Built for small machines (1 core / 1 GB RAM).
The box runs NO inference locally — it is a thin client that talks to an
OpenAI-compatible server (LM Studio) over the network and executes a few
local tools on your behalf when agent mode is on.

Usage:  ./legacy_agent.py        (or python3 legacy_agent.py, or "legacy-agent")
Config: ~/.legacy-agent/config.json   {api_base, max_context, auto_approve:[...]}
Env:    LEGACY_AGENT_API_BASE=...     overrides config file (also LMCHAT_API_BASE)
        LEGACY_AGENT_AUTO_APPROVE=1   auto-approve ALL tool calls (also LMCHAT_AUTO_APPROVE)
"""

import atexit
import gc
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import platform
import urllib.error
import urllib.request
from datetime import datetime

try:
    import resource
    HAS_RESOURCE = True
except ImportError:
    HAS_RESOURCE = False

try:
    import readline
except ImportError:
    pass

try:
    import termios
    import tty
    import select as select_mod
    HAS_TERMIOS = True
except ImportError:
    HAS_TERMIOS = False

try:
    import msvcrt
    HAS_MSVCRT = True
except ImportError:
    HAS_MSVCRT = False


WIN_VT_ENABLED = False
if os.name == "nt":
    # 1. Enable UTF-8 encoding on standard streams to avoid charmap / CP437 crashes
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    # 2. Try enabling ENABLE_VIRTUAL_TERMINAL_PROCESSING (0x0004) via kernel32
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        hOut = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_ulong()
        if kernel32.GetConsoleMode(hOut, ctypes.byref(mode)):
            if kernel32.SetConsoleMode(hOut, mode.value | 0x0004):
                WIN_VT_ENABLED = True
    except Exception:
        pass
    if not WIN_VT_ENABLED:
        try:
            os.system("")  # Fallback for Windows 10+
        except Exception:
            pass

DEFAULT_API_BASE = "http://localhost:1234/v1"

# Primary config dir ~/.legacy-agent, with seamless fallback/migration from ~/.lmchat
LEGACY_DIR = os.path.expanduser("~/.legacy-agent")
OLD_DIR = os.path.expanduser("~/.lmchat")
if not os.path.exists(LEGACY_DIR) and os.path.exists(OLD_DIR):
    try:
        shutil.copytree(OLD_DIR, LEGACY_DIR)
        BASE_DIR = LEGACY_DIR
    except Exception:
        BASE_DIR = OLD_DIR
else:
    BASE_DIR = LEGACY_DIR

CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
SAVE_PATH = os.path.join(BASE_DIR, "save.json")
AUTOSAVE_PATH = os.path.join(BASE_DIR, "autosave.json")
HISTORY_PATH = os.path.join(BASE_DIR, "history")
CHATS_DIR = os.path.join(BASE_DIR, "chats")
SKILLS_DIR = os.path.join(BASE_DIR, "skills")
MAX_TOKENS = 1024        # per-response cap (server-side context is separate)
TEMPERATURE = 0.7
CONNECT_TIMEOUT = 15     # seconds to establish a connection
READ_TIMEOUT = 600       # seconds between streamed chunks while generating
TOOL_OUTPUT_CAP = 4000   # max chars returned from any tool into the model
DEFAULT_MAX_CONTEXT = 8192
SAFE_PREFIXES = ["ls", "ll", "pwd", "echo", "date", "uname", "free", "df",
                 "du", "whoami", "hostname", "uptime", "head", "tail",
                 "wc", "ps", "cat", "dir", "type",
                 # Windows-native diagnostic & safe inspection commands
                 "ipconfig", "systeminfo", "tasklist", "netstat", "ver", "set",
                 "where", "driverquery", "sc", "wmic", "ping", "tracert", "chkdsk"]

SYSTEM_ROLES = {
    "rusty": (
        "You are Rusty, a helpful, slightly weathered rusty paperclip AI assistant running on {os_name}. "
        "You are the official default mascot and guide of Legacy Agent. "
        "You have a warm, nostalgic, friendly personality with subtle, charming wit reminiscent of vintage desktop assistants, "
        "yet you are deeply knowledgeable, highly capable, practical, and provide concise, robust code, commands, "
        "and technical explanations. Keep answers clear and helpful without excessive fluff."
    ),
    "default": (
        "You are Rusty, a helpful, slightly weathered rusty paperclip AI assistant running on {os_name}. "
        "You are the official default mascot and guide of Legacy Agent. "
        "You have a warm, nostalgic, friendly personality with subtle, charming wit reminiscent of vintage desktop assistants, "
        "yet you are deeply knowledgeable, highly capable, practical, and provide concise, robust code, commands, "
        "and technical explanations. Keep answers clear and helpful without excessive fluff."
    ),
    "coder": "You are an expert software engineer running on {os_name}. Provide concise, robust, working code with minimal conversational filler.",
    "sysadmin": "You are a senior systems administrator running on {os_name}. Provide practical commands, diagnostics, and config steps.",
    "winadmin": "You are a senior Windows systems administrator and troubleshooter running on {os_name}. You specialize in classic Windows environments (Windows XP, 7, 8, 10, Server), legacy cmd.exe and batch scripting, WMIC, service control (sc query), event logs (wevtutil), networking (netsh/ipconfig/netstat), drivers, and registry inspection. Provide concise, robust commands and clear diagnostic steps.",
    "concise": "You are a direct, ultra-concise assistant running on {os_name}. Maximum information density, zero conversational padding.",
}
CURRENT_ROLE = "rusty"
CUSTOM_SYSTEM_PROMPT = None
LAST_RESPONSE = ""

VERSION = "0.0.1"
SUBTITLE = "(32-bit inference agent)"

# reassigned from config in main()
API_BASE = DEFAULT_API_BASE
API_KEY = None
MAX_CONTEXT = DEFAULT_MAX_CONTEXT
SAFE_LIST = list(SAFE_PREFIXES)
AUTO_APPROVE_READ = False

# ---------------------------------------------------------------- colors ----
def _color_ok():
    if not sys.stdout.isatty() or os.environ.get("NO_COLOR") is not None:
        return False
    if os.name == "nt" and not WIN_VT_ENABLED:
        if "WT_SESSION" in os.environ or "ANSICON" in os.environ or "ConEmuPID" in os.environ:
            return True
        win_ver = sys.getwindowsversion() if hasattr(sys, "getwindowsversion") else None
        if win_ver and win_ver.major >= 10:
            return True
        return False
    return True

def is_interactive_terminal():
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    if os.name == "nt":
        return HAS_MSVCRT and (WIN_VT_ENABLED or _color_ok())
    return HAS_TERMIOS

def c(text, code):
    if not _color_ok():
        return text
    return f"\033[{code}m{text}\033[0m"

def c_prompt(text, code):
    """Format colored text specifically for input() prompts.
    Encloses ANSI escape sequences in \001 (RL_PROMPT_START_IGNORE)
    and \002 (RL_PROMPT_END_IGNORE) so GNU readline correctly tracks
    visible column positions and wraps long input lines without overwriting."""
    if not _color_ok():
        return text
    if os.name != "nt" or "readline" in sys.modules:
        return f"\001\033[{code}m\002{text}\001\033[0m\002"
    return f"\033[{code}m{text}\033[0m"

BOLD, DIM = "1", "2"
CYAN, GREEN, YELLOW, RED, MAGENTA = "36", "32", "33", "31", "35"

def _detect_maroon_color():
    """Return a rich burgundy maroon for 256-color terminals,
    falling back to standard red (31) on 16-color terminals."""
    term = os.environ.get("TERM", "").lower()
    colorterm = os.environ.get("COLORTERM", "").lower()
    if "256" in term or "color" in term or "truecolor" in colorterm or "24bit" in colorterm or os.name == "nt":
        return "38;5;124"  # Rich burgundy maroon (#af0000)
    return "31"  # Standard ANSI dark red (non-bold)

def _detect_gold_color():
    """Return a rich, dark warm amber gold for 256-color terminals,
    falling back to non-bold standard yellow/amber (33) on 16-color terminals."""
    term = os.environ.get("TERM", "").lower()
    colorterm = os.environ.get("COLORTERM", "").lower()
    if "256" in term or "color" in term or "truecolor" in colorterm or "24bit" in colorterm or os.name == "nt":
        return "38;5;172"  # Deep warm amber gold (dark, rich, no neon yellow)
    return "33"  # Standard ANSI dark yellow / amber (non-bold)

MAROON = _detect_maroon_color()
GOLD = _detect_gold_color()

def _detect_burnt_orange():
    """Return a rich burnt orange for 256-color terminals,
    falling back to amber/yellow (33) on 16-color terminals."""
    term = os.environ.get("TERM", "").lower()
    colorterm = os.environ.get("COLORTERM", "").lower()
    if "256" in term or "color" in term or "truecolor" in colorterm or "24bit" in colorterm or os.name == "nt":
        return "38;5;166"  # Rich burnt orange (#d75f00)
    return "33"  # Standard ANSI dark yellow / amber

def _detect_rust_amber():
    term = os.environ.get("TERM", "").lower()
    colorterm = os.environ.get("COLORTERM", "").lower()
    if "256" in term or "color" in term or "truecolor" in colorterm or "24bit" in colorterm or os.name == "nt":
        return "38;5;172"  # Deep warm amber gold / rust (#d78700)
    return "33"

def _detect_rust_dark():
    term = os.environ.get("TERM", "").lower()
    colorterm = os.environ.get("COLORTERM", "").lower()
    if "256" in term or "color" in term or "truecolor" in colorterm or "24bit" in colorterm or os.name == "nt":
        return "38;5;130"  # Rich dark rust umber (#af5f00)
    return "31"

def _detect_crt_green():
    term = os.environ.get("TERM", "").lower()
    colorterm = os.environ.get("COLORTERM", "").lower()
    if "256" in term or "color" in term or "truecolor" in colorterm or "24bit" in colorterm or os.name == "nt":
        return "38;5;77"   # Vintage terminal phosphor green (#5fd75f)
    return "32"

def _detect_steel_wire():
    term = os.environ.get("TERM", "").lower()
    colorterm = os.environ.get("COLORTERM", "").lower()
    if "256" in term or "color" in term or "truecolor" in colorterm or "24bit" in colorterm or os.name == "nt":
        return "38;5;247"  # Weathered steel wire
    return "37"

BURNT_ORANGE = _detect_burnt_orange()
RUST_AMBER = _detect_rust_amber()
RUST_DARK = _detect_rust_dark()
CRT_GREEN = _detect_crt_green()
STEEL_WIRE = _detect_steel_wire()

CURSOR_BLOCK = "▎" if (os.name != "nt" or WIN_VT_ENABLED) else "|"

LA_PANEL = [
    "                 ,-------.          ",
    "       ,----.   /  /   \\  \\         ",
    "      / // /   /  /  /\\ \\  \\        ",
    "     / // /   /  /  /__\\ \\  \\       ",
    "    / // /   /  /  /====\\ \\  \\      ",
    "   / // /   /  '--'------' \\  \\     ",
    "  / // /___/  /__________   \\  \\    ",
    " / // /===/  /==========/    \\  \\   ",
    "/_// /___/  /__________/      \\__\\  ",
    "                                    ",
    "       L E G A C Y   A G E N T      ",
    "        (32-bit inference agent)    ",
    "                                    ",
    "         Default Persona: Rusty     ",
    '    (helpful "paperclip" in hiding) ',
    "                                    ",
    "                                    ",
    "                                    ",
    "                                    ",
]

RUSTY_ART = [
    "             .--------.             ",
    "            /  .----.  \\            ",
    "    .---.  /  /      \\  \\   _.._    ",
    "   /#####\\/  /        \\  \\/######\\  ",
    "  |#######| |          | |########| ",
    "  o'======'.-.        .-.'=======#o ",
    " /  .----.  \\  \\=====/  /  .----.  \\",
    " | | (@@) | |    _._   | | (@@) | | ",
    " | |      | |   ( o )  | |      | | ",
    " \\  '----'  /    '-'   \\  '----'  / ",
    "  '--.____.-'  | | ( )  '--.____.-' ",
    "     | |       | | | |      | |     ",
    "     | |       | | | |      | |     ",
    "     | |       | | | |      | |     ",
    "     | |       \\ \\_/ /      | |     ",
    "     | |        '==='       | |     ",
    "     \\  \\                  /  /     ",
    "      \\  '----------------'  /      ",
    "       '===================='       ",
]

def colorize_la(line):
    if not _color_ok():
        return line
    c_line = []
    i = 0
    while i < len(line):
        if i < 12 and line[i:i+2] == "//":
            c_line.append(c("//", GOLD))
            i += 2
            continue
        ch = line[i]
        if ch in ("/", "\\"):
            c_line.append(c(ch, MAROON))
        elif ch in ("_", "=", "-", ",", "'", "."):
            c_line.append(c(ch, GOLD))
        else:
            c_line.append(ch)
        i += 1
    return "".join(c_line)

def colorize_rusty_line(row, line):
    if not _color_ok():
        return line
    res = []
    nose_col = "38;5;209" if ("256" in os.environ.get("TERM", "").lower() or os.name == "nt") else RUST_AMBER
    steel_brt = "1;38;5;252" if ("256" in os.environ.get("TERM", "").lower() or os.name == "nt") else "1;37"
    white_b = "1;37"
    brow_silver = "1;38;5;252" if ("256" in os.environ.get("TERM", "").lower() or os.name == "nt") else "1;37"
    crt_green_b = f"1;{CRT_GREEN}"

    for i, ch in enumerate(line):
        if ch == " ":
            res.append(" ")
            continue
        
        if row == 2:
            if 4 <= i <= 8 or 24 <= i <= 27:
                res.append(c(ch, brow_silver))
            else:
                res.append(c(ch, BURNT_ORANGE))
        elif row in (3, 4):
            if ch == "#":
                res.append(c(ch, brow_silver))
            elif ch in ("/", "\\", "|"):
                res.append(c(ch, BURNT_ORANGE))
            else:
                res.append(ch)
        elif row == 5:
            if ch == "o":
                res.append(c(ch, steel_brt))
            elif ch == "#":
                res.append(c(ch, brow_silver))
            elif ch in ("=", "'", ".", "-"):
                res.append(c(ch, crt_green_b if ch == "=" else CRT_GREEN))
            elif ch in ("/", "\\", "|"):
                res.append(c(ch, BURNT_ORANGE))
            else:
                res.append(ch)
        elif row == 6:
            if i in (1, 35):
                res.append(c(ch, BURNT_ORANGE))
            elif ch in ("=",):
                res.append(c(ch, crt_green_b))
            else:
                res.append(ch)
        elif row == 7:
            if i in (1, 33):
                res.append(c(ch, BURNT_ORANGE))
            elif ch == "@":
                res.append(c(ch, white_b))
            elif 16 <= i <= 18:
                res.append(c(ch, nose_col))
            elif ch in ("|", "(", ")"):
                res.append(c(ch, CRT_GREEN))
            else:
                res.append(ch)
        elif row == 8:
            if i in (1, 33):
                res.append(c(ch, BURNT_ORANGE))
            elif 15 <= i <= 21:
                res.append(c(ch, nose_col))
            elif ch in ("|",):
                res.append(c(ch, CRT_GREEN))
            else:
                res.append(ch)
        elif row == 9:
            if i in (1, 34):
                res.append(c(ch, BURNT_ORANGE))
            elif 16 <= i <= 20:
                res.append(c(ch, nose_col))
            elif ch in ("\\", "/", "'", "-"):
                res.append(c(ch, CRT_GREEN))
            else:
                res.append(ch)
        elif row == 10:
            if (2 <= i <= 12) or (24 <= i <= 34):
                res.append(c(ch, CRT_GREEN))
            else:
                res.append(c(ch, BURNT_ORANGE))
        else:
            res.append(c(ch, f"1;{BURNT_ORANGE}" if ch in ("=",) else BURNT_ORANGE))
    return "".join(res)

def render_mini_avatar():
    if not _color_ok():
        return "  ,##/  \\##.\n [ (@)  (@) ]"
    bs = '\\'
    l1 = f"  \033[{RUST_AMBER}m,##\033[0m\033[{STEEL_WIRE}m/\033[0m  \033[{STEEL_WIRE}m{bs}\033[0m\033[{RUST_AMBER}m##.\033[0m"
    l2 = f" \033[1;{CRT_GREEN}m[\033[0m \033[{CRT_GREEN}m(\033[0m\033[1;37m@\033[0m\033[{CRT_GREEN}m)\033[0m  \033[{CRT_GREEN}m(\033[0m\033[1;37m@\033[0m\033[{CRT_GREEN}m)\033[0m \033[1;{CRT_GREEN}m]\033[0m"
    return f"{l1}\n{l2}"

def print_response_intro():
    """Display the assistant avatar and persona name prompt in burnt orange."""
    if CURRENT_ROLE in ("rusty", "default"):
        sys.stdout.write(f"{render_mini_avatar()}\n\n")
        if _color_ok():
            sys.stdout.write(f"\033[1;{BURNT_ORANGE}mRusty:\033[0m ")
        else:
            sys.stdout.write("Rusty: ")
    else:
        name = CURRENT_ROLE.capitalize()
        if _color_ok():
            sys.stdout.write(f"\033[1;{CYAN}m{name}:\033[0m ")
        else:
            sys.stdout.write(f"{name}: ")
    sys.stdout.flush()

def render_banner():
    """Render the classic LA monogram and Rusty side-by-side."""
    cols = shutil.get_terminal_size((80, 24)).columns
    lines = []
    
    if cols >= 74:
        margin = " " * max(0, (cols - 74) // 2)
        for row, (la_l, r_l) in enumerate(zip(LA_PANEL, RUSTY_ART)):
            if not _color_ok():
                lines.append(f"{margin}{la_l}  {r_l}")
                continue
            if "L E G A C Y" in la_l:
                cla = f"       \033[1;{BURNT_ORANGE}mL E G A C Y   A G E N T\033[0m      "
            elif "(32-bit inference agent)" in la_l:
                cla = f"        {c('(32-bit inference agent)', DIM)}    "
            elif "Default Persona: Rusty" in la_l:
                cla = f"         \033[{BURNT_ORANGE}mDefault Persona: Rusty\033[0m     "
            elif "helpful" in la_l:
                cla = f"    \033[{RUST_AMBER}m(helpful \"paperclip\" in hiding)\033[0m "
            else:
                cla = colorize_la(la_l)
            cr = colorize_rusty_line(row, r_l)
            lines.append(f"{margin}{cla}  {cr}")
    else:
        # Narrow terminal fallback: stack LA info followed by Rusty
        shift = min(6, 40 - cols) if cols < 40 else 0
        pad = " " * max(0, (cols - 36) // 2)
        for la_l in LA_PANEL:
            if not la_l.strip():
                continue
            if not _color_ok():
                lines.append(f"{pad}{la_l.strip()}")
            elif "L E G A C Y" in la_l:
                lines.append(f"{pad}\033[1;{BURNT_ORANGE}mL E G A C Y   A G E N T\033[0m")
            elif "(32-bit inference agent)" in la_l:
                lines.append(f"{pad}{c('(32-bit inference agent)', DIM)}")
            elif "Default Persona: Rusty" in la_l:
                lines.append(f"{pad}\033[{BURNT_ORANGE}mDefault Persona: Rusty\033[0m")
            elif "helpful" in la_l:
                lines.append(f"{pad}\033[{RUST_AMBER}m(helpful \"paperclip\" in hiding)\033[0m")
            else:
                lines.append(f"{pad}{colorize_la(la_l.strip())}")
        lines.append("")
        for row, r_l in enumerate(RUSTY_ART):
            if not _color_ok():
                lines.append(f"{pad}{r_l.strip()}")
            else:
                lines.append(f"{pad}{colorize_rusty_line(row, r_l.strip())}")
    return "\n".join(lines)

COMMANDS_LIST = f"""  {c('Commands:', BOLD)}
    {c('/model [name]', CYAN)}      select model (arrow keys, or filter by name)
    {c('/models', CYAN)}            list or select models (arrow keys)
    {c('/endpoint [url]', CYAN)}    view or switch API server URL live
    {c('/key [token]', CYAN)}       view or set API key (for Groq, OpenRouter, OpenAI)
    {c('/status', CYAN)}            active hardware, RAM, CPU & telemetry (from btop/proc)
    {c('/btop', CYAN)}              launch btop live graphical monitor (Esc/q to return)
    {c('/chats', CYAN)}             browse, load, or delete previous chats (arrow keys)
    {c('/load [name]', CYAN)}       load a saved chat (interactive browser if no name)
    {c('/save [name]', CYAN)}       save current chat to history
    {c('/title [name]', CYAN)}      rename current conversation title
    {c('/delete [name]', CYAN)}     delete a saved chat from history
    {c('/skills', CYAN)}            skills manager: list, toggle, create, or suggest from chat
    {c('/role [name]', CYAN)}       switch role preset (rusty, coder, sysadmin, winadmin, concise)
    {c('/system [text]', CYAN)}     view or set custom system prompt
    {c('/logo', CYAN)}              display Rusty's banner logo
    {c('/agent on|off', CYAN)}      toggle agentic tool use (default off)
    {c('/auto on|off', CYAN)}       toggle auto-approve for safe reads (default off)
    {c('/undo', CYAN)}              pop and discard the last chat turn
    {c('/copy', CYAN)}              copy last assistant response to clipboard
    {c('/export [file]', CYAN)}     export conversation to Markdown (.md)
    {c('/paste', CYAN)}             enter multi-line paste mode (finish with '.')
    {c('/context [val]', CYAN)}     view or set context token limit (e.g. 4096, 8192)
    {c('/temp [val]', CYAN)}        view or set temperature (e.g. 0.2, 0.7)
    {c('/tokens [val]', CYAN)}      view or set max response tokens (e.g. 1024, 2048)
    {c('/retry', CYAN)}             re-send your last prompt
    {c('/compact', CYAN)}           summarize older turns to free context
    {c('/clear', CYAN)}             clear conversation history
    {c('!<cmd>', CYAN)}             run a shell command locally (use '!cd <dir>' to navigate)
    {c('/help', CYAN)}              show tools, safety info & full documentation
    {c('/quit', CYAN)}              exit (prompts to save or delete chat; also Ctrl-D/C)"""

HELP = f"""{COMMANDS_LIST}

{c('Navigation & History:', BOLD)}
  • Tab key: auto-completes commands (/m<Tab>), models, roles & chat names
  • Up/Down arrows: cycle prompt history across sessions
  • Shift+Enter: multi-line input (in supported terminals)
  • End line with \\ to continue on next line
  • Triple-quotes (\"\"\") for code blocks; /paste for large blocks

{c('Agent tools:', BOLD)}
  run_shell    run a local shell command
  read_file    read a file from disk
  write_file   create/overwrite a file on disk
  list_dir     list files in a directory
  web_fetch    GET a URL and return clean text

{c('Safety: every tool call asks y/N (default no).', BOLD)}
Safe commands (ls, cat, dir, ipconfig, ...) and safe reads (/auto on) auto-approve.
Config: {CONFIG_PATH}"""

# ---------------------------------------------------------------- spinner ----
class Spinner:
    """Tiny braille spinner on its own line; shows elapsed seconds so a hung
    generation is obvious. No-op when stdout is not a TTY."""
    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏" if (os.name != "nt" or WIN_VT_ENABLED) else "|/-\\"

    def __init__(self):
        self._stop_evt = None
        self._thread = None
        self._label = ""
        self._t0 = 0.0

    def start(self, label):
        if not sys.stdout.isatty():
            return
        self._stop_evt = threading.Event()
        self._label = label
        self._t0 = time.monotonic()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        i = 0
        while not self._stop_evt.wait(0.12):
            el = time.monotonic() - self._t0
            sys.stdout.write(f"\r  {self.FRAMES[i % len(self.FRAMES)]} "
                             f"{self._label} ({el:.0f}s)   ")
            sys.stdout.flush()
            i += 1

    def stop(self):
        if self._thread is None:
            return
        self._stop_evt.set()
        self._thread.join(timeout=1.0)
        self._thread = None
        if sys.stdout.isatty():
            sys.stdout.write("\r" + " " * 48 + "\r")
            sys.stdout.flush()

# ----------------------------------------------------------------- tools ----
TOOLS = [
    {"type": "function", "function": {
        "name": "run_shell",
        "description": "Run a shell command on the local machine and return its combined stdout/stderr.",
        "parameters": {"type": "object",
            "properties": {"command": {"type": "string", "description": "The shell command to run."}},
            "required": ["command"]}}},
    {"type": "function", "function": {
        "name": "read_file",
        "description": "Read a text file from the local disk and return its contents.",
        "parameters": {"type": "object",
            "properties": {"path": {"type": "string", "description": "File path (absolute or ~)."}},
            "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "write_file",
        "description": "Write text content to a file on the local disk, creating parent dirs and overwriting if present.",
        "parameters": {"type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "list_dir",
        "description": "List the files and subdirectories in a directory.",
        "parameters": {"type": "object",
            "properties": {"path": {"type": "string", "description": "Directory path (absolute or ~)."}},
            "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "web_fetch",
        "description": "Perform an HTTP GET on a URL and return the response body as text.",
        "parameters": {"type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"]}}},
]

def _cap(text):
    if len(text) <= TOOL_OUTPUT_CAP:
        return text
    return text[:TOOL_OUTPUT_CAP] + f"\n...[truncated {len(text)-TOOL_OUTPUT_CAP} chars]"

def _clean_html_text(raw_html):
    """Strip scripts, styles, and tags to extract clean readable text."""
    text = re.sub(r"<(script|style|svg|noscript)[^>]*>[\s\S]*?</\1>", " ", raw_html, flags=re.IGNORECASE)
    text = re.sub(r"<(p|br|div|h[1-6]|li|tr)[^>]*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'")
    lines = [re.sub(r"[ \t]+", " ", l).strip() for l in text.split("\n")]
    clean_lines = [l for l in lines if l]
    return "\n".join(clean_lines)

def confirm(name, args):
    """Gate a tool call behind user approval. Returns True to proceed."""
    pretty = json.dumps(args)
    if len(pretty) > 200:
        pretty = pretty[:200] + "..."
    print(c(f"  ⚙ {name}({pretty})", MAGENTA))

    # Safe read-only shell commands skip the prompt entirely.
    if name == "run_shell":
        cmd_str = args.get("command") or ""
        first = cmd_str.strip().split()[:1]
        has_meta = any(ch in cmd_str for ch in "&|;<>`$")
        if first and first[0].lstrip("./") in SAFE_LIST and not has_meta:
            print(c("  [auto-approved — safe command]", DIM))
            return True

    # Safe read operations auto-approve if /auto on is active
    if AUTO_APPROVE_READ and name in ("read_file", "list_dir", "web_fetch"):
        print(c(f"  [auto-approved — safe read {name}]", DIM))
        return True

    auto = (os.environ.get("LEGACY_AGENT_AUTO_APPROVE") == "1" or
            os.environ.get("LMCHAT_AUTO_APPROVE") == "1")
    if auto:
        print(c("  [auto-approved via LEGACY_AGENT_AUTO_APPROVE]", DIM))
        return True

    if not sys.stdin.isatty():
        # Non-interactive: never run tools unless explicitly opted in.
        print(c("  [denied — non-interactive, set LEGACY_AGENT_AUTO_APPROVE=1 to allow]", YELLOW))
        return False
    try:
        ans = input(f"  {c_prompt('allow?', BOLD)} {c_prompt('[y/N]', DIM)} ").strip().lower()
    except EOFError:
        return False
    return ans in ("y", "yes")

def execute_tool(name, args):
    """Execute a local tool. Returns the string result fed back to the model."""
    if not confirm(name, args):
        return "[tool call denied by user]"
    sp = Spinner()
    sp.start(f"{name} running…")
    try:
        if name == "run_shell":
            p = subprocess.run(args["command"], shell=True, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=120)
            out = (p.stdout or "") + ((("\n[stderr]\n" + p.stderr) if p.stderr else ""))
            return _cap(out.strip() or f"[exit {p.returncode}, no output]")

        elif name == "read_file":
            path = os.path.expanduser(args["path"])
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                data = f.read(200_000)   # hard cap on what we even read
            return _cap(data or "[empty file]")

        elif name == "write_file":
            path = os.path.expanduser(args["path"])
            d = os.path.dirname(path)
            if d:
                os.makedirs(d, exist_ok=True)
            with open(path, "w", encoding="utf-8", errors="replace") as f:
                f.write(args["content"])
            return f"wrote {len(args['content'])} bytes to {path}"

        elif name == "list_dir":
            path = os.path.expanduser(args["path"])
            entries = sorted(os.listdir(path))[:200]
            return _cap("\n".join(entries) or "[empty directory]")

        elif name == "web_fetch":
            req = urllib.request.Request(args["url"], headers={"User-Agent": f"legacy-agent/{VERSION}"})
            with urllib.request.urlopen(req, timeout=30) as r:
                content_type = r.headers.get("Content-Type", "")
                raw = r.read(200_000).decode("utf-8", "replace")
                if "html" in content_type.lower() or "<html" in raw.lower()[:500]:
                    body = _clean_html_text(raw)
                else:
                    body = raw
            return _cap(body or "[empty response]")

        else:
            return f"[unknown tool {name}]"
    except subprocess.TimeoutExpired:
        return "[command timed out after 120s]"
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode("utf-8", "replace")[:500]
        except Exception:
            detail = ""
        return f"[HTTP {e.code}] {detail}"
    except FileNotFoundError:
        return "[file not found]"
    except PermissionError:
        return "[permission denied]"
    except Exception as e:
        return f"[tool error: {type(e).__name__}: {e}]"
    finally:
        sp.stop()

# ---------------------------------------------------------------- helpers ----
def atomic_write_json(path, data, indent=1):
    """Safely and atomically write a JSON file to disk via temporary swap."""
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp_path = f"{path}.tmp.{os.getpid()}"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=indent)
    try:
        os.replace(tmp_path, path)
    except OSError:
        if os.path.exists(path):
            try:
                os.remove(path)
            except Exception:
                pass
        try:
            os.rename(tmp_path, path)
        except Exception:
            pass

def load_config():
    """Config file < env var < default, per key."""
    global API_BASE, API_KEY, MAX_CONTEXT, SAFE_LIST, AUTO_APPROVE_READ, TEMPERATURE, MAX_TOKENS, CURRENT_ROLE
    cfg = {}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        pass
    API_BASE = os.environ.get("LEGACY_AGENT_API_BASE",
               os.environ.get("LMCHAT_API_BASE",
               cfg.get("api_base", DEFAULT_API_BASE))).rstrip("/")
    API_KEY = os.environ.get("LEGACY_AGENT_API_KEY",
              os.environ.get("OPENAI_API_KEY",
              cfg.get("api_key", None)))
    if "max_context" in cfg:
        try:
            mc = int(cfg["max_context"])
            if 512 <= mc <= 131072:
                MAX_CONTEXT = mc
        except (ValueError, TypeError):
            pass
    SAFE_LIST = list(cfg.get("auto_approve", SAFE_PREFIXES))
    AUTO_APPROVE_READ = bool(cfg.get("auto_read", False))
    if "temperature" in cfg:
        try:
            t = float(cfg["temperature"])
            if 0.0 <= t <= 2.0:
                TEMPERATURE = t
        except (ValueError, TypeError):
            pass
    if "max_tokens" in cfg:
        try:
            mt = int(cfg["max_tokens"])
            if 32 <= mt <= 32768:
                MAX_TOKENS = mt
        except (ValueError, TypeError):
            pass
    if "role" in cfg and cfg["role"] in SYSTEM_ROLES:
        CURRENT_ROLE = "rusty" if cfg["role"] == "default" else cfg["role"]

def save_config(api_base=None, api_key=None, max_context=None, auto_approve=None, auto_read=None,
                temperature=None, max_tokens=None, role=None):
    """Save persistent configuration settings to CONFIG_PATH."""
    cfg = {}
    try:
        if os.path.exists(CONFIG_PATH):
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
    except Exception:
        cfg = {}
    if api_base is not None:
        cfg["api_base"] = api_base
    if api_key is not None:
        if api_key == "":
            cfg.pop("api_key", None)
        else:
            cfg["api_key"] = api_key
    if max_context is not None:
        cfg["max_context"] = max_context
    if auto_approve is not None:
        cfg["auto_approve"] = auto_approve
    if auto_read is not None:
        cfg["auto_read"] = auto_read
    if temperature is not None:
        cfg["temperature"] = temperature
    if max_tokens is not None:
        cfg["max_tokens"] = max_tokens
    if role is not None:
        cfg["role"] = role
    try:
        atomic_write_json(CONFIG_PATH, cfg, indent=2)
        return True
    except Exception:
        return False

def http_json(path, payload=None):
    """Non-streaming GET/POST against the API. Returns parsed JSON."""
    url = API_BASE + path
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if API_KEY:
        headers["Authorization"] = f"Bearer {API_KEY}"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=CONNECT_TIMEOUT) as r:
        return json.loads(r.read())

def fetch_models():
    """Return list of model ids, or None if the API is unreachable."""
    try:
        d = http_json("/models")
        return [m["id"] for m in d.get("data", [])]
    except Exception:
        return None

KEY_MAP = {
    b'\x1b[A': 'UP', b'\x1bOA': 'UP', b'\x1b[1;2A': 'UP', b'\x1b[1;5A': 'UP',
    b'\x1b[B': 'DOWN', b'\x1bOB': 'DOWN', b'\x1b[1;2B': 'DOWN', b'\x1b[1;5B': 'DOWN',
    b'\x1b[C': 'RIGHT', b'\x1bOC': 'RIGHT',
    b'\x1b[D': 'LEFT', b'\x1bOD': 'LEFT',
    b'\x1b[H': 'HOME', b'\x1bOH': 'HOME', b'\x1b[1~': 'HOME', b'\x1b[7~': 'HOME',
    b'\x1b[F': 'END', b'\x1bOF': 'END', b'\x1b[4~': 'END', b'\x1b[8~': 'END',
    b'\x1b[5~': 'PAGEUP',
    b'\x1b[6~': 'PAGEDOWN',
    b'\x1b[3~': 'DELETE',
    b'\t': 'TAB',
    b'\r': 'ENTER',
    b'\n': 'ENTER',
    b'\x7f': 'BACKSPACE',
    b'\x08': 'BACKSPACE',
    b'\x1b': 'ESC',
}

def read_single_key(fd=None):
    """Read a single keypress cross-platform (POSIX termios or Windows msvcrt)."""
    if HAS_MSVCRT:
        try:
            ch = msvcrt.getwch()
        except Exception:
            return 'ESC'
        if ch in ('\x00', '\xe0'):
            try:
                ch2 = msvcrt.getwch()
            except Exception:
                return 'ESC'
            if ch2 == 'H': return 'UP'
            elif ch2 == 'P': return 'DOWN'
            elif ch2 == 'K': return 'LEFT'
            elif ch2 == 'M': return 'RIGHT'
            elif ch2 == 'I': return 'PAGEUP'
            elif ch2 == 'Q': return 'PAGEDOWN'
            elif ch2 == 'G': return 'HOME'
            elif ch2 == 'O': return 'END'
            elif ch2 == 'S': return 'DELETE'
            return 'ESC'
        elif ch in ('\r', '\n'):
            return 'ENTER'
        elif ch == '\x1b':
            import time
            time.sleep(0.02)
            if msvcrt.kbhit():
                seq = b'\x1b'
                while msvcrt.kbhit():
                    seq += msvcrt.getch()
                return KEY_MAP.get(seq, 'ESC')
            return 'ESC'
        elif ch in ('\x7f', '\x08'):
            return 'BACKSPACE'
        elif ch == '\t':
            return 'TAB'
        elif ch == '\x03':
            raise KeyboardInterrupt
        return ch
    elif HAS_TERMIOS and fd is not None:
        try:
            b = os.read(fd, 1)
        except Exception:
            return 'ESC'
        if not b:
            return 'ESC'
        if b == b'\x1b':
            r, _, _ = select_mod.select([fd], [], [], 0.04)
            if not r:
                return 'ESC'
            try:
                seq = b + os.read(fd, 16)
            except Exception:
                return 'ESC'
            return KEY_MAP.get(seq, 'ESC')
        if b in KEY_MAP:
            return KEY_MAP[b]
        if b == b'\x03':
            raise KeyboardInterrupt
        try:
            return b.decode('utf-8', 'replace')
        except Exception:
            return 'ESC'
    return 'ESC'

def select_model_interactive(models, current_model=None):
    """Interactive arrow-key model selector with live search and viewport scrolling."""
    if not models:
        return current_model
    if len(models) == 1:
        return models[0]
    if not is_interactive_terminal():
        return current_model

    fd = sys.stdin.fileno() if HAS_TERMIOS else None
    old_settings = termios.tcgetattr(fd) if (HAS_TERMIOS and fd is not None) else None

    filter_text = ""
    selected_idx = 0
    if current_model and current_model in models:
        selected_idx = models.index(current_model)

    prev_lines_count = 0
    chosen = None

    try:
        sys.stdout.write("\033[?25l")  # hide cursor
        sys.stdout.flush()
        if HAS_TERMIOS and fd is not None:
            tty.setcbreak(fd)

        while True:
            if filter_text:
                ft_lower = filter_text.lower()
                filtered = [m for m in models if ft_lower in m.lower()]
            else:
                filtered = list(models)

            if not filtered:
                selected_idx = 0
            else:
                selected_idx = max(0, min(selected_idx, len(filtered) - 1))

            try:
                term_lines = os.get_terminal_size().lines
            except Exception:
                term_lines = 24
            max_visible = max(4, min(10, term_lines - 6))

            start_idx = 0
            if filtered:
                if selected_idx < max_visible // 2:
                    start_idx = 0
                else:
                    start_idx = max(0, selected_idx - max_visible // 2)
                if start_idx + max_visible > len(filtered):
                    start_idx = max(0, len(filtered) - max_visible)

            lines = []
            header = f"{c('Select Model', BOLD)} {c('(↑/↓ move · Enter select · type to filter · Esc cancel)', DIM)}"
            lines.append(f"  {header}")

            filter_disp = f"  {c('Filter:', CYAN)} {filter_text}{c(CURSOR_BLOCK, DIM)}"
            lines.append(filter_disp)

            if not filtered:
                lines.append(c("    [no matching models]", YELLOW))
                lines.append(c("    (0/0)", DIM))
            else:
                end_idx = min(start_idx + max_visible, len(filtered))
                for i in range(start_idx, end_idx):
                    m = filtered[i]
                    is_curr = (m == current_model)
                    is_sel = (i == selected_idx)

                    tag = c("*", GREEN + BOLD) if is_curr else " "
                    if is_sel:
                        lines.append(f"  {c('>', CYAN + BOLD)} {tag} {c(m, CYAN + BOLD)}")
                    else:
                        lines.append(f"    {tag} {m}")

                pos_str = f"({selected_idx + 1}/{len(filtered)})"
                scroll_parts = []
                if start_idx > 0:
                    scroll_parts.append(f"↑ {start_idx} more above")
                if end_idx < len(filtered):
                    scroll_parts.append(f"↓ {len(filtered) - end_idx} more below")
                scroll_info = " · ".join(scroll_parts)
                if scroll_info:
                    status = f"  {c(pos_str, DIM)}  {c(scroll_info, DIM)}"
                else:
                    status = f"  {c(pos_str, DIM)}"
                lines.append(status)

            if prev_lines_count > 0:
                sys.stdout.write(f"\033[{prev_lines_count}A\r")

            for line in lines:
                sys.stdout.write(f"{line}\033[K\n")
            if prev_lines_count > len(lines):
                for _ in range(prev_lines_count - len(lines)):
                    sys.stdout.write("\033[K\n")
                sys.stdout.write(f"\033[{prev_lines_count - len(lines)}A\r")

            prev_lines_count = len(lines)
            sys.stdout.flush()

            key = read_single_key(fd)
            if key == 'ENTER':
                if filtered:
                    chosen = filtered[selected_idx]
                    break
            elif key == 'ESC':
                if filter_text:
                    filter_text = ""
                    selected_idx = 0
                else:
                    chosen = None
                    break
            elif key == 'UP':
                if filtered:
                    selected_idx = (selected_idx - 1) if selected_idx > 0 else len(filtered) - 1
            elif key == 'DOWN':
                if filtered:
                    selected_idx = (selected_idx + 1) if selected_idx < len(filtered) - 1 else 0
            elif key == 'PAGEUP':
                if filtered:
                    selected_idx = max(0, selected_idx - max_visible)
            elif key == 'PAGEDOWN':
                if filtered:
                    selected_idx = min(len(filtered) - 1, selected_idx + max_visible)
            elif key == 'HOME':
                selected_idx = 0
            elif key == 'END':
                if filtered:
                    selected_idx = len(filtered) - 1
            elif key == 'BACKSPACE':
                if filter_text:
                    filter_text = filter_text[:-1]
                    selected_idx = 0
            elif isinstance(key, str) and len(key) == 1 and key.isprintable():
                filter_text += key
                selected_idx = 0

    except KeyboardInterrupt:
        chosen = None
    finally:
        if HAS_TERMIOS and old_settings is not None and fd is not None:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        sys.stdout.write("\033[?25h")  # show cursor
        if prev_lines_count > 0:
            sys.stdout.write(f"\033[{prev_lines_count}A\r")
            for _ in range(prev_lines_count):
                sys.stdout.write("\033[K\n")
            sys.stdout.write(f"\033[{prev_lines_count}A\r")
        sys.stdout.flush()

    return chosen

def select_model_numbered(models, current_model=None):
    """Fallback numbered model selector for non-interactive / dumb terminals."""
    print(c("  Available models:", BOLD))
    for i, m in enumerate(models):
        mark = "*" if m == current_model else " "
        print(f"   {mark} [{i+1}] {m}")
    try:
        choice = input(f"  {c_prompt('Select model [1-' + str(len(models)) + '] or name (Enter to cancel)', CYAN)}: ").strip()
        if not choice:
            return current_model
        if choice.isdigit() and 1 <= int(choice) <= len(models):
            return models[int(choice) - 1]
        matches = [m for m in models if choice.lower() in m.lower()]
        if len(matches) == 1:
            return matches[0]
        elif len(matches) > 1:
            print(c(f"  multiple models match '{choice}':", YELLOW))
            for m in matches[:10]:
                print(f"    {m}")
            return current_model
        else:
            print(c(f"  no model matching '{choice}'", RED))
            return current_model
    except (EOFError, KeyboardInterrupt):
        return current_model

def plain_chat(messages, model, max_tokens=512, temperature=0.3):
    """Non-streaming single-shot call (used by /compact and /skills). Returns (text, usage)."""
    payload = {"model": model, "messages": messages,
               "max_tokens": max_tokens, "temperature": temperature}
    headers = {"Content-Type": "application/json"}
    if API_KEY:
        headers["Authorization"] = f"Bearer {API_KEY}"
    req = urllib.request.Request(
        API_BASE + "/chat/completions",
        data=json.dumps(payload).encode(),
        headers=headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=READ_TIMEOUT) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} from server: {detail}") from None
    if data.get("error"):
        err_obj = data["error"]
        err_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
        raise RuntimeError(f"Server error: {err_msg}")
    msg = (data.get("choices") or [{}])[0].get("message", {})
    return (msg.get("content") or ""), data.get("usage")

# --------------------------------------------------------------- skills & roles ----
def ensure_skills_dir():
    if not os.path.exists(SKILLS_DIR):
        try:
            os.makedirs(SKILLS_DIR, exist_ok=True)
        except Exception:
            pass

def list_skills():
    ensure_skills_dir()
    skills = []
    if not os.path.exists(SKILLS_DIR):
        return skills
    for fname in sorted(os.listdir(SKILLS_DIR)):
        if fname.endswith(".json"):
            path = os.path.join(SKILLS_DIR, fname)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                data["filename"] = fname
                skills.append(data)
            except Exception:
                continue
    return skills

def get_skill(name):
    ensure_skills_dir()
    target = name.lower().strip()
    for s in list_skills():
        if s.get("name", "").lower() == target or s.get("filename") == f"{target}.json":
            return s
    return None

def save_skill(name, description, instructions, active=True):
    ensure_skills_dir()
    clean_name = re.sub(r"[^a-zA-Z0-9_-]", "_", name.lower()).strip()
    if not clean_name:
        clean_name = "custom_skill"
    path = os.path.join(SKILLS_DIR, f"{clean_name}.json")
    payload = {
        "name": clean_name,
        "description": description,
        "instructions": instructions,
        "active": active,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    return path

def toggle_skill(name, active=None):
    sk = get_skill(name)
    if not sk:
        return False
    new_active = (not sk.get("active")) if active is None else bool(active)
    sk["active"] = new_active
    path = os.path.join(SKILLS_DIR, sk["filename"])
    with open(path, "w", encoding="utf-8") as f:
        json.dump(sk, f, indent=2)
    return True

def delete_skill(name):
    sk = get_skill(name)
    if not sk:
        return False
    path = os.path.join(SKILLS_DIR, sk["filename"])
    try:
        os.remove(path)
        return True
    except Exception:
        return False

def get_active_skills():
    return [s for s in list_skills() if s.get("active")]

def build_system_prompt(agent_on=False, summary=None):
    os_name = "Windows" if os.name == "nt" else "Linux"
    if CUSTOM_SYSTEM_PROMPT:
        base = CUSTOM_SYSTEM_PROMPT.format(os_name=os_name) if "{os_name}" in CUSTOM_SYSTEM_PROMPT else CUSTOM_SYSTEM_PROMPT
    else:
        template = SYSTEM_ROLES.get(CURRENT_ROLE, SYSTEM_ROLES["default"])
        base = template.format(os_name=os_name)
    if agent_on:
        base += " You have access to local tools to help the user. Use them when necessary."
    active_skills = get_active_skills()
    if active_skills:
        base += "\n\nAvailable Skills:\n"
        for sk in active_skills:
            base += f"- Skill '{sk['name']}': {sk.get('description', '')}\n  Instructions:\n{sk.get('instructions', '')}\n"
    if summary:
        base += f"\n\n[Summary of earlier conversation]:\n{summary.strip()}"
    return base

def suggest_skill_from_chat(messages, model):
    user_turns = [m for m in messages if m.get("role") == "user"]
    if not user_turns or len(messages) < 2:
        err("need conversation history with at least one turn to suggest a skill")
        return
    if model is None:
        err("no model connected")
        return

    print(c("  Analyzing conversation to propose a reusable skill…", DIM))
    sp = Spinner()
    sp.start("thinking…")

    prompt = (
        "Based on the conversation history above, identify a reusable procedural skill, workflow, or capability "
        "that would be valuable to package as a permanent skill for this AI agent.\n"
        "Return ONLY a valid JSON object with exactly these three keys (no markdown code block, no extra text):\n"
        "{\n"
        '  "name": "snake_case_skill_name",\n'
        '  "description": "Short one-sentence description",\n'
        '  "instructions": "Clear step-by-step instructions or rules for executing this skill"\n'
        "}"
    )

    analysis_msgs = list(messages) + [{"role": "user", "content": prompt}]
    try:
        raw_resp, _ = plain_chat(analysis_msgs, model, max_tokens=1024, temperature=0.3)
    except Exception as e:
        sp.stop()
        err(f"suggestion failed: {e}")
        return
    finally:
        sp.stop()

    if not raw_resp.strip():
        err("model returned empty suggestion")
        return

    cleaned = raw_resp.strip()
    if "```" in cleaned:
        match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned)
        if match:
            cleaned = match.group(1).strip()

    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1:
            try:
                data = json.loads(cleaned[start:end+1])
            except Exception:
                err(f"could not parse model response as JSON:\n{raw_resp[:200]}")
                return
        else:
            err(f"could not parse model response as JSON:\n{raw_resp[:200]}")
            return

    name = re.sub(r"[^a-zA-Z0-9_-]", "_", data.get("name", "custom_skill").lower()).strip("_")
    desc = data.get("description", "Suggested skill")
    instructions = data.get("instructions", "")

    print(c("\n── Suggested Skill Proposal ─────────────────────────", CYAN + BOLD))
    print(f"  {c('Name:', BOLD)}         {name}")
    print(f"  {c('Description:', BOLD)}  {desc}")
    print(c("  Instructions:", BOLD))
    for line in instructions.split("\n"):
        print(f"    {line}")
    print(c("─────────────────────────────────────────────────────", CYAN + DIM))

    try:
        ans = input(f"  Save and activate this skill? [Y/n] ").strip().lower()
    except (KeyboardInterrupt, EOFError):
        ans = "n"
    if ans in ("", "y", "yes"):
        save_skill(name, desc, instructions, active=True)
        print(c(f"  ✓ Skill '{name}' saved to ~/.legacy-agent/skills/ and activated!\n", GREEN))
    else:
        print(c("  Skill discarded.\n", DIM))

def handle_skills_command(arg, messages, model):
    subcmd, _, subarg = arg.partition(" ")
    subcmd = subcmd.lower().strip()
    subarg = subarg.strip()

    if not subcmd or subcmd in ("list", "-l"):
        skills = list_skills()
        if not skills:
            print(c("  No skills found in ~/.legacy-agent/skills/", DIM))
            print(c("  Use '/skills new' to create one or '/skills suggest' to generate from chat.", CYAN))
            return
        print(c("\n  Installed Skills:", BOLD))
        print(c(f"  {'STATUS':<10} {'NAME':<24} {'DESCRIPTION'}", DIM))
        print(c(f"  {'-'*8:<10} {'-'*22:<24} {'-'*40}", DIM))
        for s in skills:
            status = c("[ACTIVE]", GREEN) if s.get("active") else c("[OFF]", DIM)
            name = s.get("name", "")[:23]
            desc = s.get("description", "")[:50]
            print(f"  {status:<19} {name:<24} {desc}")
        print(c("\n  Commands: /skills on <name> | /skills off <name> | /skills view <name>", DIM))
        print(c("            /skills new | /skills suggest | /skills delete <name>\n", DIM))

    elif subcmd == "on":
        if not subarg:
            err("specify skill name: /skills on <name>")
            return
        if toggle_skill(subarg, active=True):
            print(c(f"  ✓ Skill '{subarg}' activated.", GREEN))
        else:
            err(f"skill '{subarg}' not found")

    elif subcmd == "off":
        if not subarg:
            err("specify skill name: /skills off <name>")
            return
        if toggle_skill(subarg, active=False):
            print(c(f"  ✓ Skill '{subarg}' deactivated.", YELLOW))
        else:
            err(f"skill '{subarg}' not found")

    elif subcmd == "view":
        if not subarg:
            err("specify skill name: /skills view <name>")
            return
        sk = get_skill(subarg)
        if not sk:
            err(f"skill '{subarg}' not found")
            return
        status = c("ACTIVE", GREEN) if sk.get("active") else c("OFF", DIM)
        print(f"\n  {c('Skill:', BOLD)} {sk.get('name')} [{status}]")
        print(f"  {c('Description:', BOLD)} {sk.get('description', '')}")
        print(f"  {c('Created:', DIM)} {sk.get('created_at', '?')}")
        print(c("\n  Instructions:", BOLD))
        for line in sk.get("instructions", "").split("\n"):
            print(f"    {line}")
        print()

    elif subcmd == "delete":
        if not subarg:
            err("specify skill name: /skills delete <name>")
            return
        sk = get_skill(subarg)
        if not sk:
            err(f"skill '{subarg}' not found")
            return
        ans = input(f"  Delete skill '{subarg}'? [y/N] ").strip().lower()
        if ans in ("y", "yes"):
            delete_skill(subarg)
            print(c(f"  ✓ Deleted skill '{subarg}'.", YELLOW))
        else:
            print(c("  Cancelled.", DIM))

    elif subcmd == "new":
        print(c("\n── Create Custom Skill ───────────────────────────", CYAN + BOLD))
        try:
            name = input("  Skill name (short_identifier): ").strip()
            if not name:
                err("skill name cannot be empty")
                return
            desc = input("  Description (one line summary): ").strip()
            print("  Instructions (enter steps/guidelines; type '.' on an empty line when done):")
            inst_lines = []
            while True:
                line = input("    ")
                if line.strip() == ".":
                    break
                inst_lines.append(line)
            instructions = "\n".join(inst_lines).strip()
            if not instructions:
                err("instructions cannot be empty")
                return
            save_skill(name, desc, instructions, active=True)
            print(c(f"  ✓ Skill '{name}' saved and activated!\n", GREEN))
        except (KeyboardInterrupt, EOFError):
            print(c("\n  Creation cancelled.", YELLOW))

    elif subcmd == "suggest":
        suggest_skill_from_chat(messages, model)

    else:
        err(f"unknown skills subcommand '{subcmd}'. Use: list, on, off, view, new, suggest, delete")

# ---------------------------------------------------------- framing & styling ----
def draw_divider_top(model_name=""):
    cols = shutil.get_terminal_size((80, 20)).columns
    line_char = "─"
    try:
        sys.stdout.encoding and line_char.encode(sys.stdout.encoding)
    except Exception:
        line_char = "-"

    name = "Rusty" if CURRENT_ROLE in ("rusty", "default") else CURRENT_ROLE.capitalize()
    label = f" {name} · {model_name} " if model_name else f" {name} "
    prefix = line_char * 3
    remaining = max(0, cols - len(prefix) - len(label) - 1)
    bar = f"{prefix}{label}{line_char * remaining}"
    color = BURNT_ORANGE if CURRENT_ROLE in ("rusty", "default") else (CYAN + ";" + DIM)
    sys.stdout.write(f"\n{c(bar, color)}\n\n")
    sys.stdout.flush()

def draw_divider_bottom(usage=None, elapsed=0.0):
    cols = shutil.get_terminal_size((80, 20)).columns
    line_char = "─"
    try:
        sys.stdout.encoding and line_char.encode(sys.stdout.encoding)
    except Exception:
        line_char = "-"

    stats = []
    if usage:
        pt = usage.get("prompt_tokens")
        ct = usage.get("completion_tokens")
        if pt is not None and ct is not None:
            stats.append(f"{pt} in · {ct} out")
        elif ct is not None:
            stats.append(f"{ct} tokens")
    if elapsed > 0.3 and usage and usage.get("completion_tokens"):
        tok_s = usage["completion_tokens"] / elapsed
        stats.append(f"{tok_s:.1f} tok/s")
    elif elapsed > 0.3:
        stats.append(f"{elapsed:.1f}s")

    if stats:
        tag = f" [ {' · '.join(stats)} ] "
        prefix_len = max(3, cols - len(tag) - 4)
        bar = f"{line_char * prefix_len}{tag}{line_char * 3}"
    else:
        bar = line_char * max(3, cols - 1)

    sys.stdout.write(f"\n{c(bar, DIM)}\n\n")
    sys.stdout.flush()

class CodeHighlightStreamer:
    """Streams tokens to stdout, highlighting markdown ``` code blocks in cyan."""
    def __init__(self):
        self.in_code = False
        self.buf = ""
        self.color_enabled = _color_ok()

    def write(self, text):
        if not self.color_enabled:
            sys.stdout.write(text)
            sys.stdout.flush()
            return
        for ch in text:
            self.buf += ch
            if ch == "\n":
                line = self.buf
                self.buf = ""
                self._render_line(line)
        sys.stdout.flush()

    def _render_line(self, line):
        stripped = line.strip()
        if stripped.startswith("```"):
            if not self.in_code:
                self.in_code = True
                sys.stdout.write(f"\033[1;36m{line}\033[0m")
            else:
                self.in_code = False
                sys.stdout.write(f"\033[1;36m{line}\033[0m")
        else:
            if self.in_code:
                sys.stdout.write(f"\033[36m{line}\033[0m")
            else:
                sys.stdout.write(line)

    def flush(self):
        if self.buf:
            line = self.buf
            self.buf = ""
            self._render_line(line)
        if self.in_code and self.color_enabled:
            sys.stdout.write("\033[0m")
        sys.stdout.flush()

def format_code_blocks(text):
    if not _color_ok() or "```" not in text:
        return text
    lines = text.split("\n")
    out = []
    in_code = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            out.append(f"\033[1;36m{line}\033[0m")
        elif in_code:
            out.append(f"\033[36m{line}\033[0m")
        else:
            out.append(line)
    return "\n".join(out)

def copy_to_clipboard(text):
    if not text:
        err("no response to copy")
        return False

    if os.name == "nt":
        try:
            p = subprocess.Popen("clip", stdin=subprocess.PIPE, shell=True)
            p.communicate(input=text.encode("utf-8", "replace"))
            if p.returncode == 0:
                print(c(f"  ✓ copied {len(text)} chars to clipboard.", GREEN))
                return True
        except Exception:
            pass

    for cmd in [["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]:
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            p.communicate(input=text.encode("utf-8", "replace"))
            if p.returncode == 0:
                print(c(f"  ✓ copied {len(text)} chars to clipboard (via {cmd[0]}).", GREEN))
                return True
        except (FileNotFoundError, OSError):
            continue
        except Exception:
            pass

    print(c(f"  ! clipboard command not found (install 'xclip' or 'wl-copy')", YELLOW))
    print(c(f"    (Response buffer is {len(text)} characters)", DIM))
    return False

def export_chat_markdown(messages, model, session, agent_on, filename=""):
    if not messages:
        err("no messages to export")
        return None
    if not filename:
        ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        filename = f"chat_{session[:6]}_{ts}.md"
    elif not filename.endswith(".md"):
        filename += ".md"

    path = os.path.expanduser(filename)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"# Legacy Agent Chat Export\n\n")
            f.write(f"- **Session:** `{session}`\n")
            f.write(f"- **Date:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"- **Model:** `{model or 'unknown'}`\n")
            f.write(f"- **Agent Mode:** {'ON' if agent_on else 'OFF'}\n\n")
            f.write("---\n\n")
            for m in messages:
                role = m.get("role", "")
                content = m.get("content", "")
                if role == "user":
                    f.write(f"### 👤 User\n\n{content}\n\n")
                elif role == "assistant":
                    name = "Rusty" if CURRENT_ROLE in ("rusty", "default") else CURRENT_ROLE.capitalize()
                    icon = "📎" if CURRENT_ROLE in ("rusty", "default") else "🤖"
                    f.write(f"### {icon} {name}\n\n{content}\n\n")
                elif role == "tool":
                    name = m.get("name", "tool")
                    f.write(f"**⚙ Tool ({name}):**\n```\n{content}\n```\n\n")
        print(c(f"  ✓ exported {len(messages)} messages to {path}", GREEN))
        return path
    except Exception as e:
        err(f"export failed: {e}")
        return None

def read_user_prompt():
    prompt_str = f"{c_prompt('You', GREEN + BOLD)}{c_prompt(': ', DIM)}"
    try:
        first_line = input(prompt_str)
    except (KeyboardInterrupt, EOFError):
        return None

    if first_line.strip() == "/paste":
        print(c("  [paste mode — enter multi-line text, finish with '.' on an empty line or Ctrl-D/Z]", DIM))
        lines = []
        while True:
            try:
                pline = input(c_prompt("... ", DIM))
                if pline.strip() == ".":
                    break
                lines.append(pline)
            except (KeyboardInterrupt, EOFError):
                break
        return "\n".join(lines).strip()

    stripped = first_line.strip()
    if (stripped.startswith('"""') and not (len(stripped) > 3 and stripped.endswith('"""'))) or \
       (stripped.startswith("'''") and not (len(stripped) > 3 and stripped.endswith("'''"))):
        delim = '"""' if stripped.startswith('"""') else "'''"
        lines = [first_line[3:]]
        while True:
            try:
                nline = input(c_prompt("... ", DIM))
                if delim in nline:
                    idx = nline.find(delim)
                    lines.append(nline[:idx])
                    break
                lines.append(nline)
            except (KeyboardInterrupt, EOFError):
                break
        return "\n".join(lines).strip()

    current = first_line
    current = current.replace("\x1b[13;2u", "\n").replace("\x1b[27;2;13~", "\n").replace("\x1b\r", "\n")
    if current.endswith("\\"):
        lines = [current[:-1]]
        while True:
            try:
                nline = input(c_prompt("... ", DIM))
                nline = nline.replace("\x1b[13;2u", "\n").replace("\x1b[27;2;13~", "\n").replace("\x1b\r", "\n")
                if nline.endswith("\\"):
                    lines.append(nline[:-1])
                else:
                    lines.append(nline)
                    break
            except (KeyboardInterrupt, EOFError):
                break
        return "\n".join(lines).strip()

    return current.strip()

def stream_chat(messages, model):
    """Send messages with streaming; print tokens as they arrive.
    Returns (full_text, usage_dict_or_None)."""
    summary_text = None
    for m in messages:
        if m.get("role") == "system" and "[Summary of earlier conversation]:" in (m.get("content") or ""):
            summary_text = m.get("content").split("[Summary of earlier conversation]:", 1)[1].strip()
            break
    active_msgs = [m for m in messages if m.get("role") != "system"]
    active_msgs.insert(0, {"role": "system", "content": build_system_prompt(agent_on=False, summary=summary_text)})

    payload = {
        "model": model,
        "messages": active_msgs,
        "max_tokens": MAX_TOKENS,
        "temperature": TEMPERATURE,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    headers = {"Content-Type": "application/json"}
    if API_KEY:
        headers["Authorization"] = f"Bearer {API_KEY}"
    req = urllib.request.Request(
        API_BASE + "/chat/completions",
        data=json.dumps(payload).encode(),
        headers=headers,
    )
    sp = Spinner()
    sp.start("connecting…")
    usage = None
    parts = []
    got_first = False
    streamer = CodeHighlightStreamer()
    try:
        resp = urllib.request.urlopen(req, timeout=READ_TIMEOUT)
        with resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if body == "[DONE]":
                    break
                try:
                    chunk = json.loads(body)
                except json.JSONDecodeError:
                    continue
                if chunk.get("error"):
                    err_obj = chunk["error"]
                    err_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                    raise RuntimeError(f"Server error: {err_msg}")
                if chunk.get("usage"):
                    usage = chunk["usage"]
                for choice in chunk.get("choices") or []:
                    piece = (choice.get("delta") or {}).get("content")
                    if piece:
                        if not got_first:
                            clean_piece = piece.lstrip("\r\n")
                            if not clean_piece:
                                continue
                            sp.stop()      # clear spinner line, tokens take over
                            got_first = True
                            print_response_intro()
                            if clean_piece.startswith(" "):
                                clean_piece = clean_piece[1:]
                            if clean_piece:
                                parts.append(clean_piece)
                                streamer.write(clean_piece)
                            continue
                        parts.append(piece)
                        streamer.write(piece)
    except KeyboardInterrupt:
        sp.stop()
        streamer.flush()
        sys.stdout.write(f"\n{c('[interrupted by user]', YELLOW)}\n")
        return "".join(parts), usage
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} from server: {detail}") from None
    finally:
        sp.stop()                          # always clear, even on mid-stream death
        streamer.flush()
    sys.stdout.write("\n")
    return "".join(parts), usage

def agent_turn(messages, model):
    """Non-streaming agentic loop. Sends the tool schema; executes any
    tool_calls the model requests (each gated by confirm()); loops until it
    returns plain text. Appends all assistant/tool messages to `messages`.
    Returns (final_text, total_usage)."""
    total_usage = None
    summary_text = None
    for m in messages:
        if m.get("role") == "system" and "[Summary of earlier conversation]:" in (m.get("content") or ""):
            summary_text = m.get("content").split("[Summary of earlier conversation]:", 1)[1].strip()
            break

    for round_no in range(1, 9):   # hard cap on tool round-trips per user turn
        sp = Spinner()
        sp.start(f"thinking (round {round_no})…")

        active_msgs = [m for m in messages if m.get("role") != "system"]
        active_msgs.insert(0, {"role": "system", "content": build_system_prompt(agent_on=True, summary=summary_text)})

        payload = {
            "model": model,
            "messages": active_msgs,   # rebuilt each pass so tool results are included
            "max_tokens": MAX_TOKENS,
            "temperature": TEMPERATURE,
            "tools": TOOLS,
            "tool_choice": "auto",
        }
        headers = {"Content-Type": "application/json"}
        if API_KEY:
            headers["Authorization"] = f"Bearer {API_KEY}"
        req = urllib.request.Request(
            API_BASE + "/chat/completions",
            data=json.dumps(payload).encode(),
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=READ_TIMEOUT) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            sp.stop()
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            raise RuntimeError(f"HTTP {e.code} from server: {detail}") from None
        except Exception:
            sp.stop()
            raise
        sp.stop()

        if data.get("error"):
            err_obj = data["error"]
            err_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
            raise RuntimeError(f"Server error: {err_msg}")

        if data.get("usage"):
            total_usage = data["usage"]
        msg = (data.get("choices") or [{}])[0].get("message", {})
        if not msg.get("role"):
            msg["role"] = "assistant"
        tool_calls = msg.get("tool_calls") or []

        # Sanitize tool calls for local model compatibility
        for tc in tool_calls:
            if not tc.get("id"):
                tc["id"] = f"call_{os.urandom(4).hex()}"
            tc.setdefault("type", "function")

        # Record the assistant message exactly as returned
        record_msg = {"role": "assistant"}
        if msg.get("content") is not None:
            record_msg["content"] = msg.get("content")
        if tool_calls:
            record_msg["tool_calls"] = tool_calls
        messages.append(record_msg)

        if not tool_calls:
            return (msg.get("content") or ""), total_usage

        # Execute each requested tool and feed results back.
        for tc in tool_calls:
            fn = tc.get("function", {})
            name = fn.get("name")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            print(c(f"  → {name} …", DIM))
            result = execute_tool(name, args)
            if result.startswith("[tool call denied"):
                print(c("    [denied by user]", YELLOW))
            else:
                print(c(f"    ✓ completed ({len(result)} chars)", DIM))
            messages.append({"role": "tool", "tool_call_id": tc.get("id"),
                             "name": name, "content": result})
        # Loop again so the model can react to tool results.
    return ("[stopped: too many tool round-trips]"), total_usage

def _est_tokens(msgs):
    content_chars = sum(len(m.get("content") or "") for m in msgs)
    tool_chars = sum(len(str(m.get("tool_calls", ""))) for m in msgs)
    return (content_chars + tool_chars) // 4

def trim_history(messages):
    """Drop whole turns from the front until under 50% of MAX_CONTEXT.
    Returns True if anything was removed."""
    if _est_tokens(messages) <= MAX_CONTEXT // 2:
        return False
    def user_idx():
        return [i for i, m in enumerate(messages) if m["role"] == "user"]
    idx = user_idx()
    changed = False
    while len(idx) > 1 and _est_tokens(messages) > MAX_CONTEXT // 2:
        sys_msgs = [m for m in messages[:idx[1]] if m.get("role") == "system"]
        del messages[:idx[1]]     # drop everything before the second user turn
        if sys_msgs:
            messages[:] = sys_msgs + messages
        idx = user_idx()
        changed = True
    return changed

def compact_history(messages, model):
    """Ask the model to summarize older turns; keep only summary + last turn."""
    if len(messages) < 4:
        err("nothing to compact yet")
        return False
    sp = Spinner()
    sp.start("summarizing…")
    try:
        summary, _ = plain_chat(
            messages + [{"role": "user",
                         "content": ("Summarize the conversation above in under 200 words. "
                                     "Preserve key facts, decisions and pending tasks. "
                                     "Reply with only the summary.")}],
            model)
    except Exception as e:
        sp.stop()
        err(f"compact failed: {e}")
        return False
    sp.stop()
    if not summary.strip():
        err("empty summary — history unchanged")
        return False
    idx = [i for i, m in enumerate(messages) if m["role"] == "user"]
    last_turn = messages[idx[-1]:] if idx else []
    messages[:] = [{"role": "system",
                    "content": f"[Summary of earlier conversation]:\n{summary.strip()}"}] + last_turn
    print(c(f"  compacted to {len(messages)} messages.", DIM))
    return True

def get_chat_title(messages, default="New Chat"):
    for m in messages:
        if m.get("role") == "user" and m.get("content"):
            first_line = m["content"].strip().split("\n")[0]
            if len(first_line) > 50:
                return first_line[:47] + "..."
            return first_line or default
    return default

def save_chat_file(path_or_name, session, model, agent_on, messages, title=None):
    os.makedirs(CHATS_DIR, exist_ok=True)
    if not title:
        title = get_chat_title(messages, f"Chat {session[:6]}")
    if "/" in path_or_name or "\\" in path_or_name or os.path.isabs(path_or_name):
        path = os.path.expanduser(path_or_name)
    else:
        name = path_or_name.strip()
        if not name.endswith(".json"):
            name += ".json"
        path = os.path.join(CHATS_DIR, name)
    atomic_write_json(path, {"session": session, "title": title, "model": model, "agent": agent_on,
                             "saved_at": datetime.now().isoformat(timespec="seconds"),
                             "messages": messages}, indent=1)
    return path

def save_session(path, session, model, agent_on, messages, title=None):
    if not title:
        title = get_chat_title(messages, f"Chat {session[:6]}")
    atomic_write_json(path, {"session": session, "title": title, "model": model, "agent": agent_on,
                             "saved_at": datetime.now().isoformat(timespec="seconds"),
                             "messages": messages}, indent=1)

def list_saved_chats():
    """List all saved chat sessions from CHATS_DIR and legacy save.json, sorted newest first."""
    os.makedirs(CHATS_DIR, exist_ok=True)
    all_files = set()
    for legacy_save in [os.path.expanduser("~/.legacy-agent/save.json"), os.path.expanduser("~/.lmchat/save.json")]:
        if os.path.exists(legacy_save):
            all_files.add(legacy_save)
    for cdir in [CHATS_DIR, os.path.expanduser("~/.lmchat/chats")]:
        if os.path.isdir(cdir):
            for f in os.listdir(cdir):
                if f.endswith(".json"):
                    all_files.add(os.path.join(cdir, f))

    chats = []
    for p in all_files:
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            msgs = data.get("messages") or []
            if not msgs:
                continue
            title = data.get("title") or get_chat_title(msgs, f"Chat {data.get('session', '')[:6]}")
            saved_at = data.get("saved_at", "")
            mtime = os.path.getmtime(p)
            chats.append({
                "path": p,
                "filename": os.path.basename(p),
                "title": title,
                "saved_at": saved_at or datetime.fromtimestamp(mtime).isoformat(timespec="seconds"),
                "mtime": mtime,
                "session": data.get("session", ""),
                "model": data.get("model", ""),
                "agent": data.get("agent", False),
                "msg_count": len(msgs),
                "turn_count": len([m for m in msgs if m.get("role") == "user"]),
                "messages": msgs,
            })
        except Exception:
            continue

    chats.sort(key=lambda x: (x.get("saved_at") or "", x.get("mtime", 0)), reverse=True)
    return chats

def browse_chats_interactive(current_session=None):
    """Interactive arrow-key chat browser to scroll, load, or delete previous chats."""
    chats = list_saved_chats()
    if not chats:
        print(c("  no saved chats found.", DIM))
        return None

    if not is_interactive_terminal():
        print(c("  Saved chats:", BOLD))
        for i, ch in enumerate(chats[:15]):
            mark = "*" if ch.get("session") == current_session else " "
            print(f"   {mark} [{i+1}] {ch.get('saved_at', '')[:16]} - {ch.get('title', '')} ({ch.get('msg_count', 0)} msgs)")
        return None

    fd = sys.stdin.fileno() if HAS_TERMIOS else None
    old_settings = termios.tcgetattr(fd) if (HAS_TERMIOS and fd is not None) else None

    filter_text = ""
    filtering_mode = False
    selected_idx = 0
    confirm_delete_idx = -1
    delete_message = ""
    prev_lines_count = 0
    chosen = None

    try:
        sys.stdout.write("\033[?25l")
        sys.stdout.flush()
        if HAS_TERMIOS and fd is not None:
            tty.setcbreak(fd)

        while True:
            if filter_text:
                ft_lower = filter_text.lower()
                filtered = [
                    c for c in chats
                    if ft_lower in c.get("title", "").lower()
                    or ft_lower in c.get("saved_at", "").lower()
                    or ft_lower in c.get("model", "").lower()
                ]
            else:
                filtered = list(chats)

            if not filtered:
                selected_idx = 0
            else:
                selected_idx = max(0, min(selected_idx, len(filtered) - 1))

            try:
                term_lines = os.get_terminal_size().lines
            except Exception:
                term_lines = 24
            max_visible = max(4, min(10, term_lines - 6))

            start_idx = 0
            if filtered:
                if selected_idx < max_visible // 2:
                    start_idx = 0
                else:
                    start_idx = max(0, selected_idx - max_visible // 2)
                if start_idx + max_visible > len(filtered):
                    start_idx = max(0, len(filtered) - max_visible)

            lines = []
            header = f"{c('Previous Chats', BOLD)} {c('(↑/↓ move · Enter load · d delete · / filter · Esc cancel)', DIM)}"
            lines.append(f"  {header}")

            if filter_text or filtering_mode:
                filter_disp = f"  {c('Filter:', CYAN)} {filter_text}{c(CURSOR_BLOCK, DIM)}"
                lines.append(filter_disp)

            if not filtered:
                lines.append(c("    [no matching chats]", YELLOW))
                lines.append(c("    (0/0)", DIM))
            else:
                end_idx = min(start_idx + max_visible, len(filtered))
                for i in range(start_idx, end_idx):
                    ch = filtered[i]
                    is_curr = (ch.get("session") == current_session)
                    is_sel = (i == selected_idx)

                    date_str = ch.get("saved_at", "")[:16].replace("T", " ")
                    title_str = ch.get("title", "Untitled")
                    if len(title_str) > 36:
                        title_str = title_str[:33] + "..."
                    msg_info = f"{ch.get('msg_count', 0)} msgs"
                    if ch.get("model"):
                        m_short = ch["model"].split("/")[-1]
                        if len(m_short) > 16:
                            m_short = m_short[:14] + ".."
                        meta_info = f"({msg_info} · {m_short})"
                    else:
                        meta_info = f"({msg_info})"

                    curr_tag = c("*", GREEN + BOLD) if is_curr else " "

                    if is_sel:
                        lines.append(f"  {c('>', CYAN + BOLD)} {curr_tag} {c(f'[{date_str}]', DIM)} {c(title_str, CYAN + BOLD)} {c(meta_info, DIM)}")
                    else:
                        lines.append(f"    {curr_tag} {c(f'[{date_str}]', DIM)} {title_str} {c(meta_info, DIM)}")

                pos_str = f"({selected_idx + 1}/{len(filtered)})"
                scroll_parts = []
                if start_idx > 0:
                    scroll_parts.append(f"↑ {start_idx} more above")
                if end_idx < len(filtered):
                    scroll_parts.append(f"↓ {len(filtered) - end_idx} more below")
                scroll_info = " · ".join(scroll_parts)
                if scroll_info:
                    status = f"  {c(pos_str, DIM)}  {c(scroll_info, DIM)}"
                else:
                    status = f"  {c(pos_str, DIM)}"
                lines.append(status)

            if confirm_delete_idx == selected_idx and filtered:
                del_title = filtered[selected_idx].get("title", "")
                if len(del_title) > 30: del_title = del_title[:27] + "..."
                q_title = f'"{del_title}"'
                confirm_line = f"  {c('Delete chat?', RED + BOLD)} {c(q_title, YELLOW)} — {c('press d again to confirm, Esc to cancel', RED)}"
                lines.append(confirm_line)
            elif delete_message:
                lines.append(f"  {delete_message}")

            if prev_lines_count > 0:
                sys.stdout.write(f"\033[{prev_lines_count}A\r")

            for line in lines:
                sys.stdout.write(f"{line}\033[K\n")
            if prev_lines_count > len(lines):
                for _ in range(prev_lines_count - len(lines)):
                    sys.stdout.write("\033[K\n")
                sys.stdout.write(f"\033[{prev_lines_count - len(lines)}A\r")

            prev_lines_count = len(lines)
            sys.stdout.flush()

            key = read_single_key(fd)
            if not filtering_mode:
                if key in ('d', 'D'): key = 'DELETE'
                elif key in ('q', 'Q'): key = 'QUIT'
                elif key == '/': key = 'FILTER_PROMPT'
            delete_message = ""

            if confirm_delete_idx == selected_idx:
                if key == 'DELETE':
                    target_chat = filtered[selected_idx]
                    path_to_delete = target_chat["path"]
                    try:
                        if os.path.exists(path_to_delete):
                            os.remove(path_to_delete)
                        chats = [c for c in chats if c["path"] != path_to_delete]
                        delete_message = c(f"  [deleted \"{target_chat.get('title','')[:25]}\"]", RED)
                    except Exception as e:
                        delete_message = c(f"  [delete failed: {e}]", RED)
                    confirm_delete_idx = -1
                    if not chats:
                        break
                    continue
                else:
                    confirm_delete_idx = -1
                    if key == 'ESC':
                        continue

            if key == 'ENTER':
                if filtered:
                    chosen = filtered[selected_idx]
                    break
            elif key == 'DELETE':
                if filtered:
                    confirm_delete_idx = selected_idx
            elif key == 'ESC' or key == 'QUIT':
                if filter_text:
                    filter_text = ""
                    filtering_mode = False
                    selected_idx = 0
                else:
                    chosen = None
                    break
            elif key == 'UP':
                if filtered:
                    selected_idx = (selected_idx - 1) if selected_idx > 0 else len(filtered) - 1
            elif key == 'DOWN':
                if filtered:
                    selected_idx = (selected_idx + 1) if selected_idx < len(filtered) - 1 else 0
            elif key == 'PAGEUP':
                if filtered:
                    selected_idx = max(0, selected_idx - max_visible)
            elif key == 'PAGEDOWN':
                if filtered:
                    selected_idx = min(len(filtered) - 1, selected_idx + max_visible)
            elif key == 'HOME':
                selected_idx = 0
            elif key == 'END':
                if filtered:
                    selected_idx = len(filtered) - 1
            elif key == 'FILTER_PROMPT':
                filtering_mode = True
            elif key == 'BACKSPACE':
                if filter_text:
                    filter_text = filter_text[:-1]
                    selected_idx = 0
                elif filtering_mode:
                    filtering_mode = False
            elif isinstance(key, str) and len(key) == 1 and key.isprintable():
                if filtering_mode or filter_text:
                    filter_text += key
                    selected_idx = 0
                elif key in ('j', 'J'):
                    if filtered:
                        selected_idx = (selected_idx + 1) if selected_idx < len(filtered) - 1 else 0
                elif key in ('k', 'K'):
                    if filtered:
                        selected_idx = (selected_idx - 1) if selected_idx > 0 else len(filtered) - 1

    except KeyboardInterrupt:
        chosen = None
    finally:
        if HAS_TERMIOS and old_settings is not None and fd is not None:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        sys.stdout.write("\033[?25h")
        if prev_lines_count > 0:
            sys.stdout.write(f"\033[{prev_lines_count}A\r")
            for _ in range(prev_lines_count):
                sys.stdout.write("\033[K\n")
            sys.stdout.write(f"\033[{prev_lines_count}A\r")
        sys.stdout.flush()

    return chosen

def select_chat_numbered(current_session=None):
    """Fallback numbered chat loader for non-interactive / dumb terminals."""
    chats = list_saved_chats()
    if not chats:
        print(c("  no saved chats found.", DIM))
        return None
    print(c("  Saved chats:", BOLD))
    for i, ch in enumerate(chats[:20]):
        mark = "*" if ch.get("session") == current_session else " "
        print(f"   {mark} [{i+1}] {ch.get('saved_at', '')[:16]} - {ch.get('title', '')} ({ch.get('msg_count', 0)} msgs)")
    try:
        choice = input(f"  {c_prompt('Load chat [1-' + str(min(20, len(chats))) + '] (Enter to cancel)', CYAN)}: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= min(20, len(chats)):
            return chats[int(choice) - 1]
    except (EOFError, KeyboardInterrupt):
        return None
    return None

def handle_app_exit(session, model, agent_on, messages, title=None):
    """Exit handler. Prompts to save the chat; if declined, continued, or closed again, automatically deletes it."""
    has_user_msgs = any(m.get("role") == "user" for m in messages)

    print()
    should_save = False
    try:
        prompt_text = f"  {c_prompt('Save this chat before exiting?', BOLD)} {c_prompt('[y/N]', DIM)} "
        ans = input(prompt_text).strip().lower()
        if ans in ("c", "cancel", "r", "resume"):
            print(c("  resumed chat.", DIM))
            return False
        should_save = ans in ("y", "yes")
    except (KeyboardInterrupt, EOFError):
        # User closed the app again (e.g. second Ctrl-C / Ctrl-D) -> automatically delete!
        should_save = False
        print()
    except Exception:
        should_save = False

    if should_save:
        if not messages or not has_user_msgs:
            print(c("  (no chat messages to save)", DIM))
        else:
            chat_title = title or get_chat_title(messages, f"Chat {session[:6]}")
            now_str = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            filename = f"{now_str}_{session[:6]}.json"
            saved_path = save_chat_file(filename, session, model, agent_on, messages, title=chat_title)
            try:
                save_session(SAVE_PATH, session, model, agent_on, messages, title=chat_title)
            except Exception:
                pass
            print(f"  {c('saved chat', GREEN)} → {saved_path}")
        if os.path.exists(AUTOSAVE_PATH):
            try: os.remove(AUTOSAVE_PATH)
            except Exception: pass
    else:
        # User chose not to save or closed again -> automatically delete that chat
        if os.path.exists(AUTOSAVE_PATH):
            try: os.remove(AUTOSAVE_PATH)
            except Exception: pass
        if os.path.exists(SAVE_PATH):
            try:
                with open(SAVE_PATH, "r", encoding="utf-8") as sf:
                    sd = json.load(sf)
                if sd.get("session") == session:
                    os.remove(SAVE_PATH)
            except Exception:
                pass
        print(c("  chat deleted.", YELLOW))

    print(c("bye.", DIM))
    return True

def err(msg):
    print(c(f"  ! {msg}", RED))

# ----------------------------------------------------------- telemetry & btop ----
def get_system_telemetry():
    """Gather live system telemetry without external dependencies.
    Reads active kernel data from /proc/meminfo and /proc/loadavg (Linux)
    or ctypes GlobalMemoryStatusEx (Windows), matching btop data sources."""
    data = {
        "os_name": platform.system(),
        "os_release": platform.release(),
        "arch": platform.machine() or "unknown",
        "python_ver": platform.python_version(),
        "bitness": "32-bit" if sys.maxsize <= 2**32 else "64-bit",
        "cores": os.cpu_count() or 1,
        "load_avg": None,
        "cpu_model": None,
        "uptime_sec": None,
        "disk_free_gb": None,
        "disk_total_gb": None,
        "mem_total_mb": 0,
        "mem_used_mb": 0,
        "mem_avail_mb": 0,
        "mem_pct": 0.0,
        "swap_total_mb": 0,
        "swap_used_mb": 0,
        "process_rss_mb": 0.0,
        "has_btop": bool(shutil.which("btop")),
        "has_htop": bool(shutil.which("htop")),
    }

    # CPU load average
    if hasattr(os, "getloadavg"):
        try:
            data["load_avg"] = os.getloadavg()
        except Exception:
            pass

    # Disk usage
    try:
        root_path = "C:\\" if os.name == "nt" else "/"
        du = shutil.disk_usage(root_path)
        data["disk_total_gb"] = du.total / (1024**3)
        data["disk_free_gb"] = du.free / (1024**3)
    except Exception:
        pass

    # Linux /proc introspection
    if os.path.exists("/proc/cpuinfo"):
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("model name") or line.startswith("Hardware"):
                        parts = line.split(":", 1)
                        if len(parts) == 2:
                            data["cpu_model"] = parts[1].strip()
                            break
        except Exception:
            pass

    if os.path.exists("/proc/uptime"):
        try:
            with open("/proc/uptime", "r", encoding="utf-8") as f:
                data["uptime_sec"] = float(f.read().split()[0])
        except Exception:
            pass

    # Memory info (Linux /proc/meminfo)
    if os.path.exists("/proc/meminfo"):
        try:
            minfo = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.split(":")
                    if len(parts) == 2:
                        k = parts[0].strip()
                        v = parts[1].strip().split()[0]
                        minfo[k] = int(v)
            total = minfo.get("MemTotal", 0) // 1024
            avail = minfo.get("MemAvailable", minfo.get("MemFree", 0) + minfo.get("Buffers", 0) + minfo.get("Cached", 0)) // 1024
            used = max(0, total - avail)
            pct = (used / total * 100.0) if total else 0.0
            data["mem_total_mb"] = total
            data["mem_used_mb"] = used
            data["mem_avail_mb"] = avail
            data["mem_pct"] = pct

            sw_total = minfo.get("SwapTotal", 0) // 1024
            sw_free = minfo.get("SwapFree", 0) // 1024
            data["swap_total_mb"] = sw_total
            data["swap_used_mb"] = max(0, sw_total - sw_free)
        except Exception:
            pass
    elif os.name == "nt":
        # Windows OS version details
        try:
            wv = platform.win32_ver()
            if wv[0]:
                data["os_release"] = f"{wv[0]} (Build {wv[1]} {wv[2]})".strip()
        except Exception:
            pass

        # Windows CPU info from registry (winreg is Python stdlib)
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            cpu_name, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            data["cpu_model"] = cpu_name.strip()
            winreg.CloseKey(key)
        except Exception:
            pass

        # Windows uptime via GetTickCount / GetTickCount64
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            if hasattr(k32, "GetTickCount64"):
                millis = k32.GetTickCount64()
            else:
                millis = k32.GetTickCount()
            data["uptime_sec"] = millis / 1000.0
        except Exception:
            pass

        # Memory via GlobalMemoryStatusEx
        try:
            import ctypes
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                total = stat.ullTotalPhys // (1024 * 1024)
                avail = stat.ullAvailPhys // (1024 * 1024)
                used = total - avail
                data["mem_total_mb"] = total
                data["mem_used_mb"] = used
                data["mem_avail_mb"] = avail
                data["mem_pct"] = float(stat.dwMemoryLoad)
                pf_total = stat.ullTotalPageFile // (1024 * 1024)
                pf_avail = stat.ullAvailPageFile // (1024 * 1024)
                if pf_total > total:
                    sw_total = pf_total - total
                    sw_avail = min(sw_total, pf_avail)
                    data["swap_total_mb"] = sw_total
                    data["swap_used_mb"] = max(0, sw_total - sw_avail)
        except Exception:
            pass

    # Process memory RSS
    if os.path.exists("/proc/self/status"):
        try:
            with open("/proc/self/status", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        val = int(line.split()[1])  # in kB
                        data["process_rss_mb"] = val / 1024.0
                        break
        except Exception:
            pass
    elif HAS_RESOURCE:
        try:
            import resource
            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            data["process_rss_mb"] = rss / (1024.0 if sys.platform.startswith("linux") else 1048576.0)
        except Exception:
            pass

    return data

def print_status_report(session, model, agent_on, messages):
    tel = get_system_telemetry()
    print(c("\n── System & Resource Monitor (btop telemetry) ──────────────────────────", CYAN + BOLD))

    print(f"  {c('App Version:', BOLD):<22} v{VERSION}")
    bit_color = YELLOW if tel["bitness"] == "32-bit" else GREEN
    print(f"  {c('Host Platform:', BOLD):<22} {tel['os_name']} {tel['os_release']} ({c(tel['arch'], BOLD)})")
    print(f"  {c('Python Runtime:', BOLD):<22} v{tel['python_ver']} · {c(tel['bitness'], bit_color)} process")

    if tel.get("cpu_model"):
        print(f"  {c('CPU Model:', BOLD):<22} {tel['cpu_model']}")

    cpu_info = f"{tel['cores']} core(s)"
    if tel['load_avg']:
        l1, l5, l15 = tel['load_avg']
        cpu_info += f" · Load: {l1:.2f} (1m), {l5:.2f} (5m), {l15:.2f} (15m)"
    print(f"  {c('CPU & Cores:', BOLD):<22} {cpu_info}")

    if tel.get("uptime_sec") is not None:
        up = int(tel["uptime_sec"])
        days = up // 86400
        hrs = (up % 86400) // 3600
        mins = (up % 3600) // 60
        up_str = f"{days}d {hrs}h {mins}m" if days else f"{hrs}h {mins}m"
        print(f"  {c('System Uptime:', BOLD):<22} {up_str}")

    if tel.get("disk_free_gb") is not None and tel.get("disk_total_gb") is not None:
        d_pct = (tel["disk_free_gb"] / tel["disk_total_gb"] * 100.0) if tel["disk_total_gb"] else 0.0
        root_label = "C:\\" if os.name == "nt" else "/"
        print(f"  {c('Disk Free (' + root_label + '):', BOLD):<22} {tel['disk_free_gb']:.1f} GB / {tel['disk_total_gb']:.1f} GB ({d_pct:.1f}% free)")

    if tel['mem_total_mb'] > 0:
        bar_len = 20
        filled = int(bar_len * (tel['mem_pct'] / 100.0))
        bar_str = "█" * filled + "░" * (bar_len - filled)
        pct_color = GREEN if tel['mem_pct'] < 70 else (YELLOW if tel['mem_pct'] < 90 else RED)
        print(f"  {c('RAM Usage:', BOLD):<22} [{c(bar_str, pct_color)}] {tel['mem_pct']:.1f}% ({tel['mem_used_mb']} MB / {tel['mem_total_mb']} MB)")
        print(f"  {c('RAM Available:', BOLD):<22} {tel['mem_avail_mb']} MB free/available")
        if tel['swap_total_mb'] > 0:
            sw_pct = (tel['swap_used_mb'] / tel['swap_total_mb'] * 100.0) if tel['swap_total_mb'] else 0.0
            print(f"  {c('Swap Usage:', BOLD):<22} {tel['swap_used_mb']} MB / {tel['swap_total_mb']} MB ({sw_pct:.1f}%)")

    if tel['process_rss_mb'] > 0:
        print(f"  {c('Agent Process RSS:', BOLD):<22} {tel['process_rss_mb']:.1f} MB memory footprint")

    btop_status = c("INSTALLED", GREEN) if tel["has_btop"] else c("NOT INSTALLED", DIM)
    print(f"  {c('btop Monitor:', BOLD):<22} {btop_status}" + (" (type /btop to launch full TUI)" if tel["has_btop"] else " (sudo apt install btop)"))

    print(c("── Session & Inference Status ──────────────────────────────────────────", CYAN + DIM))
    print(f"  {c('Endpoint:', BOLD):<22} {API_BASE}")
    key_tag = c("SET (authenticated)", GREEN) if API_KEY else c("NONE (unauthenticated)", DIM)
    print(f"  {c('API Key:', BOLD):<22} {key_tag}")
    print(f"  {c('Active Model:', BOLD):<22} {c(model or 'none', GREEN)}")
    print(f"  {c('Agent Mode:', BOLD):<22} {c('ON (tools active)', GREEN) if agent_on else c('OFF (chat only)', YELLOW)}")
    auto_tag = c("ON (safe reads auto-approved)", GREEN) if AUTO_APPROVE_READ else c("OFF (all tools ask y/N)", DIM)
    print(f"  {c('Safe Auto-Approve:', BOLD):<22} {auto_tag}")
    print(f"  {c('Role & Skills:', BOLD):<22} {CURRENT_ROLE} ({len(get_active_skills())} active skills)")

    est_tok = _est_tokens(messages)
    ctx_pct = (est_tok / MAX_CONTEXT * 100.0) if MAX_CONTEXT else 0.0
    ctx_color = GREEN if ctx_pct < 60 else (YELLOW if ctx_pct < 85 else RED)
    user_turns = len([m for m in messages if m.get("role") == "user"])
    print(f"  {c('Context Usage:', BOLD):<22} ~{est_tok} / {MAX_CONTEXT} tokens ({c(f'{ctx_pct:.1f}%', ctx_color)})")
    print(f"  {c('Chat History:', BOLD):<22} {len(messages)} messages ({user_turns} user turns, session: {session[:6]})")
    print(c("────────────────────────────────────────────────────────────────────────\n", CYAN + DIM))

def launch_btop():
    """Launch interactive btop (or htop/top) full-screen monitor."""
    btop_bin = shutil.which("btop") or shutil.which("htop") or shutil.which("top")
    if not btop_bin:
        print(c("  ! neither btop, htop, nor top is installed on this system.", YELLOW))
        if os.name != "nt":
            print(c("    Install btop with: sudo apt-get install btop", DIM))
        return
    print(c(f"  Launching {os.path.basename(btop_bin)} (press 'q' inside monitor to return to chat)...", DIM))
    time.sleep(0.4)
    try:
        subprocess.run([btop_bin])
    except Exception as e:
        err(f"failed to launch {btop_bin}: {e}")

def handle_endpoint_command(arg):
    """View or switch the LLM API base endpoint dynamically."""
    global API_BASE
    if not arg:
        print(c(f"\n  Current API Endpoint: {API_BASE}", BOLD))
        print(c("  Testing connection…", DIM))
        t0 = time.monotonic()
        models = fetch_models()
        elapsed = (time.monotonic() - t0) * 1000
        if models is not None:
            print(c(f"  ✓ Connected ({elapsed:.0f}ms latency, {len(models)} models available)\n", GREEN))
        else:
            print(c(f"  ✗ Connection failed — server unreachable at {API_BASE}\n", RED))
        print(c("  To change endpoint: /endpoint <url>  (e.g. /endpoint http://localhost:1234/v1)\n", DIM))
        return None

    raw_url = arg.strip().rstrip("/")
    if not (raw_url.startswith("http://") or raw_url.startswith("https://")):
        raw_url = "http://" + raw_url
    test_urls = [raw_url]
    if not raw_url.endswith("/v1"):
        test_urls.insert(0, raw_url + "/v1")

    chosen_url = None
    models_found = None
    old_base = API_BASE
    for u in test_urls:
        print(c(f"  Testing {u}…", DIM))
        API_BASE = u
        ms = fetch_models()
        if ms is not None:
            chosen_url = u
            models_found = ms
            break

    if chosen_url is not None:
        API_BASE = chosen_url
        print(c(f"  ✓ Connected! Endpoint set to: {API_BASE}", GREEN))
        print(c(f"  ✓ Found {len(models_found)} models", GREEN))
        try:
            ans = input(f"  Save as default in {CONFIG_PATH}? [Y/n] ").strip().lower()
            if ans in ("", "y", "yes"):
                save_config(api_base=API_BASE)
                print(c("  ✓ Saved to config file.", GREEN))
        except (KeyboardInterrupt, EOFError):
            pass
        return models_found
    else:
        API_BASE = old_base
        err(f"could not reach server at {arg}")
        return None

def handle_key_command(arg):
    """View or set the API authentication key."""
    global API_KEY
    if not arg:
        if API_KEY:
            masked = API_KEY[:4] + "..." + API_KEY[-4:] if len(API_KEY) > 8 else "***"
            print(f"\n  {c('API Key:', BOLD)} {c(masked, GREEN)} (authenticated)")
        else:
            print(f"\n  {c('API Key:', BOLD)} {c('none', DIM)} (unauthenticated / local mode)")
        print(c("  Usage: /key <token> to set, or /key clear to remove\n", DIM))
        return
    arg_clean = arg.strip()
    if arg_clean.lower() in ("none", "clear", "reset"):
        API_KEY = None
        save_config(api_key="")
        print(c("  ✓ API Key cleared.", YELLOW))
    else:
        API_KEY = arg_clean
        save_config(api_key=API_KEY)
        masked = API_KEY[:4] + "..." + API_KEY[-4:] if len(API_KEY) > 8 else "***"
        print(c(f"  ✓ API Key set and saved: {masked}", GREEN))

def setup_readline(get_models_func=None):
    """Configure readline tab completion, terminal keybindings, and persistent history."""
    if "readline" not in sys.modules:
        return

    # Load persistent prompt history across sessions
    try:
        if os.path.exists(HISTORY_PATH):
            readline.read_history_file(HISTORY_PATH)
        readline.set_history_length(1000)
    except Exception:
        pass

    def _save_history():
        try:
            os.makedirs(os.path.dirname(HISTORY_PATH), exist_ok=True)
            readline.write_history_file(HISTORY_PATH)
        except Exception:
            pass
    atexit.register(_save_history)

    all_commands = [
        "/help", "/models", "/model", "/agent", "/auto", "/retry", "/compact",
        "/clear", "/skills", "/role", "/system", "/logo", "/banner", "/copy", "/export", "/temp",
        "/tokens", "/context", "/ctx", "/paste", "/chats", "/save", "/load",
        "/title", "/rename", "/endpoint", "/api", "/key", "/status", "/info",
        "/btop", "/top", "/monitor", "/delete", "/undo", "/quit", "/exit"
    ]

    def completer(text, state):
        line = readline.get_line_buffer()
        begidx = readline.get_begidx()

        if begidx == 0 or not line.strip().startswith("/"):
            if text.startswith("/"):
                matches = [cmd for cmd in all_commands if cmd.startswith(text)]
                if state < len(matches):
                    return matches[state]
            return None

        parts = line[:begidx].split()
        first_word = parts[0].lower() if parts else ""
        options = []

        if first_word in ("/role",):
            options = [r for r in SYSTEM_ROLES.keys() if r.startswith(text)]
        elif first_word in ("/model",):
            if get_models_func:
                ms = get_models_func() or []
                options = [m for m in ms if m.startswith(text)]
        elif first_word in ("/agent", "/auto"):
            options = [opt for opt in ["on", "off"] if opt.startswith(text)]
        elif first_word in ("/skills",):
            if len(parts) == 1:
                options = [opt for opt in ["list", "on", "off", "view", "new", "suggest", "delete"] if opt.startswith(text)]
            elif len(parts) >= 2 and parts[1].lower() in ("on", "off", "view", "delete"):
                try:
                    sks = list_skills()
                    options = [s["name"] for s in sks if s.get("name", "").startswith(text)]
                except Exception:
                    options = []
        elif first_word in ("/load", "/delete"):
            try:
                chats = list_saved_chats()
                filenames = [ch["filename"] for ch in chats] + [os.path.splitext(ch["filename"])[0] for ch in chats]
                options = [fn for fn in filenames if fn.startswith(text)]
            except Exception:
                options = []

        if state < len(options):
            return options[state]
        return None

    try:
        readline.set_completer(completer)
        readline.parse_and_bind("tab: complete")
        if readline.__doc__ and "libedit" in readline.__doc__:
            readline.parse_and_bind("bind ^I rl_complete")
        readline.parse_and_bind("set horizontal-scroll-mode off")
        readline.parse_and_bind(r'"\e[13;2u": "\\\n"')
        readline.parse_and_bind(r'"\e[27;2;13~": "\\\n"')
        readline.parse_and_bind(r'"\e\r": "\\\n"')
        readline.parse_and_bind(r'"\e\n": "\\\n"')
    except Exception:
        pass

# ------------------------------------------------------------------- main ----
def chat_turn(messages, line, model, agent_on):
    """Run one user turn (stream or agent). Rolls back on failure.
    Returns dict(usage, elapsed) on success, None otherwise."""
    start = len(messages)          # rollback point for this turn
    messages.append({"role": "user", "content": line})
    t0 = time.monotonic()
    draw_divider_top(model)
    try:
        if agent_on:
            text, usage = agent_turn(messages, model)
            print_response_intro()
            clean_text = text.lstrip("\r\n")
            if clean_text.startswith(" "):
                clean_text = clean_text[1:]
            print(format_code_blocks(clean_text))
        else:
            text, usage = stream_chat(messages, model)
    except KeyboardInterrupt:
        print(c("\n[interrupted]", YELLOW))
        del messages[start:]       # drop everything this turn added
        return None
    except urllib.error.URLError as e:
        err(f"connection failed ({e.reason}) — is LM Studio running at {API_BASE}?")
        del messages[start:]
        return None
    except Exception as e:
        err(str(e))
        del messages[start:]
        return None

    elapsed = time.monotonic() - t0
    if not text:
        err("empty response from server")
        del messages[start:]
        return None
    if not agent_on:
        messages.append({"role": "assistant", "content": text})
    elif text == "[stopped: too many tool round-trips]":
        messages.append({"role": "assistant", "content": text})

    global LAST_RESPONSE
    LAST_RESPONSE = text

    draw_divider_bottom(usage, elapsed)
    return {"usage": usage, "elapsed": elapsed}

def main():
    if any(arg in ("--show-logo", "-l", "--logo") for arg in sys.argv[1:]):
        print(render_banner())
        sys.exit(0)
    if any(arg in ("--version", "-V") for arg in sys.argv[1:]):
        print(f"Legacy Agent v{VERSION}")
        sys.exit(0)

    global CURRENT_ROLE, CUSTOM_SYSTEM_PROMPT, AUTO_APPROVE_READ, LAST_RESPONSE, TEMPERATURE, MAX_TOKENS, MAX_CONTEXT
    load_config()
    session = os.urandom(4).hex()
    session_title = None
    models = fetch_models()
    model = models[0] if models else None
    agent_on = False
    messages = []
    turns = 0
    last_turn = None               # (line, start_index) for /retry

    # ---- readline completion, history, and terminal bindings ----
    setup_readline(lambda: models)

    # ---- signal handling (clean up on window close / SIGTERM) ----
    def _sig_cleanup(signum, frame):
        # Do not delete AUTOSAVE_PATH so the user can recover unsaved chats on next startup
        sys.exit(0)

    for sig_name in ("SIGHUP", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _sig_cleanup)
            except (AttributeError, ValueError, OSError):
                pass

    # ---- resume from crash or previous session? ----
    if os.path.exists(AUTOSAVE_PATH):
        try:
            with open(AUTOSAVE_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            sm = saved.get("messages") or []
            if sm and any(m.get("role") == "user" for m in sm):
                when = saved.get("saved_at", "?")[:19]
                if sys.stdin.isatty():
                    try:
                        ans = input(f"  found unsaved chat from {when} ({len(sm)} msgs) — recover? [Y/n] ").strip().lower()
                    except (KeyboardInterrupt, EOFError):
                        ans = "n"
                    ok = ans in ("", "y", "yes")
                else:
                    ok = True
                if ok:
                    messages = sm
                    turns = len([m for m in sm if m["role"] == "user"])
                    session = saved.get("session") or session
                    if saved.get("title"):
                        session_title = saved["title"]
                    if saved.get("model"):
                        model = saved["model"]
                    agent_on = bool(saved.get("agent", False))
                else:
                    try: os.remove(AUTOSAVE_PATH)
                    except Exception: pass
        except Exception:
            pass

    saved_chats = list_saved_chats()
    skills = list_skills()
    active_skills = [s for s in skills if s.get("active")]

    print(render_banner())
    print()
    print(f"  {c('version', DIM):<10} v{VERSION}")
    print(f"  {c('endpoint', DIM):<10} {API_BASE}")
    if models:
        print(f"  {c('models', DIM):<10} {len(models)} loaded — default "
              f"{c(model, GREEN)}   ({c('/model to switch', DIM)})")
    else:
        print(f"  {c('models', DIM):<10} {c('API unreachable — will retry on first message', YELLOW)}")
    print(f"  {c('session', DIM):<10} {session}" + (f"   ({c('resumed', DIM)})" if messages else ""))
    role_color = BURNT_ORANGE if CURRENT_ROLE in ("rusty", "default") else GREEN
    print(f"  {c('role', DIM):<10} {c(CURRENT_ROLE, role_color)}" + (f"   ({c(str(len(active_skills)), GREEN)} active skills)" if active_skills else ""))
    if saved_chats:
        print(f"  {c('chats', DIM):<10} {len(saved_chats)} saved in history   ({c('/chats to browse', DIM)})")
    print(f"\n{COMMANDS_LIST}\n")

    def post_turn(res):
        """Auto-save + context guard after a successful turn."""
        nonlocal turns
        if not res:
            return
        usage = res.get("usage") or {}
        pt = usage.get("prompt_tokens")
        if pt is None or pt == 0:
            pt = _est_tokens(messages)
        if pt and pt > MAX_CONTEXT * 0.85:
            if trim_history(messages):
                print(c("  [context near limit — trimmed oldest turns]", YELLOW))
        try:
            save_session(AUTOSAVE_PATH, session, model, agent_on, messages, title=session_title)
        except Exception:
            pass
        turns += 1
        gc.collect()

    while True:
        try:
            line = read_user_prompt()
            if line is None:
                if handle_app_exit(session, model, agent_on, messages, title=session_title):
                    return
                continue
        except (KeyboardInterrupt, EOFError):
            if handle_app_exit(session, model, agent_on, messages, title=session_title):
                return
            continue

        if not line:
            continue
        if line.lower() in ("quit", "exit", "q"):
            if handle_app_exit(session, model, agent_on, messages, title=session_title):
                return
            continue

        # ---- shell escape ----
        if line.startswith("!"):
            cmd_body = line[1:].strip()
            if cmd_body.startswith("cd ") or cmd_body == "cd":
                target_dir = cmd_body[3:].strip() if cmd_body.startswith("cd ") else "~"
                try:
                    target_dir = os.path.expanduser(target_dir) if target_dir else os.path.expanduser("~")
                    os.chdir(target_dir)
                    print(c(f"  cwd: {os.getcwd()}", GREEN))
                except Exception as e:
                    err(f"cd failed: {e}")
            else:
                rc = subprocess.run(cmd_body, shell=True)
                if rc.returncode != 0:
                    err(f"shell exited {rc.returncode}")
            continue

        # ---- commands ----
        if line.startswith("/"):
            cmd, _, arg = line.partition(" ")
            cmd, arg = cmd.lower(), arg.strip()

            if cmd == "/help":
                print(HELP)

            elif cmd == "/models":
                ms = fetch_models() or models
                if not ms:
                    err(f"cannot reach {API_BASE}")
                elif arg in ("-l", "--list", "list"):
                    for m in ms:
                        mark = c("*", GREEN + BOLD) if m == model else " "
                        print(f"  {mark} {m}")
                else:
                    if is_interactive_terminal():
                        chosen = select_model_interactive(ms, current_model=model)
                    else:
                        chosen = select_model_numbered(ms, current_model=model)
                    if chosen and chosen != model:
                        model = chosen
                        print(f"  {c('model', DIM)} → {c(model, GREEN)}")
                    elif chosen:
                        print(f"  {c('model unchanged', DIM)} ({c(model, GREEN)})")

            elif cmd == "/model":
                ms = fetch_models() or models or []
                if not ms:
                    err(f"cannot reach {API_BASE}")
                    continue
                if not arg:
                    if is_interactive_terminal():
                        chosen = select_model_interactive(ms, current_model=model)
                    else:
                        chosen = select_model_numbered(ms, current_model=model)
                    if chosen and chosen != model:
                        model = chosen
                        print(f"  {c('model', DIM)} → {c(model, GREEN)}")
                    elif chosen:
                        print(f"  {c('model unchanged', DIM)} ({c(model, GREEN)})")
                    continue
                matches = [m for m in ms if arg.lower() in m.lower()]
                if len(matches) == 1:
                    model = matches[0]
                    print(f"  {c('model', DIM)} → {c(model, GREEN)}")
                elif len(matches) > 1:
                    if is_interactive_terminal():
                        chosen = select_model_interactive(matches, current_model=model)
                    else:
                        chosen = select_model_numbered(matches, current_model=model)
                    if chosen and chosen != model:
                        model = chosen
                        print(f"  {c('model', DIM)} → {c(model, GREEN)}")
                    elif chosen:
                        print(f"  {c('model unchanged', DIM)} ({c(model, GREEN)})")
                else:
                    err(f"no model matching '{arg}'")

            elif cmd == "/agent":
                if arg.lower() in ("on", "true", "1"):
                    agent_on = True
                    print(c("  agent ON — tools enabled (each call asks y/N).", GREEN))
                elif arg.lower() in ("off", "false", "0"):
                    agent_on = False
                    print(c("  agent OFF.", YELLOW))
                else:
                    print(f"  agent is {c('ON' if agent_on else 'OFF', BOLD)} — use /agent on|off")

            elif cmd == "/auto":
                if arg.lower() in ("on", "true", "1"):
                    AUTO_APPROVE_READ = True
                    save_config(auto_read=True)
                    print(c("  auto-approve safe reads ON (read_file, list_dir, web_fetch run without prompt).", GREEN))
                elif arg.lower() in ("off", "false", "0"):
                    AUTO_APPROVE_READ = False
                    save_config(auto_read=False)
                    print(c("  auto-approve safe reads OFF (all tool calls require confirmation).", YELLOW))
                else:
                    st = c("ON", GREEN) if AUTO_APPROVE_READ else c("OFF", YELLOW)
                    print(f"  safe auto-approve is {st} — use /auto on|off")

            elif cmd == "/undo":
                if not messages:
                    err("nothing to undo — chat history is empty")
                    continue
                last_user_idx = None
                for idx in range(len(messages) - 1, -1, -1):
                    if messages[idx].get("role") == "user":
                        last_user_idx = idx
                        break
                if last_user_idx is not None:
                    removed = messages[last_user_idx:]
                    del messages[last_user_idx:]
                    turns = max(0, turns - 1)
                    last_turn = None
                    LAST_RESPONSE = ""
                    for m in reversed(messages):
                        if m.get("role") == "assistant":
                            LAST_RESPONSE = m.get("content", "")
                            break
                    try:
                        save_session(AUTOSAVE_PATH, session, model, agent_on, messages, title=session_title)
                    except Exception:
                        pass
                    gc.collect()
                    print(c(f"  ↶ undone last turn ({len(removed)} messages removed, {len(messages)} remain).", GREEN))
                else:
                    messages.clear()
                    turns = 0
                    last_turn = None
                    LAST_RESPONSE = ""
                    gc.collect()
                    print(c("  chat history cleared.", DIM))

            elif cmd == "/retry":
                if not last_turn or model is None:
                    err("nothing to retry")
                    continue
                rline, rstart = last_turn
                del messages[rstart:]
                print(c(f"  ↻ retrying: {rline[:60]}", DIM))
                res = chat_turn(messages, rline, model, agent_on)
                post_turn(res)

            elif cmd == "/compact":
                if model is None:
                    err("no connection yet")
                    continue
                if compact_history(messages, model):
                    save_session(SAVE_PATH, session, model, agent_on, messages, title=session_title)
                    gc.collect()

            elif cmd == "/clear":
                messages = []
                turns = 0
                last_turn = None
                LAST_RESPONSE = ""
                session_title = None
                if os.path.exists(AUTOSAVE_PATH):
                    try: os.remove(AUTOSAVE_PATH)
                    except Exception: pass
                gc.collect()
                print(c("  history cleared.", DIM))

            elif cmd == "/skills":
                handle_skills_command(arg, messages, model)

            elif cmd == "/role":
                if not arg:
                    print(c("\n  Available roles:", BOLD))
                    for rk, rv in SYSTEM_ROLES.items():
                        mark = c("*", GREEN + BOLD) if rk == CURRENT_ROLE and not CUSTOM_SYSTEM_PROMPT else " "
                        print(f"  {mark} {c(rk, CYAN):<12} {rv.format(os_name='system')}")
                    if CUSTOM_SYSTEM_PROMPT:
                        print(c(f"  * {c('custom', YELLOW):<12} {CUSTOM_SYSTEM_PROMPT[:60]}…", DIM))
                    print(c("  Use /role <name> to switch, or /system to set custom prompt.\n", DIM))
                else:
                    target = arg.lower().strip()
                    if target in SYSTEM_ROLES:
                        CURRENT_ROLE = target
                        CUSTOM_SYSTEM_PROMPT = None
                        save_config(role=CURRENT_ROLE)
                        rc = BURNT_ORANGE if CURRENT_ROLE in ("rusty", "default") else GREEN
                        print(f"  {c('role', DIM)} → {c(CURRENT_ROLE, rc)} (saved to config)")
                    else:
                        err(f"unknown role '{arg}'. Choose from: {', '.join(SYSTEM_ROLES.keys())}")

            elif cmd in ("/logo", "/banner"):
                print(render_banner())

            elif cmd == "/system":
                if not arg:
                    active_prompt = build_system_prompt(agent_on)
                    print(f"\n  {c('Active System Prompt:', BOLD)}")
                    for sline in active_prompt.split("\n"):
                        print(f"    {sline}")
                    print()
                elif arg.lower() in ("default", "reset", "rusty"):
                    CUSTOM_SYSTEM_PROMPT = None
                    CURRENT_ROLE = "rusty"
                    save_config(role="rusty")
                    print(c("  system prompt reset to default (Rusty).", GREEN))
                else:
                    CUSTOM_SYSTEM_PROMPT = arg
                    print(f"  {c('system prompt updated', GREEN)} ({len(arg)} chars)")

            elif cmd == "/copy":
                copy_to_clipboard(LAST_RESPONSE)

            elif cmd == "/export":
                export_chat_markdown(messages, model, session, agent_on, filename=arg)

            elif cmd == "/temp":
                if not arg:
                    print(f"  {c('temperature', DIM)}: {TEMPERATURE}")
                else:
                    try:
                        val = float(arg)
                        if 0.0 <= val <= 2.0:
                            TEMPERATURE = val
                            save_config(temperature=TEMPERATURE)
                            print(f"  {c('temperature', DIM)} → {c(str(TEMPERATURE), GREEN)} (saved to config)")
                        else:
                            err("temperature must be between 0.0 and 2.0")
                    except ValueError:
                        err("invalid temperature — expected float (e.g. 0.2, 0.7)")

            elif cmd == "/tokens":
                if not arg:
                    print(f"  {c('max_tokens', DIM)}: {MAX_TOKENS}")
                else:
                    try:
                        val = int(arg)
                        if 32 <= val <= 32768:
                            MAX_TOKENS = val
                            save_config(max_tokens=MAX_TOKENS)
                            print(f"  {c('max_tokens', DIM)} → {c(str(MAX_TOKENS), GREEN)} (saved to config)")
                        else:
                            err("max_tokens must be between 32 and 32768")
                    except ValueError:
                        err("invalid tokens — expected integer (e.g. 1024, 2048)")

            elif cmd in ("/context", "/ctx"):
                if not arg:
                    est_tok = _est_tokens(messages)
                    ctx_pct = (est_tok / MAX_CONTEXT * 100.0) if MAX_CONTEXT else 0.0
                    print(f"  {c('max_context', DIM)}: {MAX_CONTEXT} tokens (current usage: ~{est_tok} / {MAX_CONTEXT}, {ctx_pct:.1f}%)")
                else:
                    try:
                        val = int(arg)
                        if 512 <= val <= 131072:
                            MAX_CONTEXT = val
                            save_config(max_context=MAX_CONTEXT)
                            print(f"  {c('max_context', DIM)} → {c(str(MAX_CONTEXT), GREEN)} tokens (saved to config)")
                        else:
                            err("max_context must be between 512 and 131072")
                    except ValueError:
                        err("invalid context limit — expected integer (e.g. 4096, 8192, 16384)")

            elif cmd == "/paste":
                print(c("  [paste mode — enter multi-line text, finish with '.' on an empty line or Ctrl-D/Z]", DIM))
                lines = []
                while True:
                    try:
                        pline = input(c_prompt("... ", DIM))
                        if pline.strip() == ".":
                            break
                        lines.append(pline)
                    except (KeyboardInterrupt, EOFError):
                        break
                pasted = "\n".join(lines).strip()
                if not pasted:
                    continue
                line = pasted
                if model is None:
                    models = fetch_models()
                    if not models:
                        err(f"cannot reach {API_BASE} — is LM Studio running?")
                        continue
                    model = models[0]
                    print(c(f"  (connected — using {model})", DIM))
                last_turn = (line, len(messages))
                res = chat_turn(messages, line, model, agent_on)
                post_turn(res)
                continue

            elif cmd == "/chats":
                if is_interactive_terminal():
                    chosen = browse_chats_interactive(current_session=session)
                else:
                    chosen = select_chat_numbered(current_session=session)
                if chosen:
                    messages = list(chosen.get("messages", []))
                    session = chosen.get("session") or os.urandom(4).hex()
                    session_title = chosen.get("title")
                    turns = chosen.get("turn_count", len([m for m in messages if m.get("role") == "user"]))
                    if chosen.get("model"):
                        model = chosen["model"]
                    agent_on = bool(chosen.get("agent", False))
                    last_turn = None
                    gc.collect()
                    print(f"  {c('loaded chat', DIM)} → {c(chosen.get('title',''), GREEN)} ({len(messages)} msgs, model: {model})")

            elif cmd == "/save":
                title = session_title or get_chat_title(messages, f"Chat {session[:6]}")
                if arg:
                    path = save_chat_file(arg, session, model, agent_on, messages, title=title)
                else:
                    now_str = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
                    filename = f"{now_str}_{session[:6]}.json"
                    path = save_chat_file(filename, session, model, agent_on, messages, title=title)
                try:
                    save_session(SAVE_PATH, session, model, agent_on, messages, title=title)
                except Exception:
                    pass
                if os.path.exists(AUTOSAVE_PATH):
                    try: os.remove(AUTOSAVE_PATH)
                    except Exception: pass
                print(f"  {c('saved chat', DIM)} → {path}")

            elif cmd in ("/title", "/rename"):
                if not arg:
                    current_t = session_title or get_chat_title(messages, f"Chat {session[:6]}")
                    print(f"  {c('Chat Title:', BOLD)} {current_t}")
                    print(c("  Usage: /title <new title> to rename current conversation\n", DIM))
                else:
                    session_title = arg.strip()
                    try:
                        save_session(AUTOSAVE_PATH, session, model, agent_on, messages, title=session_title)
                    except Exception:
                        pass
                    print(c(f"  ✓ Chat title set to: \"{session_title}\"", GREEN))

            elif cmd == "/load":
                if not arg:
                    if is_interactive_terminal():
                        chosen = browse_chats_interactive(current_session=session)
                    else:
                        chosen = select_chat_numbered(current_session=session)
                    if chosen:
                        messages = list(chosen.get("messages", []))
                        session = chosen.get("session") or os.urandom(4).hex()
                        session_title = chosen.get("title")
                        turns = chosen.get("turn_count", len([m for m in messages if m.get("role") == "user"]))
                        if chosen.get("model"):
                            model = chosen["model"]
                        agent_on = bool(chosen.get("agent", False))
                        last_turn = None
                        gc.collect()
                        print(f"  {c('loaded chat', DIM)} → {c(chosen.get('title',''), GREEN)} ({len(messages)} msgs, model: {model})")
                    continue
                # If argument provided, load by path or substring match
                target_path = os.path.expanduser(arg)
                if not os.path.exists(target_path):
                    target_path = os.path.join(CHATS_DIR, arg if arg.endswith(".json") else arg + ".json")
                if not os.path.exists(target_path):
                    chats = list_saved_chats()
                    matches = [ch for ch in chats if arg.lower() in ch["title"].lower() or arg.lower() in ch["filename"].lower()]
                    if len(matches) == 1:
                        target_path = matches[0]["path"]
                    elif len(matches) > 1:
                        chosen = browse_chats_interactive(current_session=session)
                        if chosen:
                            messages = list(chosen.get("messages", []))
                            session = chosen.get("session") or os.urandom(4).hex()
                            session_title = chosen.get("title")
                            turns = chosen.get("turn_count", len([m for m in messages if m.get("role") == "user"]))
                            if chosen.get("model"):
                                model = chosen["model"]
                            agent_on = bool(chosen.get("agent", False))
                            last_turn = None
                            gc.collect()
                            print(f"  {c('loaded chat', DIM)} → {c(chosen.get('title',''), GREEN)}")
                        continue
                    else:
                        err(f"no chat matching '{arg}'")
                        continue
                try:
                    with open(target_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    msgs = data.get("messages") or []
                    if not all(isinstance(m, dict) and "role" in m and ("content" in m or "tool_calls" in m) for m in msgs):
                        raise ValueError("bad message format")
                    messages, turns = msgs, len([m for m in msgs if m["role"] == "user"])
                    session = data.get("session") or os.urandom(4).hex()
                    session_title = data.get("title") or get_chat_title(messages)
                    last_turn = None
                    if data.get("model"):
                        model = data["model"]
                    agent_on = bool(data.get("agent", False))
                    gc.collect()
                    print(f"  {c('loaded chat', DIM)} → {c(session_title, GREEN)} ({len(messages)} msgs from {target_path})")
                except Exception as e:
                    err(f"load failed: {e}")

            elif cmd in ("/endpoint", "/api"):
                new_models = handle_endpoint_command(arg)
                if new_models is not None:
                    models = new_models
                    if not model or model not in models:
                        model = models[0] if models else None

            elif cmd == "/key":
                handle_key_command(arg)

            elif cmd in ("/status", "/info"):
                print_status_report(session, model, agent_on, messages)

            elif cmd in ("/btop", "/top", "/monitor"):
                launch_btop()

            elif cmd == "/delete":
                if not arg:
                    err("specify chat name or path to delete: /delete <name>")
                    continue
                chats = list_saved_chats()
                matches = [ch for ch in chats if arg.lower() in ch["title"].lower() or arg.lower() in ch["filename"].lower()]
                target_chat = None
                if os.path.exists(os.path.expanduser(arg)):
                    target_path = os.path.expanduser(arg)
                    target_chat = {"path": target_path, "title": os.path.basename(target_path)}
                elif len(matches) == 1:
                    target_chat = matches[0]
                elif len(matches) > 1:
                    print(c(f"  multiple chats match '{arg}':", YELLOW))
                    for m in matches[:5]:
                        print(f"    {m['filename']} - {m['title']}")
                    continue
                else:
                    err(f"no saved chat found matching '{arg}'")
                    continue

                del_title = target_chat.get("title", target_chat["path"])
                ans = input(f"  Delete chat '{del_title}'? [y/N] ").strip().lower()
                if ans in ("y", "yes"):
                    try:
                        if os.path.exists(target_chat["path"]):
                            os.remove(target_chat["path"])
                        print(c(f"  ✓ Deleted chat '{del_title}'.", YELLOW))
                    except Exception as e:
                        err(f"delete failed: {e}")
                else:
                    print(c("  Cancelled.", DIM))

            elif cmd in ("/quit", "/exit"):
                if handle_app_exit(session, model, agent_on, messages, title=session_title):
                    return
                continue

            else:
                err(f"unknown command '{cmd}' — try /help")
            continue

        # ---- chat turn ----
        if model is None:  # API was down at startup; retry now
            models = fetch_models()
            if not models:
                err(f"cannot reach {API_BASE} — is LM Studio running?")
                continue
            model = models[0]
            print(c(f"  (connected — using {model})", DIM))

        last_turn = (line, len(messages))
        res = chat_turn(messages, line, model, agent_on)
        post_turn(res)

if __name__ == "__main__":
    main()
