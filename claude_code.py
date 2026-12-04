"""Claude Code on this computer as a second bot: "Ask Claude" in the circle.

Brepper starts the user's own, unchanged `claude` program for each turn
(headless: claude -p … --output-format stream-json) and shows its answer
like any bot's: the text as it comes, a line for each tool it calls, the
cards its tools return (cards.py). It runs with the user's own Claude login
(Pro / Max / Ultra): ANTHROPIC_API_KEY is left out of its environment, as
Claude Code would take the key over the subscription. Brepper never sees,
stores or passes on that login. (Anthropic: a third-party app may not offer
Claude.ai login or route requests through subscription credentials; it may
start the user's own, unmodified Claude Code. Distributed to others, ask
Anthropic first.)

Lean on purpose: the user's Claude Code brings every MCP server, plugin,
skill and memory it has (112,000 tokens of context for one sentence, seen
2026-11-24). Here it gets only Brepper's instructions, web search and
fetch, and the MCP servers in MCP_FILE (e.g. Yorik with a token of its
own), with their tools allowed: what they may change, they guard
themselves (Yorik: deletions wait for a yes, one at a time).

    ~/.config/dictate/claude-mcp.json   {"mcpServers": {"yorik": {"type": "http",
                                          "url": "http://127.0.0.1:8000/mcp",
                                          "headers": {"Authorization": "Bearer …"}}}}

With "use my own Claude setup" (claude_code_own_setup) it is the other way
round: Claude Code brings the connectors the user added at claude.ai (Gmail,
Calendar, Drive …), their own MCP servers, skills and settings, so "answer
this email" can draft the answer. Its built-in tools stay web search and
fetch plus Skill: nothing that changes files or runs commands on this PC. A
connector tool the user has not allowed yet is refused by Claude Code (no
one is there to ask, -p); the answer then carries a card that names it,
with "Allow once" (this conversation) and "Always allow" (kept in
claude_code_allowed_tools), and pressing one carries the conversation on.
What the user allowed in their own Claude Code settings counts too.

A follow-up resumes the same Claude Code session (--resume), tool results
and all; response_id is that session's id.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Iterator

import bot
import core
from i18n import tr

MCP_FILE = Path(os.path.expanduser("~/.config/dictate/claude-mcp.json"))
WORK_DIR = Path(os.path.expanduser("~/.cache/dictate/claude"))   # no project, so no CLAUDE.md of one
BUILTIN_TOOLS = ("WebSearch", "WebFetch")
OWN_TOOLS = BUILTIN_TOOLS + ("Skill",)    # with the user's own setup: their skills too
ALLOW_NOTE = ("When a tool is refused because it is not allowed yet, the user gets buttons under your answer "
              "to allow it: say in one short sentence that they can allow it with the buttons below, and do "
              "not send them to any settings.")
# Brepper's thinking levels as Claude Code's --effort; the circle's arcs
# give Claude Code's own (pie.CLAUDE_EFFORTS).
EFFORT = {"none": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}


def program() -> str:
    """The `claude` program, or "" when Claude Code is not installed."""
    found = shutil.which("claude")
    if found:
        return found
    # Where Claude Code's own installer puts it, in case PATH does not say so
    # yet (Brepper started before the install).
    for guess in ("~/.local/bin/claude", "~/.claude/local/claude"):
        path = os.path.expanduser(guess + (".exe" if sys.platform == "win32" else ""))
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return ""


API_HOST = "api.anthropic.com"


def reachable(timeout: float = 3.0) -> bool:
    """Whether Claude Code's service can be reached. Without network the
    program itself retries for minutes and says nothing, so the answer
    window would just wait. Behind a proxy the direct way may be closed
    while Claude Code's way is open: then it is not judged here."""
    if any(os.environ.get(k) for k in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")):
        return True
    import socket
    try:
        socket.create_connection((API_HOST, 443), timeout=timeout).close()
        return True
    except OSError:
        return False


def enabled(cfg) -> bool:
    return bool(cfg.get("claude_code_enabled")) and bool(program())


def own_setup(cfg) -> bool:
    """Claude Code with the user's own connectors, skills and settings."""
    return bool(cfg.get("claude_code_own_setup"))


def allowed_always(cfg) -> list:
    """The connector tools the user allowed for good (mcp__… names)."""
    names = cfg.get("claude_code_allowed_tools") or []
    return [n for n in names if isinstance(n, str) and n.startswith("mcp__")] if isinstance(names, list) else []


def tool_label(name: str) -> str:
    """mcp__claude_ai_Google_Drive__list_recent_files -> Google Drive: list recent files"""
    if not name.startswith("mcp__"):
        return name
    server, _, tool = name[len("mcp__"):].partition("__")
    server = server[len("claude_ai_"):] if server.startswith("claude_ai_") else server
    server = server.replace("_", " ").strip()
    tool = tool.replace("_", " ").strip()
    return f"{server}: {tool}" if tool else server


def permission_card(denials) -> dict:
    """The connector tools Claude Code refused for want of a yes, as a card
    with "Allow once" and "Always allow"; {} when there are none."""
    names = []
    for d in denials or []:
        name = d.get("tool_name") if isinstance(d, dict) else ""
        if isinstance(name, str) and name.startswith("mcp__") and name not in names:
            names.append(name)
    if not names:
        return {}
    go_on = tr("Allowed, go on.")
    return {"type": "confirm", "uid": "claude-allow-" + uuid.uuid4().hex,
            "title": tr("Claude would like to use"),
            "text": " · ".join(tool_label(n) for n in names),
            "actions": [{"label": tr("Allow once"), "say": go_on, "allow": names, "always": False},
                        {"label": tr("Always allow"), "say": go_on, "allow": names, "always": True}]}


def mcp_servers() -> dict:
    try:
        data = json.loads(MCP_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    return servers if isinstance(servers, dict) else {}


def _blocks(content) -> list:
    """A chat message's content as Anthropic content blocks (text, images)."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    out = []
    for p in content or []:
        if not isinstance(p, dict):
            continue
        if p.get("type") == "text":
            out.append({"type": "text", "text": p.get("text", "")})
        elif p.get("type") == "image_url":
            url = (p.get("image_url") or {}).get("url", "")
            head, _, data = url.partition(",")
            if head.startswith("data:") and ";base64" in head and data:
                out.append({"type": "image", "source": {"type": "base64", "data": data,
                                                         "media_type": head[5:].split(";")[0] or "image/jpeg"}})
    return out


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def command(cfg, system_file, effort: str = "", previous: str = "", model: str = "", allow_once=()) -> list:
    """The command line. The instructions and the MCP servers go as files:
    on Windows `claude` is often claude.cmd (npm), and cmd.exe cuts an
    argument at its first line break and mangles quotes."""
    args = [program(), "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages", "--no-chrome", "--system-prompt-file", str(system_file)]
    if own_setup(cfg):
        # The user's connectors, MCP servers, skills and settings; only the
        # built-in tools stay Brepper's choice.
        tools = OWN_TOOLS
        args += ["--setting-sources", "user", "--tools", ",".join(tools)]
    else:
        tools = BUILTIN_TOOLS
        args += ["--setting-sources", "", "--disable-slash-commands", "--tools", ",".join(tools),
                 "--strict-mcp-config"]
    servers = mcp_servers()
    if servers:
        args += ["--mcp-config", str(MCP_FILE)]
    allowed = list(tools) + [f"mcp__{name}" for name in servers]
    if own_setup(cfg):
        allowed += [n for n in allowed_always(cfg) + list(allow_once) if n not in allowed]
    args += ["--allowedTools", ",".join(allowed)]
    if EFFORT.get(effort):
        args += ["--effort", EFFORT[effort]]
    model = (model or cfg.get("claude_code_model") or "").strip()
    if model:
        args += ["--model", model]
    if previous:
        args += ["--resume", previous]
    return args


class ClaudeCodeClient:
    """Streams one turn from Claude Code, the way bot.BotClient does from a
    bot service: str pieces, bot.Progress, bot.Cards."""

    def __init__(self, cfg, reasoning: str = "", model: str = "", allow_once=()):
        self.cfg = cfg
        self.allow_once = list(allow_once)   # connector tools allowed for this conversation
        self.reasoning = reasoning
        self.model = model          # an alias (fable, opus, sonnet, haiku) or a full name; "" for the setting's
        self.response_id = ""
        self._proc = None
        self._cancelled = False

    def cancel(self) -> None:
        """Ends the running turn from another thread (the phone hung up): the
        program stops, the stream ends."""
        self._cancelled = True
        core.kill_tree(self._proc)

    def stream(self, messages, previous: str = "", timeout=None) -> Iterator:
        if not program():
            raise RuntimeError("Claude Code is not installed on this computer (the program claude).")
        system = "\n\n".join(_text_of(m.get("content")) for m in messages if m.get("role") == "system")
        system = (system + "\n\n" + bot.CARDS_NOTE).strip()
        if own_setup(self.cfg):
            system += "\n\n" + ALLOW_NOTE
        talk = [m for m in messages if m.get("role") != "system"]
        content = _blocks(talk[-1].get("content")) if talk else []
        if not previous and len(talk) > 1:
            # No session to carry on: the conversation so far as text first.
            earlier = "\n".join(f"{m['role']}: {_text_of(m.get('content'))}" for m in talk[:-1])
            content = [{"type": "text", "text": "The conversation so far:\n" + earlier}] + content
        line = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        fd, system_file = tempfile.mkstemp(prefix="system-", suffix=".txt", dir=WORK_DIR)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(system)
        errors = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")   # a full pipe would stall it
        try:
            proc = subprocess.Popen(command(self.cfg, system_file, self.reasoning, previous, self.model, self.allow_once), cwd=WORK_DIR, env=env,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                                    text=True, encoding="utf-8", errors="replace", creationflags=flags)
        except OSError:
            errors.close()
            os.unlink(system_file)
            raise
        self._proc = proc
        try:
            if self._cancelled:
                raise RuntimeError("Stopped.")
            proc.stdin.write(line)
            proc.stdin.close()
            yield from self._read(proc, errors)
        finally:
            core.kill_tree(proc)       # the window was closed: the turn goes with it
            proc.wait()
            errors.close()
            try:
                os.unlink(system_file)
            except OSError:
                pass

    def _read(self, proc, errors) -> Iterator:
        got_text, result = False, None
        for raw in proc.stdout:
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            kind = data.get("type")
            if kind == "stream_event":
                ev = data.get("event") or {}
                delta = ev.get("delta") or {}
                if ev.get("type") == "content_block_delta" and delta.get("type") == "text_delta" and delta.get("text"):
                    got_text = True
                    yield delta["text"]
            elif kind == "assistant":
                for block in (data.get("message") or {}).get("content") or []:
                    if block.get("type") == "tool_use":
                        step = bot.progress_of_call(block.get("name", ""), json.dumps(block.get("input") or {}))
                        if step is not None:
                            yield step
            elif kind == "user":
                for block in (data.get("message") or {}).get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        found = bot.cards_of(_text_of(block.get("content")))
                        if found:
                            yield bot.Cards(found)
            elif kind == "result":
                result = data
        if result is None:
            proc.wait()
            errors.seek(0)
            err = (errors.read() or "").strip()
            raise RuntimeError(err[-300:] or "Claude Code ended without an answer.")
        self.response_id = str(result.get("session_id") or "")
        if result.get("is_error"):
            raise RuntimeError(str(result.get("result") or "Claude Code reported an error.")[:300])
        if not got_text and result.get("result"):
            yield str(result["result"])
        card = permission_card(result.get("permission_denials")) if own_setup(self.cfg) else {}
        if card:
            yield bot.Cards([card])
        core.log.info("claude code answered in %s ms", result.get("duration_ms"))
