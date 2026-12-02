"""Pi (pi.dev) on this computer as a bot: "Ask Pi" in the circle.

Brepper starts the user's own `pi` program for each turn in RPC mode
(pi --mode rpc …): the question and the picture of the window go in as one
JSON record on stdin, the answer streams out as JSON events. Pi runs with
whatever model the user set up for it (a subscription, an API key, a model
on this computer: ~/.pi/agent/models.json); Brepper never sees a key.

Lean by default: Brepper's instructions and no tools, no extensions, skills,
MCP servers or AGENTS.md. With "use my own Pi setup" (pi_own_setup) Pi
brings the user's extensions, skills and MCP servers, so "answer this
email" can use their mail; its built-in tools (read, bash, edit, write …)
stay off, as nothing should change files or run commands on this PC. Pi
asks for no permission before a tool: what a tool may change, the tool
guards itself.

The conversation is a Pi session of Brepper's choosing (--session-id, a new
UUID per window; response_id carries it), kept in WORK_DIR: a follow-up
carries it on, and "Continue in terminal" opens it there (pi --session).
"""
from __future__ import annotations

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

WORK_DIR = Path(os.path.expanduser("~/.cache/dictate/pi"))   # Pi keeps sessions per folder
# Brepper's thinking levels as Pi's --thinking.
THINKING = {"none": "off", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}
LEAN = ["--no-tools", "--no-extensions", "--no-skills", "--no-mcp", "--no-prompt-templates"]


def program() -> str:
    """The `pi` program, or "" when Pi is not installed."""
    found = shutil.which("pi")
    if found:
        return found
    guesses = ["~/.local/bin/pi", "~/.npm-global/bin/pi"]
    if sys.platform == "win32":
        guesses = [os.path.join(os.environ.get("APPDATA", ""), "npm", "pi.cmd")]
    for guess in guesses:
        path = os.path.expanduser(guess)
        if os.path.isfile(path) and (sys.platform == "win32" or os.access(path, os.X_OK)):
            return path
    return ""


def enabled(cfg) -> bool:
    return bool(cfg.get("pi_enabled")) and bool(program())


def own_setup(cfg) -> bool:
    """Pi with the user's own extensions, skills and MCP servers."""
    return bool(cfg.get("pi_own_setup"))


def command(cfg, system_file, session: str, thinking: str = "", model: str = "") -> list:
    """The command line. The instructions go as a file: on Windows `pi` is
    pi.cmd (npm), and cmd.exe cuts an argument at its first line break."""
    args = [program(), "--mode", "rpc", "--session-id", session, "--no-context-files",
            "--append-system-prompt", str(system_file)]
    args += ["--no-builtin-tools"] if own_setup(cfg) else LEAN
    if THINKING.get(thinking):
        args += ["--thinking", THINKING[thinking]]
    model = (model or cfg.get("pi_model") or "").strip()
    if model:
        args += ["--model", model]
    return args


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def _images(content) -> list:
    """The pictures of a chat message as Pi's ImageContent."""
    out = []
    for p in content if isinstance(content, list) else []:
        if isinstance(p, dict) and p.get("type") == "image_url":
            head, _, data = ((p.get("image_url") or {}).get("url", "")).partition(",")
            if head.startswith("data:") and ";base64" in head and data:
                out.append({"type": "image", "data": data, "mimeType": head[5:].split(";")[0] or "image/jpeg"})
    return out


class PiClient:
    """Streams one turn from Pi, the way bot.BotClient does from a bot
    service: str pieces, bot.Progress, bot.Cards."""

    def __init__(self, cfg, reasoning: str = "", model: str = ""):
        self.cfg = cfg
        self.reasoning = reasoning
        self.model = model
        self.response_id = ""          # the Pi session of the conversation
        self._proc = None
        self._cancelled = False

    def cancel(self) -> None:
        """Ends the running turn from another thread (the phone hung up): the
        program stops, the stream ends."""
        self._cancelled = True
        core.kill_tree(self._proc)

    def stream(self, messages, previous: str = "", timeout=None) -> Iterator:
        if not program():
            raise RuntimeError("Pi is not installed on this computer (the program pi).")
        system = "\n\n".join(_text_of(m.get("content")) for m in messages if m.get("role") == "system")
        system = (system + "\n\n" + bot.CARDS_NOTE).strip()
        talk = [m for m in messages if m.get("role") != "system"]
        last = talk[-1].get("content") if talk else ""
        text = _text_of(last)
        if not previous and len(talk) > 1:
            # No session to carry on: the conversation so far as text first.
            earlier = "\n".join(f"{m['role']}: {_text_of(m.get('content'))}" for m in talk[:-1])
            text = "The conversation so far:\n" + earlier + "\n\n" + text
        session = previous or str(uuid.uuid4())
        record = {"id": "brepper", "type": "prompt", "message": text}
        if _images(last):
            record["images"] = _images(last)
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        fd, system_file = tempfile.mkstemp(prefix="system-", suffix=".txt", dir=WORK_DIR)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(system)
        errors = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")   # a full pipe would stall it
        try:
            proc = subprocess.Popen(command(self.cfg, system_file, session, self.reasoning, self.model),
                                    cwd=WORK_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                                    text=True, encoding="utf-8", errors="replace", creationflags=flags)
        except OSError:
            errors.close()
            os.unlink(system_file)
            raise
        self._proc = proc
        try:
            if self._cancelled:
                raise RuntimeError("Stopped.")
            proc.stdin.write(json.dumps(record) + "\n")
            proc.stdin.flush()
            yield from self._read(proc, errors)
            self.response_id = session
        finally:
            try:
                proc.stdin.close()     # Pi ends with its input
            except OSError:
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                core.kill_tree(proc)   # the window was closed: the turn goes with it
                proc.wait()
            errors.close()
            try:
                os.unlink(system_file)
            except OSError:
                pass

    def _read(self, proc, errors) -> Iterator:
        got_text, settled, failure = False, False, ""
        for raw in proc.stdout:
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            kind = data.get("type")
            if kind == "response" and data.get("success") is False:
                failure = str(data.get("error") or "Pi refused the question.")
                break
            if kind == "message_update":
                ev = data.get("assistantMessageEvent") or {}
                if ev.get("type") == "text_delta" and ev.get("delta"):
                    got_text = True
                    yield ev["delta"]
            elif kind == "message_end":
                msg = data.get("message") or {}
                if msg.get("role") == "assistant":
                    if msg.get("stopReason") == "error":
                        failure = str(msg.get("errorMessage") or "Pi reported an error.")
                    elif not got_text and _text_of(msg.get("content")):
                        got_text = True
                        yield _text_of(msg.get("content"))
            elif kind == "tool_execution_start":
                step = bot.progress_of_call(str(data.get("toolName") or ""), json.dumps(data.get("args") or {}))
                if step is not None:
                    yield step
            elif kind == "tool_execution_end":
                found = bot.cards_of(_text_of((data.get("result") or {}).get("content")))
                if found:
                    yield bot.Cards(found)
            elif kind == "auto_retry_end" and data.get("success") is False:
                failure = str(data.get("finalError") or failure)
            elif kind == "agent_settled":
                settled = True
                break
        if failure and not got_text:
            raise RuntimeError(failure[:300])
        if not settled and not got_text:
            proc.stdin.close()
            proc.wait()
            errors.seek(0)
            err = (errors.read() or "").strip()
            raise RuntimeError(err[-300:] or "Pi ended without an answer.")
        core.log.info("pi answered")
