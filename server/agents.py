"""Claude Code and Pi on this workstation for the owner's phone: "Ask Claude"
and "Ask Pi" in the phone's ring.

The phone asks at /v1/responses (or /v1/chat/completions) as it asks the
bot, and names the agent in the body:

    brepper_backend        "bot" (the default), "claude" or "pi"
    brepper_allow          connector tools (mcp__… names) Claude may use in
                           this conversation: the card's "Allow once"
    brepper_allow_always   true: keep them in claude_code_allowed_tools,
                           like the desktop's "Always allow"

Every brepper_* field is taken out of the body before anything goes on, so
a bot service never sees them. "bot" goes to the person's bot as before
(relay in app.py). "claude" and "pi" start the user's own program here, the
way the desktop's "Ask Claude" / "Ask Pi" does (claude_code.py,
pi_agent.py), and stream the answer back in the format bot.py reads: text,
a line per tool call, the cards the tools return, and the session id that
carries a follow-up on (previous_response_id).

Claude and Pi run with the owner's accounts, connectors and files. Only the
devices the owner marked as theirs (people.py: bot "workstation") reach
them; anyone else gets 403, with no fallback to anything. The paths,
programs and models are the workstation's; a model in the body is ignored.
The log names who asked which agent, never the question or the answer.
"""
import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from fastapi import HTTPException

import core
from i18n import tr

BOT, CLAUDE, PI = "bot", "claude", "pi"
BACKENDS = (BOT, CLAUDE, PI)
LABELS = {CLAUDE: "Claude", PI: "Pi"}
MAX_RUNS = 2            # Claude / Pi runs at once; each one is a program with its own context
BUSY_RETRY_AFTER = "5"


# --- what the phone may ask -------------------------------------------------------------

def bot_label(conn: dict, entry: dict) -> str:
    """The bot's name for the ring: "Hermes" for a Hermes (a profile's
    address, or Hermes' own port), else "Bot". The desktop's circle says
    "Ask your bot" and names no profile, so there is nothing finer to take."""
    import hermes_profiles
    from urllib.parse import urlparse
    url = (conn or {}).get("url", "")
    if hermes_profiles.profile_of(conn or {}) or (entry or {}).get("label", "").startswith("Hermes"):
        return "Hermes"
    try:
        if urlparse(url).port == 8642:
            return "Hermes"
    except ValueError:
        pass
    return "Bot"


def owner_device(name: str, people) -> bool:
    """Whether name is one of the owner's devices (chosen as "mine" when set up)."""
    from server.people import BOT_WORKSTATION
    return people.get(name)["bot"] == BOT_WORKSTATION


def bots_for(name: str, cfg, people) -> list:
    """The agents this person may ask, in the order of the phone's ring:
    their bot, then Claude and Pi for the owner's devices only."""
    import claude_code
    import pi_agent
    out = []
    conn = people.bot_for(name, cfg)
    if conn is not None:
        out.append({"id": BOT, "label": bot_label(conn, people.get(name))})
    if owner_device(name, people):
        if claude_code.enabled(cfg):
            out.append({"id": CLAUDE, "label": LABELS[CLAUDE]})
        if pi_agent.enabled(cfg):
            out.append({"id": PI, "label": LABELS[PI]})
    return out


def take_fields(body: dict):
    """(backend, allow, always) from the body; every brepper_* field leaves it."""
    backend = body.get("brepper_backend", BOT)
    allow = body.get("brepper_allow")
    always = body.get("brepper_allow_always")
    for key in [k for k in body if isinstance(k, str) and k.startswith("brepper_")]:
        del body[key]
    if backend in (None, ""):
        backend = BOT
    if backend not in BACKENDS:
        raise HTTPException(400, "brepper_backend must be one of bot, claude, pi")
    names = [n for n in allow if isinstance(n, str) and n.startswith("mcp__")] if isinstance(allow, list) else []
    return backend, list(dict.fromkeys(names)), always is True


def check(backend: str, name: str, cfg, people) -> None:
    """Raises unless name may ask this agent now: 403 for anyone but the
    owner's devices (asked first, so nobody else learns whether it is set
    up), 404 while it is switched off or not installed."""
    import claude_code
    import pi_agent
    if not owner_device(name, people):
        core.log.warning("%s: asked %s, refused (not one of the owner's devices)", name, backend)
        raise HTTPException(403, tr("Claude and Pi on this PC are only for the owner's devices."))
    module = claude_code if backend == CLAUDE else pi_agent
    agent = LABELS[backend]
    if not module.program():
        raise HTTPException(404, tr("{agent} is not installed on this PC.", agent=agent))
    if not module.enabled(cfg):
        raise HTTPException(404, tr("{agent} is switched off on this PC. Switch it on in Brepper: Settings → Bot.",
                                    agent=agent))


def allow_always(cfg, names: list) -> None:
    """The card's "Always allow", as the desktop keeps it (gui._allow_claude_tools)."""
    import claude_code
    if not names:
        return
    cfg["claude_code_allowed_tools"] = list(dict.fromkeys(claude_code.allowed_always(cfg) + names))
    core.save_config(cfg)


# --- the question as chat messages ------------------------------------------------------

def _parts(content, assistant: bool) -> list:
    """Responses content (a string or input_text / output_text / input_image
    parts) as chat content parts."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    out = []
    for p in content if isinstance(content, list) else []:
        if not isinstance(p, dict):
            continue
        kind = p.get("type")
        if kind in ("input_text", "output_text", "text"):
            out.append({"type": "text", "text": str(p.get("text") or "")})
        elif kind == "input_image" and not assistant:
            url = p.get("image_url")
            url = url.get("url", "") if isinstance(url, dict) else url
            if isinstance(url, str) and url.startswith("data:image/"):
                out.append({"type": "image_url", "image_url": {"url": url}})
    return out


def _plain(parts: list):
    """Text-only content as a string, the way the clients read it best."""
    if all(p["type"] == "text" for p in parts):
        return "".join(p["text"] for p in parts)
    return parts


def from_responses(body: dict):
    """(messages, previous) from a /v1/responses body."""
    messages = []
    instructions = body.get("instructions")
    if isinstance(instructions, str) and instructions.strip():
        messages.append({"role": "system", "content": instructions})
    items = body.get("input")
    if isinstance(items, str):
        items = [{"role": "user", "content": items}]
    if not isinstance(items, list):
        raise HTTPException(400, "input must be a list of messages")
    for item in items:
        if not isinstance(item, dict) or item.get("type", "message") != "message":
            continue
        role = item.get("role")
        if role in ("system", "developer"):
            text = "".join(p["text"] for p in _parts(item.get("content"), False) if p["type"] == "text")
            if text.strip():
                messages.append({"role": "system", "content": text})
            continue
        if role not in ("user", "assistant"):
            continue
        parts = _parts(item.get("content"), role == "assistant")
        if parts:
            messages.append({"role": role, "content": _plain(parts)})
    if not any(m["role"] == "user" for m in messages):
        raise HTTPException(400, "the question is missing")
    previous = body.get("previous_response_id")
    return messages, previous.strip() if isinstance(previous, str) else ""


def from_chat(body: dict) -> list:
    """The messages of a /v1/chat/completions body, checked."""
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise HTTPException(400, "messages are missing")
    out = []
    for m in messages:
        if not isinstance(m, dict) or m.get("role") not in ("system", "user", "assistant"):
            continue
        content = m.get("content")
        if isinstance(content, list):
            content = [p for p in content if isinstance(p, dict) and (
                p.get("type") == "text" or (p.get("type") == "image_url" and m["role"] == "user"))]
        elif not isinstance(content, str):
            continue
        out.append({"role": m["role"], "content": content})
    if not any(m["role"] == "user" for m in out):
        raise HTTPException(400, "the question is missing")
    return out


# --- running a turn ---------------------------------------------------------------------

class _End:
    def __init__(self, response_id: str):
        self.response_id = response_id


class _Failed:
    def __init__(self, message: str):
        self.message = message


def failure_text(backend: str, e: Exception) -> str:
    """One short sentence for the phone: the program's own words, or what failed."""
    if isinstance(e, RuntimeError) and str(e).strip():
        return str(e).strip()[:300]
    return tr("{agent} could not be started on this PC.", agent=LABELS.get(backend, backend))


def _pump(backend, client, messages, previous, put, stop, release):
    """In a worker thread: one turn of the program, item by item into put.
    The program ends with the stream (the clients' finally), also when the
    phone hung up (stop)."""
    gen = None
    try:
        gen = client.stream(messages, previous=previous)
        for item in gen:
            if stop.is_set():
                break
            put(item)
        else:
            put(_End(str(getattr(client, "response_id", "") or "")))
    except Exception as e:
        core.log.warning("%s failed: %s", backend, type(e).__name__)
        if not stop.is_set():
            put(_Failed(failure_text(backend, e)))
    finally:
        if gen is not None:
            try:
                gen.close()
            except Exception:
                pass
        release()


class Run:
    """One turn of Claude or Pi for one request. The program starts at once
    in a worker thread; items() hands its pieces to the response. When the
    phone hangs up, the response stops reading and the program is stopped
    (cancel); a response that never started reading stops it too (__del__)."""

    def __init__(self, backend, client, messages, previous, executor, release, name=""):
        self.backend, self.client, self.name = backend, client, name
        self.queue: asyncio.Queue = asyncio.Queue()
        self.stop = threading.Event()
        loop = asyncio.get_running_loop()

        def put(item, queue=self.queue):
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:
                pass                       # the server is shutting down
        # The worker holds no reference to the Run: dropped unread, it is collected (and stops the program).
        executor.submit(_pump, backend, client, messages, previous, put, self.stop, release)

    def cancel(self) -> None:
        if self.stop.is_set():
            return
        self.stop.set()
        cancel = getattr(self.client, "cancel", None)
        if cancel is not None:
            # Off the event loop: ending a process tree may take a moment on Windows.
            threading.Thread(target=cancel, name="agent-cancel", daemon=True).start()

    def __del__(self):
        try:
            self.cancel()
        except Exception:
            pass

    async def items(self):
        finished = False
        try:
            while True:
                item = await self.queue.get()
                yield item
                if isinstance(item, (_End, _Failed)):
                    finished = True
                    return
        finally:
            if finished:
                self.stop.set()            # the program has ended by itself
            else:
                core.log.info("%s: stopped %s (hung up)", self.name, self.backend)
                self.cancel()


class Runner:
    """At most MAX_RUNS turns of Claude / Pi at once; beyond that 503."""

    def __init__(self, cfg, max_runs: int = MAX_RUNS):
        self.cfg = cfg
        self.max_runs = max_runs
        self._slots = threading.BoundedSemaphore(max_runs)
        self._executor = ThreadPoolExecutor(max_workers=max_runs, thread_name_prefix="agent")

    def client(self, backend: str, allow: list):
        """The program's client with the workstation's choices: its thinking
        time (Settings → Bot), its model (never the body's)."""
        import claude_code
        import pi_agent
        if backend == CLAUDE:
            return claude_code.ClaudeCodeClient(self.cfg, reasoning=self.cfg.get("claude_code_effort", ""),
                                                model="", allow_once=allow)
        return pi_agent.PiClient(self.cfg, reasoning=self.cfg.get("pi_thinking", ""), model="")

    def start(self, backend: str, name: str, messages: list, previous: str, allow: list,
              always: bool) -> Run:
        if not self._slots.acquire(blocking=False):
            raise HTTPException(503, tr("{agent} is busy right now, try again in a moment.", agent=LABELS[backend]),
                                headers={"Retry-After": BUSY_RETRY_AFTER})
        try:
            if backend == CLAUDE and always:
                allow_always(self.cfg, allow)
            client = self.client(backend, allow if backend == CLAUDE else [])
            run = Run(backend, client, messages, previous, self._executor, self._slots.release, name)
        except BaseException:
            self._slots.release()
            raise
        core.log.info("%s: asks %s", name, backend)
        return run

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


# --- the answer as a stream -------------------------------------------------------------

def _sse(data: dict, event: str = "") -> bytes:
    head = f"event: {event}\n" if event else ""
    return (head + "data: " + json.dumps(data, ensure_ascii=False) + "\n\n").encode("utf-8")


async def responses_events(run: Run):
    """The OpenAI Responses stream bot.py and the phone read: text deltas, a
    tool call per step (shown as a progress line), the tools' cards as a
    function_call_output, the session id at the end."""
    import bot
    yield _sse({"type": "response.created", "response": {"id": ""}})
    n = 0
    async for item in run.items():
        if isinstance(item, str):
            if item:
                yield _sse({"type": "response.output_text.delta", "delta": item})
        elif isinstance(item, bot.Progress):
            n += 1
            # bot.py (progress_of_call) and the phone show a function_call's name as the line.
            yield _sse({"type": "response.output_item.added",
                        "item": {"type": "function_call", "call_id": f"brepper-{n}", "name": item.text,
                                 "arguments": ""}})
        elif isinstance(item, bot.Cards):
            n += 1
            yield _sse({"type": "response.output_item.done",
                        "item": {"type": "function_call_output", "call_id": f"brepper-{n}",
                                 "output": json.dumps({"cards": list(item)}, ensure_ascii=False)}})
        elif isinstance(item, _End):
            yield _sse({"type": "response.completed", "response": {"id": item.response_id, "status": "completed"}})
        elif isinstance(item, _Failed):
            yield _sse({"type": "response.failed", "response": {"status": "failed",
                                                                "error": {"message": item.message}}})


async def chat_events(run: Run):
    """The OpenAI chat stream: text, and the steps as Hermes' progress events
    (bot.py and the phone read those there); no cards on this way."""
    import bot
    created = int(time.time())

    def chunk(delta: dict, finish: Optional[str] = None) -> bytes:
        return _sse({"id": "brepper-" + run.backend, "object": "chat.completion.chunk", "created": created,
                     "model": run.backend, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})
    yield chunk({"role": "assistant"})
    async for item in run.items():
        if isinstance(item, str):
            if item:
                yield chunk({"content": item})
        elif isinstance(item, bot.Progress):
            yield _sse({"status": "running", "label": item.text}, event="hermes.tool.progress")
        elif isinstance(item, _End):
            yield chunk({}, "stop")
            yield b"data: [DONE]\n\n"
        elif isinstance(item, _Failed):
            yield _sse({"error": {"message": item.message}})
            yield b"data: [DONE]\n\n"


async def chat_whole(run: Run) -> dict:
    """A chat answer in one piece, for a client that asked without stream."""
    text, failure = [], ""
    async for item in run.items():
        if isinstance(item, str):
            text.append(item)
        elif isinstance(item, _Failed):
            failure = item.message
    if failure and not text:
        raise HTTPException(502, failure)
    return {"object": "chat.completion", "model": run.backend,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "".join(text)},
                         "finish_reason": "stop"}]}
