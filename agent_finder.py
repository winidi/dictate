"""What "Ask your bot" could talk to on this computer, found for the set-up:
Claude Code and Pi (programs), and chat servers on their usual ports
(Hermes, Ollama, LM Studio, llama.cpp). No Qt; scan() may take a second or
two, so it runs in a thread.

Only this computer is looked at (127.0.0.1), and only for a list of models:
nothing is asked and nothing is sent.
"""
import os
import sys
from pathlib import Path

import requests

# Usual addresses of OpenAI-compatible servers on this computer.
SERVERS = [
    ("Hermes", "http://127.0.0.1:8642/v1"),
    ("Ollama", "http://127.0.0.1:11434/v1"),
    ("LM Studio", "http://127.0.0.1:1234/v1"),
    ("llama.cpp / vLLM", "http://127.0.0.1:8080/v1"),
]

# Claude Code's own installer, as its documentation gives it.
CLAUDE_INSTALL = {
    "win32": "irm https://claude.ai/install.ps1 | iex",
    "other": "curl -fsSL https://claude.ai/install.sh | bash",
}


def claude_install_command() -> str:
    return CLAUDE_INSTALL["win32" if sys.platform == "win32" else "other"]


def claude_install_shell() -> str:
    """Where the command goes: PowerShell on Windows, a terminal elsewhere."""
    return "PowerShell" if sys.platform == "win32" else "Terminal"


def hermes_key(home=None) -> str:
    """The API_SERVER_KEY of Hermes on this computer (its own .env), or ""."""
    home = Path(home or os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    try:
        text = (home / ".env").read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("API_SERVER_KEY="):
            return line.split("=", 1)[1].strip().strip("\"'")
    return ""


def probe(url: str, key: str = "", timeout: float = 1.0):
    """(status, models): "ok" with the model names, "key" when the server
    wants a key, "" when nothing answers there."""
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        r = requests.get(url.rstrip("/") + "/models", headers=headers, timeout=timeout)
    except requests.RequestException:
        return "", []
    if r.status_code in (401, 403):
        return "key", []
    if r.status_code != 200:
        return "", []
    try:
        data = r.json().get("data") or []
        return "ok", [str(m.get("id")) for m in data if isinstance(m, dict) and m.get("id")]
    except (ValueError, AttributeError):
        return "", []


def servers(timeout: float = 1.0, home=None) -> list:
    """The chat servers answering on this computer, as dicts with name, url,
    key (Hermes' own, when it wants one and has it here), model (the only
    one, else "") and ok (False: it wants a key Brepper does not have)."""
    found = []
    for name, url in SERVERS:
        status, models = probe(url, timeout=timeout)
        key = ""
        if status == "key" and name == "Hermes":
            key = hermes_key(home)
            if key:
                status, models = probe(url, key, timeout)
        if not status:
            continue
        found.append({"name": name, "url": url, "key": key if status == "ok" else "",
                      "model": models[0] if len(models) == 1 else "", "ok": status == "ok"})
    return found


def scan(timeout: float = 1.0, home=None) -> dict:
    """Everything at once: {"claude": path or "", "pi": path or "", "servers": [...]}."""
    import claude_code
    import pi_agent
    return {"claude": claude_code.program(), "pi": pi_agent.program(), "servers": servers(timeout, home)}
