"""Hermes on this workstation: its profiles, as bot connections for people.

One Hermes serves every profile (gateway.multiplex_profiles) under its own
address, http://<hermes>/p/<profile>/v1, opened only by that profile's own
API_SERVER_KEY (in ~/.hermes/profiles/<profile>/.env). A person who gets a
profile reaches exactly that profile: its memory, sessions, skills, tools.

Only a convenience: any other agent is entered by address and key by hand
(server/people.py takes either). No Qt.

Every profile runs as the same user on this machine. What a profile may do
through the API (Brepper) is its platform_toolsets.api_server; left unset,
Hermes gives it every tool: terminal, files, browser, code. Such a profile
can read the whole machine, the owner's files and keys included, so it is
for the owner only. For anyone else Brepper wants it locked (locked(),
lock()): only tools that stay inside the profile (SAFE_TOOLSETS) and its own
MCP servers (its Yorik account). create() makes a new profile that way.
Changes go through the hermes program (hermes -p <profile> config …).
"""
import json
import os
import re
import secrets
import shutil
import subprocess
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlparse

HERMES_HOME = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
DEFAULT_BASE = "http://127.0.0.1:8642"
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
# Tools that stay inside the profile: web search and reading web pages
# (Hermes refuses local addresses), its own memory, past sessions, skills
# and to-do list, pictures and speech it makes. Not vision: it reads image
# files from any path.
SAFE_TOOLSETS = ("web", "search", "x_search", "memory", "session_search", "skills", "todo", "clarify",
                 "image_gen", "tts")
LOCKED_TOOLSETS = ("web", "memory", "session_search", "skills", "todo")
# What a new profile takes over from the owner's: the model and where it runs.
MODEL_KEYS = ("model", "providers", "custom_providers")


class HermesError(Exception):
    """The hermes program is missing or refused; the text says why."""


def program() -> str:
    """The hermes program, or ""."""
    found = shutil.which("hermes")
    if found:
        return found
    guess = Path.home() / ".local" / "bin" / "hermes"
    return str(guess) if guess.is_file() and os.access(guess, os.X_OK) else ""


def _hermes(args, home: Path, timeout: float = 60) -> str:
    prog = program()
    if not prog:
        raise HermesError("The hermes program is not installed on this computer.")
    env = dict(os.environ, HERMES_HOME=str(home))
    try:
        done = subprocess.run([prog, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise HermesError(f"hermes did not answer: {e}")
    if done.returncode != 0:
        raise HermesError((done.stderr or done.stdout or "hermes failed").strip()[-300:])
    return done.stdout


def _get(profile: str, key: str, home: Path, raw: bool = False):
    """A config value of the profile ("default": the owner's), None when unset."""
    args = ([] if profile == "default" else ["-p", profile]) + ["config", "get", key, "--json"] + (
        ["--raw"] if raw else [])
    try:
        out = _hermes(args, home)
    except HermesError as e:
        if "not set" in str(e).lower():
            return None
        raise
    if "not set" in out.lower() and not out.strip().startswith(("[", "{", '"')):
        return None
    try:
        return json.loads(out.strip().splitlines()[-1] if out.strip() else "null")
    except ValueError:
        raise HermesError(f"hermes said something unexpected: {out.strip()[-200:]}")


def _set(profile: str, key: str, value, home: Path) -> None:
    _hermes(["-p", profile, "config", "set", "--force", key, json.dumps(value)], home)


def wide_tools(profile: str, home: Path = HERMES_HOME) -> list:
    """The tool sets with which the profile reaches beyond itself through the
    API; ["all"] when it has every tool (nothing set). Raises HermesError
    when it cannot be told."""
    toolsets = _get(profile, "platform_toolsets.api_server", home)
    if toolsets is None:
        return ["all"]
    if not isinstance(toolsets, list):
        raise HermesError("platform_toolsets.api_server is not a list.")
    return [t for t in toolsets if not (isinstance(t, str) and (t in SAFE_TOOLSETS or t.startswith("mcp-")))]


def lock(profile: str, home: Path = HERMES_HOME) -> list:
    """Leave the profile only tools that stay inside it (plus its MCP
    servers); returns what it may use now."""
    toolsets = _get(profile, "platform_toolsets.api_server", home)
    if isinstance(toolsets, list):
        keep = [t for t in toolsets if isinstance(t, str) and (t in SAFE_TOOLSETS or t.startswith("mcp-"))]
    else:
        servers = _get(profile, "mcp_servers", home) or {}
        keep = [f"mcp-{n}" for n in servers if isinstance(servers, dict)] + list(LOCKED_TOOLSETS)
    _set(profile, "platform_toolsets.api_server", keep, home)
    return keep


def create(name: str, home: Path = HERMES_HOME) -> None:
    """A new, locked profile with its own key and the owner's model: nothing
    else of the owner's (no memory, skills, MCP servers or keys)."""
    if not _NAME.match(name or "") or name == "default":
        raise HermesError("A profile name is lowercase letters, digits, - and _.")
    if (Path(home) / "profiles" / name).exists():
        raise HermesError(f"The profile {name} exists already.")
    _hermes(["profile", "create", name, "--no-alias"], home, timeout=180)
    for key in MODEL_KEYS:
        value = _get("default", key, home, raw=True)
        if value:
            _set(name, key, value, home)
    _set(name, "platform_toolsets.api_server", list(LOCKED_TOOLSETS), home)
    env = Path(home) / "profiles" / name / ".env"
    old = env.read_text(encoding="utf-8") if env.exists() else ""
    lines = [ln for ln in old.splitlines() if not ln.strip().startswith("API_SERVER_KEY=")]
    lines.append("API_SERVER_KEY=" + secrets.token_urlsafe(32))
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(env, 0o600)


def profiles(home: Path = HERMES_HOME) -> List[str]:
    """The named profiles (not "default", which is the workstation's own
    bot), those with a config and an API key, sorted."""
    root = Path(home) / "profiles"
    try:
        dirs = sorted(p for p in root.iterdir() if p.is_dir() and _NAME.match(p.name))
    except OSError:
        return []
    return [p.name for p in dirs if (p / "config.yaml").exists() and api_key(p.name, home)]


def api_key(profile: str, home: Path = HERMES_HOME) -> str:
    """The profile's API_SERVER_KEY from its .env, or ""."""
    try:
        text = (Path(home) / "profiles" / profile / ".env").read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("API_SERVER_KEY="):
            return line.split("=", 1)[1].strip().strip("\"'")
    return ""


def base_of(bot_url: str) -> str:
    """Hermes' own address from the workstation's bot address when that is
    a Hermes on this machine (…/v1), else the usual one."""
    p = urlparse((bot_url or "").strip())
    if p.scheme in ("http", "https") and p.hostname in ("127.0.0.1", "localhost", "::1"):
        path = p.path.rstrip("/")
        if path.endswith("/v1") and "/p/" not in path:
            return f"{p.scheme}://{p.netloc}{path[:-3]}".rstrip("/")
    return DEFAULT_BASE


def is_local(url: str) -> bool:
    """Whether the address is on this computer (so its profile is one here)."""
    return urlparse((url or "").strip()).hostname in ("127.0.0.1", "localhost", "::1")


def connection(profile: str, bot_url: str = "", home: Path = HERMES_HOME) -> Optional[dict]:
    """The people-store entry for a profile, or None when it has no key."""
    key = api_key(profile, home)
    if not key:
        return None
    return {"bot": "own", "url": f"{base_of(bot_url)}/p/{profile}/v1", "key": key, "model": "",
            "label": f"Hermes: {profile}"}


def suggest(person: str, names: List[str]) -> str:
    """The profile a person's name points at ("Anna Laptop", "anna" -> anna), or ""."""
    words = [w for w in re.split(r"[^a-z0-9_-]+", (person or "").lower()) if w]
    joined = "".join(words)
    for n in names:
        if n == joined or n in words:
            return n
    return ""


def profile_of(entry: dict) -> str:
    """The profile name an entry points at, or ""."""
    m = re.search(r"/p/([a-z0-9][a-z0-9_-]*)/v1$", (entry or {}).get("url", ""))
    return m.group(1) if m else ""
