"""Carry a conversation on in a terminal: "Continue in terminal" in the answer
window.

Both bots keep a conversation as a session of their own, so the terminal
resumes the very same one, tool results and all:

    Claude Code   claude --resume <session>        in claude_code.WORK_DIR, where
                                                    Brepper started it (Claude Code
                                                    keeps sessions per folder)
    Pi            pi --session <session>           in pi_agent.WORK_DIR
    Hermes        hermes [-p <profile>] --resume <session>
                                                    on the computer Hermes runs on

A Hermes on another computer (the workstation answering this PC) cannot be
opened from here: the window copies the command instead, to run there. Other
bots keep no session to resume. No Qt.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

_SESSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_PROFILE = re.compile(r"/p/([a-z0-9][a-z0-9_-]*)/v1/?$")


def _safe(session: str) -> bool:
    return bool(_SESSION.match(session or ""))


def claude_command(session: str) -> list:
    import claude_code
    prog = claude_code.program()
    return [prog, "--resume", session] if prog and _safe(session) else []


def pi_command(session: str) -> list:
    import pi_agent
    prog = pi_agent.program()
    return [prog, "--session", session] if prog and _safe(session) else []


def hermes_command(session: str, profile: str = "") -> list:
    """The command that resumes a Hermes session (the program by name: it
    may run on another computer)."""
    if not _safe(session):
        return []
    return ["hermes"] + (["-p", profile] if profile and profile != "default" else []) + ["--resume", session]


def profile_of(bot_url: str) -> str:
    m = _PROFILE.search(urlparse((bot_url or "").strip()).path)
    return m.group(1) if m else ""


def is_here(bot_url: str) -> bool:
    """Whether the bot address is a service on this computer."""
    return urlparse((bot_url or "").strip()).hostname in ("127.0.0.1", "localhost", "::1")


def hermes_program() -> str:
    found = shutil.which("hermes")
    if found:
        return found
    guess = Path.home() / ".local" / "bin" / "hermes"
    return str(guess) if guess.is_file() and os.access(guess, os.X_OK) else ""


def _clean_env() -> dict:
    """The environment for a terminal: without what a bundled Brepper set for
    its own libraries (PyInstaller), which would break the terminal."""
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        for var in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
            orig = env.pop(var + "_ORIG", None)
            if orig is not None:
                env[var] = orig
            else:
                env.pop(var, None)
    return env


# Linux terminals and how each takes a command to run.
_LINUX = (("gnome-terminal", ["--"]), ("konsole", ["-e"]), ("xfce4-terminal", ["-x"]), ("kgx", ["--"]),
          ("ptyxis", ["--"]), ("tilix", ["-e"]), ("kitty", []), ("alacritty", ["-e"]), ("foot", []),
          ("wezterm", ["start", "--"]), ("x-terminal-emulator", ["-e"]), ("xterm", ["-e"]))


def launch_args(argv: list, cwd: str, platform: str = sys.platform, which=shutil.which) -> Optional[list]:
    """The command that opens a terminal window running argv in cwd, or None
    when no terminal is found."""
    if platform == "win32":
        # In a console of its own (CREATE_NEW_CONSOLE). An npm program is a
        # .cmd, which needs cmd; "call" keeps a quoted path with spaces whole.
        if argv and argv[0].lower().endswith((".cmd", ".bat")):
            return ["cmd", "/k", "call"] + list(argv)
        return list(argv)
    if platform == "darwin":
        line = "cd " + shlex.quote(cwd) + " && " + shlex.join(argv)
        script = 'tell application "Terminal" to do script "{}"'.format(line.replace("\\", "\\\\").replace('"', '\\"'))
        return ["osascript", "-e", script, "-e", 'tell application "Terminal" to activate']
    for name, flag in _LINUX:
        found = which(name)
        if found:
            return [found] + flag + argv
    return None


def open_terminal(argv: list, cwd: str) -> bool:
    """Open a terminal window that runs argv in cwd; False when there is none."""
    if not argv:
        return False
    args = launch_args(argv, cwd)
    if args is None:
        return False
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if sys.platform == "win32" else 0
    try:
        subprocess.Popen(args, cwd=cwd, env=_clean_env(), creationflags=flags, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=sys.platform != "win32")
    except OSError:
        return False
    return True
