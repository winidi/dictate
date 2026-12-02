"""The HTTP API (FastAPI).

POST /v1/audio/transcriptions   OpenAI transcription API: multipart with
                                `file`; `response_format` text (default) or
                                json / verbose_json. Dictate extras as form
                                fields: `polish` (1/0, default: the server's
                                setting), `mode` (a pie-menu mode name or free
                                instructions), `app`, `title` (the window the
                                text goes into, for the per-window notes),
                                `notes` (the client's own notes for that app,
                                treated like a window rule), `selection` (edit
                                mode: the recording is an instruction applied
                                to this text, the answer replaces it),
                                `language` (one of /api/modes "languages"),
                                `context_before` / `context_after` (the text
                                already in the field before and after the
                                cursor; the answer is only the new text, with
                                no leading space; it starts with a line break
                                when the dictation began with "neuer Absatz").
                                `store` ("1"): keep this dictation in this PC's
                                history; only counts while the PC asks for it
                                (`store_dictations` "ask" for this token) and
                                the person agreed on their device. `client`
                                ("phone", default, or "desktop") sets the
                                line's source. Every answer carries
                                `X-Brepper-Store: off|ask`, the token's
                                current store_dictations.
GET  /api/privacy               what this PC sees of the caller: usage numbers
POST /api/privacy               (always; per person or only as totals), whether
                                it asks to keep their dictations, whether their
                                bot keeps the conversations. POST {"consent":
                                true|false} reports the person's answer.
GET  /api/tokens                200 with the caller's name when the token is
                                valid (what the desktop's "Test API key" calls),
                                and `bots` as in /api/modes.
POST /llm/v1/chat/completions   the workstation's language model for written
GET  /llm/v1/models             text, OpenAI-compatible (not streamed): another
                                PC set to "written text via the workstation"
                                uses it as its model server, with its token as
                                the key. 404 while written text is off here.
POST /v1/chat/completions       the workstation's bot ("Ask your bot"), passed
POST /v1/responses              through as it streams, events included: another
                                PC uses the workstation as its bot. 404 without
                                a bot set up here. With `brepper_backend`
                                "claude" or "pi" in the body: Claude Code or Pi
                                on this PC, for the owner's devices only
                                (server/agents.py; /api/modes "bots" says which).
GET  /health                    no auth; model, pool, queue and polish state.

Under load: every transcription runs in a worker thread (reading the audio,
waiting for a recognizer, the language model), so /health and /api/* keep
answering. At most `capacity` requests are inside at once (the recognizers
plus a bounded queue); beyond that the answer is 503 with a Retry-After. One
token may have `per_token` requests inside at once; more get 429 with a
Retry-After. Written text waits for one of the model's slots only as long as
the polish timeout leaves room for the answer; when no slot frees up in time,
or the model fails or is too slow, the raw text goes out ("polish_skipped" in
the JSON).
"""
import asyncio
import functools
import math
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

import core
import history
from server import agents
from server import usage as usage_mod
from server.pool import RecognizerPool, decode_audio, process_rss_mb
from server.people import PeopleStore
from server.tokens import STORE_ASK, TokenStore
from server.usage import Usage

MAX_UPLOAD_BYTES = 64 * 1024 * 1024   # 30 minutes of 16 kHz WAV, more than any dictation
CONTEXT_BEFORE_MAX = 1500   # the end of the text before the cursor that is used
CONTEXT_AFTER_MAX = 300     # the start of the text after it
PER_TOKEN = 2               # requests one token may have inside at once (a retry next to a slow one)
QUEUE_PER_RECOGNIZER = 4    # waiting places per recognizer ...
MIN_QUEUE = 8               # ... and at least this many
DEFAULT_POLISH_SLOTS = 2    # inside the desktop app; `python -m server serve` sets polish_parallel
POLISH_TIMEOUT = 8.0        # as polish.DEFAULT_TIMEOUT: after that the raw text goes out


def default_queue(recognizers: int) -> int:
    return max(MIN_QUEUE, QUEUE_PER_RECOGNIZER * recognizers)


def hang_up(r) -> None:
    """Ends a streamed requests answer at once, also while another thread
    waits in it for the next piece: shutting the socket down wakes that
    thread (closing alone does not, on Linux), closing it makes the other
    side's next write fail."""
    raw = getattr(r, "raw", None)
    conn = getattr(raw, "connection", None) or getattr(raw, "_connection", None)
    sock = getattr(conn, "sock", None)
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    r.close()


class Admission:
    """Counts the transcription requests inside the server (decoding or
    waiting), overall and per token, and turns away what does not fit."""

    def __init__(self, capacity: int, per_token: int):
        self.capacity = max(1, capacity)
        self.per_token = max(1, per_token)
        self._lock = threading.Lock()
        self.active = 0
        self._by_key = {}
        self.accepted = 0
        self.rejected_busy = 0
        self.rejected_per_token = 0

    def enter(self, key: str) -> str:
        """Empty when the request may come in, else "busy" or "per_token"."""
        with self._lock:
            if self._by_key.get(key, 0) >= self.per_token:
                self.rejected_per_token += 1
                return "per_token"
            if self.active >= self.capacity:
                self.rejected_busy += 1
                return "busy"
            self.active += 1
            self._by_key[key] = self._by_key.get(key, 0) + 1
            self.accepted += 1
            return ""

    def leave(self, key: str) -> None:
        with self._lock:
            self.active -= 1
            n = self._by_key.get(key, 0) - 1
            if n > 0:
                self._by_key[key] = n
            else:
                self._by_key.pop(key, None)

    def status(self) -> dict:
        with self._lock:
            return {"inside": self.active, "capacity": self.capacity, "per_token_limit": self.per_token,
                    "accepted": self.accepted, "rejected_busy": self.rejected_busy,
                    "rejected_per_token": self.rejected_per_token}


class PolishBusy(Exception):
    pass


class PolishGate:
    """At most `slots` requests at the language model at once (llama-server
    batches that many); the others wait, but only as long as the polish
    timeout still leaves time for the answer."""

    def __init__(self, slots: int):
        self.slots = max(1, slots)
        self._sem = threading.BoundedSemaphore(self.slots)
        self._lock = threading.Lock()
        self.busy = 0
        self.waiting = 0
        self.done = 0
        self.skipped_busy = 0
        self.failed = 0
        self.avg_s = None

    def run(self, call, timeout: float):
        """call(seconds_left) under a slot. Raises PolishBusy when no slot frees
        up in time; whatever call raises otherwise."""
        t0 = time.monotonic()
        deadline = t0 + timeout
        need = max(1.0, 1.5 * (self.avg_s or 1.0))   # what an answer usually takes, and some
        with self._lock:
            self.waiting += 1
        try:
            got = self._sem.acquire(timeout=max(0.0, deadline - need - t0))
        finally:
            with self._lock:
                self.waiting -= 1
        if not got:
            with self._lock:
                self.skipped_busy += 1
            raise PolishBusy("all polish slots are busy")
        with self._lock:
            self.busy += 1
        try:
            t1 = time.monotonic()
            out = call(max(1.0, deadline - t1))
            took = time.monotonic() - t1
            with self._lock:
                self.done += 1
                self.avg_s = took if self.avg_s is None else 0.8 * self.avg_s + 0.2 * took
            return out
        except Exception:
            with self._lock:
                self.failed += 1
            raise
        finally:
            with self._lock:
                self.busy -= 1
            self._sem.release()

    def status(self) -> dict:
        with self._lock:
            return {"total": self.slots, "busy": self.busy, "waiting": self.waiting, "done": self.done,
                    "skipped_busy": self.skipped_busy, "failed": self.failed,
                    "avg_s": round(self.avg_s, 3) if self.avg_s is not None else None}


def server_modes(cfg) -> list:
    """The pie-menu modes this server offers: the configured ones, or the examples
    under the names the desktop shows (in the PC's language), so the phone's
    ring reads like the PC's."""
    modes = cfg.get("polish_modes")
    if modes is None:
        try:
            import pie                 # pulls in PyQt6; absent on a bare server
            modes = pie.modes_for(cfg)
        except Exception:
            modes = []
    return [m for m in modes if (m.get("name") or "").strip()]


def resolve_mode(cfg, mode: str) -> str:
    """A pie-menu mode name ("Email") becomes its instructions; anything else
    is taken as instructions itself. The examples also answer to their English
    names, which a phone may still hold from an earlier start."""
    mode = (mode or "").strip()
    if not mode:
        return ""
    candidates = list(server_modes(cfg))
    if cfg.get("polish_modes") is None:
        try:
            import pie
            candidates += pie.DEFAULT_MODES
        except Exception:
            pass
    for m in candidates:
        if (m.get("name") or "").strip().lower() == mode.lower():
            text = m.get("instructions") or ""
            try:
                import pie             # an example saved in an earlier wording gets today's
                text = pie.current_instructions(text)
            except Exception:
                pass
            return text
    return mode


def server_languages(cfg) -> list:
    """Languages the recognizer understands (S.4). Parakeet-primeline is German;
    a multilingual model is announced through cfg["server_languages"]."""
    langs = cfg.get("server_languages") or ["de"]
    return [str(x).lower() for x in langs if str(x).strip()]


def create_app(cfg, tokens: TokenStore, pool: RecognizerPool, usage: Optional[Usage] = None,
               instance: str = "", queue: Optional[int] = None, per_token: Optional[int] = None,
               polish_slots: Optional[int] = None, people: Optional[PeopleStore] = None,
               history_path=None) -> FastAPI:
    """instance: an id /health repeats, so the desktop app can tell its own
    server from another program behind the same name and port.
    queue: requests that may wait beyond the recognizers (default 4 per
    recognizer, at least 8; cfg "server_queue"). per_token: requests one token
    may have inside at once (cfg "server_per_token", default 2). polish_slots:
    requests at the language model at once (cfg "polish_parallel", else 2).
    history_path: where dictations a device agreed to have kept go (default
    the desktop's history.jsonl)."""
    people = people if people is not None else PeopleStore()
    app = FastAPI(title="Dictate server", docs_url=None, redoc_url=None)
    usage = usage if usage is not None else Usage()
    if queue is None:
        queue = int(cfg.get("server_queue") or default_queue(pool.capacity))
    if per_token is None:
        per_token = int(cfg.get("server_per_token") or PER_TOKEN)
    if polish_slots is None:
        polish_slots = int(cfg.get("polish_parallel") or DEFAULT_POLISH_SLOTS)
    admission = Admission(pool.capacity + queue, per_token)
    polish_gate = PolishGate(polish_slots)
    # One thread per admitted request: the heavy work never runs on the event
    # loop, and nothing that was let in waits for a thread.
    executor = ThreadPoolExecutor(max_workers=admission.capacity, thread_name_prefix="dictate-work")
    runner = agents.Runner(cfg)             # Claude / Pi for the owner's phone
    app.state.admission, app.state.polish_gate, app.state.agents = admission, polish_gate, runner

    def shutdown():
        executor.shutdown(wait=False, cancel_futures=True)
        runner.shutdown()
    app.state.shutdown = shutdown

    def retry_after(ahead: Optional[int] = None) -> str:
        """Seconds until a retry has a fair chance, from the queue and the decode time."""
        return str(int(min(30, max(1, math.ceil(pool.expected_wait_s(ahead))))))

    def polish_module():
        """The polish module while written text is on. Asked per request: inside
        the desktop app cfg is the live settings, which the person may change."""
        if not cfg.get("polish_enabled"):
            return None
        import polish
        return polish

    def bearer(request: Request) -> str:
        auth = request.headers.get("authorization", "")
        return auth[7:].strip() if auth.lower().startswith("bearer ") else ""

    def caller(request: Request) -> str:
        token = bearer(request)
        name = tokens.lookup(token)
        if name is None:
            raise HTTPException(401, "invalid or missing token")
        try:
            tokens.touch(token)     # the desktop's assistant waits for this
        except Exception:
            core.log.exception("could not note the token's use")
        return name

    @app.get("/health")
    async def health():
        # async on purpose: answered on the event loop, never behind a worker thread.
        pool_status = pool.status()
        body = {"status": "ok", "pool": pool_status,
                "queue": dict(admission.status(), length=pool_status.get("queued", 0)),
                "polish": bool(cfg.get("polish_enabled")),
                "polish_slots": polish_gate.status(),
                "tokens": len(tokens)}
        rss = process_rss_mb()
        if rss is not None:
            body["rss_mb"] = rss
        if instance:
            body["instance"] = instance
        return body

    @app.get("/api/tokens")
    def api_tokens(name: str = Depends(caller)):
        # bots here too, for phone app versions that only ask /api/tokens.
        return {"tokens": [{"name": name}], "bots": agents.bots_for(name, cfg, people)}

    @app.get("/api/modes")
    def api_modes(name: str = Depends(caller)):
        """The pie-menu modes this server knows, so the phone app offers the
        same ring as the desktop, plus whether written text is available."""
        return {"polish": bool(cfg.get("polish_enabled")),
                "modes": [{"name": m.get("name", ""), "instructions": m.get("instructions", "")}
                          for m in server_modes(cfg)],
                # S.4: what the client may send as `language`, and the models behind it.
                "languages": server_languages(cfg),
                "models": [str(m) for m in (cfg.get("server_models") or ["parakeet"])],
                # S.2: the client may send `selection` for edit mode.
                "edit": bool(cfg.get("polish_enabled")),
                # The client may send `context_before` / `context_after`.
                "context": True,
                # Other PCs may use this workstation's bot and model (/v1, /llm/v1):
                # the bot this person gets (server/people.py).
                "bot": people.bot_for(name, cfg) is not None,
                # Whom the phone may ask, in the order of its ring: the bot, and
                # Claude / Pi on this PC for the owner's devices (server/agents.py).
                "bots": agents.bots_for(name, cfg, people)}

    # --- what this PC sees of the caller (C3) ---------------------------------------------

    def privacy(name: str, token: str) -> dict:
        store = tokens.store_dictations(token)
        if store == STORE_ASK:
            tokens.note_store(token, told=True)
        return {"usage_visible": True, "usage_per_person": usage_mod.per_person(cfg),
                "store_dictations": store,
                "bot_keeps_history": bool(agents.bots_for(name, cfg, people))}

    @app.get("/api/privacy")
    def api_privacy(request: Request, name: str = Depends(caller)):
        """Always the caller's own values: the token decides, nothing in the request."""
        return privacy(name, bearer(request))

    @app.post("/api/privacy")
    async def api_privacy_answer(request: Request, name: str = Depends(caller)):
        """The person's answer to the request to keep their dictations; only
        noted while this PC asks for it."""
        body = await json_body(request)
        consent = body.get("consent")
        if not isinstance(consent, bool):
            raise HTTPException(400, "consent must be true or false")
        token = bearer(request)
        tokens.note_store(token, consent=consent, told=True)
        core.log.info("%s: %s keeping dictations here", name, "agrees to" if consent else "declines")
        return privacy(name, token)

    # --- for other PCs: the workstation's language model and bot ------------------------

    @app.get("/llm/v1/models")
    def llm_models(name: str = Depends(caller)):
        if polish_module() is None:
            raise HTTPException(404, "written text is switched off on this workstation")
        return {"object": "list", "data": [{"id": "workstation", "object": "model"}]}

    @app.post("/llm/v1/chat/completions")
    async def llm_chat(request: Request, name: str = Depends(caller)):
        polish_mod = polish_module()
        if polish_mod is None:
            raise HTTPException(404, "written text is switched off on this workstation")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "the body is not JSON")
        messages = body.get("messages") if isinstance(body, dict) else None
        if not isinstance(messages, list) or not messages:
            raise HTTPException(400, "messages are missing")
        max_tokens = min(max(int(body.get("max_tokens") or 1024), 1), 8192)
        timeout = float(cfg.get("polish_timeout", POLISH_TIMEOUT))

        def job():
            server = polish_mod.get_server(cfg)
            if server is None or not server.wait_ready(timeout):
                raise HTTPException(503, "the language model is not ready", headers={"Retry-After": "5"})
            return polish_gate.run(lambda left: server.chat(messages, max_tokens, left), timeout=timeout)
        try:
            text = await asyncio.get_running_loop().run_in_executor(executor, job)
        except PolishBusy:
            raise HTTPException(503, "the language model is busy", headers={"Retry-After": "2"})
        except HTTPException:
            raise
        except Exception as e:
            core.log.warning("%s: language model failed: %s", name, e)
            raise HTTPException(502, f"the language model failed: {e}")
        return {"object": "chat.completion", "model": "workstation",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                             "finish_reason": "stop"}]}

    async def json_body(request: Request) -> dict:
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "the body is not JSON")
        if not isinstance(body, dict):
            raise HTTPException(400, "the body is not a JSON object")
        return body

    @app.post("/v1/chat/completions")
    async def bot_chat(request: Request, name: str = Depends(caller)):
        body = await json_body(request)
        backend, allow, always = agents.take_fields(body)     # Hermes never sees brepper_*
        if backend == agents.BOT:
            return await relay_bot(request, body, name, "/chat/completions")
        agents.check(backend, name, cfg, people)
        messages = agents.from_chat(body)
        run = runner.start(backend, name, messages, "", allow, always)
        if body.get("stream") is False:
            return await agents.chat_whole(run)
        return StreamingResponse(agents.chat_events(run), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    @app.post("/v1/responses")
    async def bot_responses(request: Request, name: str = Depends(caller)):
        """The Responses API (tool results, cards) when the person's bot has it;
        its 404 reaches the PC, which then asks at /chat/completions. Claude
        and Pi answer here with their steps, cards and session."""
        body = await json_body(request)
        backend, allow, always = agents.take_fields(body)
        if backend == agents.BOT:
            return await relay_bot(request, body, name, "/responses")
        agents.check(backend, name, cfg, people)
        messages, previous = agents.from_responses(body)
        run = runner.start(backend, name, messages, previous, allow, always)
        return StreamingResponse(agents.responses_events(run), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    async def relay_bot(request: Request, body: dict, name: str, path: str):
        # Each person reaches their own bot (server/people.py): the workstation's,
        # their own (a Hermes profile), or none.
        conn = people.bot_for(name, cfg)
        if conn is None:
            raise HTTPException(404, "no bot is set up for you on this workstation")
        url = conn["url"]
        # The workstation decides which bot and model; the PC only asks.
        body.pop("model", None)
        if conn["model"]:
            body["model"] = conn["model"]
        key = conn["key"]
        headers = {"Authorization": f"Bearer {key}"} if key else {}

        def send():
            import requests
            return requests.post(url + path, json=body, headers=headers, stream=True, timeout=(5, 180))
        try:
            r = await asyncio.get_running_loop().run_in_executor(None, send)
        except Exception as e:
            core.log.warning("%s: the bot cannot be reached: %s", name, e)
            raise HTTPException(502, f"the workstation's bot cannot be reached: {e}")
        core.log.info("%s: asks the bot (%s)", name, r.status_code)
        if r.status_code >= 400:
            content = r.content
            r.close()
            return Response(content, status_code=r.status_code,
                            media_type=r.headers.get("Content-Type", "application/json"))

        ended = threading.Event()

        def relay():
            try:
                for chunk in r.iter_content(chunk_size=None):
                    if chunk:
                        yield chunk
            except Exception:
                if not ended.is_set():          # not the hang-up below
                    raise
            finally:
                ended.set()
                r.close()

        def drop():
            # The phone hung up (the card closed, or its stop button): hang up
            # on the bot too. Hermes ends its turn when its stream breaks; left
            # alone, the relay would read on until the bot was done.
            if not ended.is_set():
                ended.set()
                core.log.info("%s: hung up, the bot stops", name)
                hang_up(r)

        async def watch():
            # For servers that do not end the response when the phone hangs up.
            while not ended.is_set():
                if await request.is_disconnected():
                    drop()
                    return
                await asyncio.sleep(0.5)

        async def after():
            # The response is over: the bot was done, or the phone hung up
            # halfway, which Starlette notices and ends the response for.
            watcher.cancel()
            drop()
        watcher = asyncio.ensure_future(watch())
        # Hermes' session of the conversation, so the PC can offer to carry it on
        # in a terminal here (terminal.py); the id alone opens nothing.
        session = {}
        if (r.headers.get("X-Hermes-Session-Id") or "").strip():
            import hermes_profiles
            session = {"X-Hermes-Session-Id": r.headers["X-Hermes-Session-Id"].strip(),
                       "X-Brepper-Hermes-Profile": hermes_profiles.profile_of(conn) or "default"}
        return StreamingResponse(relay(), media_type=r.headers.get("Content-Type", "text/event-stream"),
                                 headers=session, background=BackgroundTask(after))

    @app.post("/v1/audio/transcriptions")
    async def transcriptions(
        request: Request,
        file: UploadFile = File(...),
        model: str = Form("parakeet"),
        response_format: str = Form("text"),
        prompt: str = Form(""),
        language: str = Form(""),
        polish: Optional[str] = Form(None),
        mode: str = Form(""),
        app_name: str = Form("", alias="app"),
        title: str = Form(""),
        notes: str = Form(""),
        selection: str = Form(""),
        context_before: str = Form(""),
        context_after: str = Form(""),
        store: str = Form(""),
        client: str = Form("phone"),
        name: str = Depends(caller),
    ):
        token = bearer(request)
        try:
            response = await _transcriptions(name, token, file, response_format, language, polish, mode,
                                             app_name, title, notes, selection, context_before,
                                             context_after, store, client)
        except HTTPException as e:
            e.headers = dict(e.headers or {}, **store_header(token))
            raise
        response.headers.update(store_header(token))
        return response

    def store_header(token: str) -> dict:
        """Tells the device whether this PC asks to keep its dictations, so it
        notices a change at its next dictation; a device that saw "ask" was told."""
        value = tokens.store_dictations(token)
        if value == STORE_ASK:
            tokens.note_store(token, told=True)
        return {"X-Brepper-Store": value}

    async def _transcriptions(name, token, file, response_format, language, polish, mode, app_name, title,
                              notes, selection, context_before, context_after, store, client):
        context_before = context_before[-CONTEXT_BEFORE_MAX:]
        context_after = context_after[:CONTEXT_AFTER_MAX]
        language = (language or "").strip().lower()
        if language and language != "auto" and language not in server_languages(cfg):
            raise HTTPException(400, f"language '{language}' is not available; this server offers {', '.join(server_languages(cfg))}")
        keep = keep_as(token, store, client)
        verdict = admission.enter(token)
        if verdict == "busy":
            raise HTTPException(503, "server busy, try again",
                                headers={"Retry-After": retry_after(admission.active)})
        if verdict == "per_token":
            raise HTTPException(429, f"at most {admission.per_token} dictations at once per token",
                                headers={"Retry-After": retry_after(0)})
        submitted = False
        try:
            data = await file.read()
            if len(data) > MAX_UPLOAD_BYTES:
                raise HTTPException(413, "audio too large")
            job = functools.partial(work, name, token, tokens.settings(token), data, polish, mode, app_name,
                                    title, notes, selection, context_before, context_after, language,
                                    response_format, keep)
            fut = asyncio.get_running_loop().run_in_executor(executor, job)
            submitted = True            # from here the worker leaves the admission
            return await fut
        finally:
            if not submitted:
                admission.leave(token)

    def keep_as(token: str, store: str, client: str) -> str:
        """The history source this dictation is kept under, or "" for not at
        all: only while this PC asks (store_dictations "ask") and the device
        sends store=1. Its sending store=1 or not is its person's answer."""
        if tokens.store_dictations(token) != STORE_ASK:
            return ""
        wants = (store or "").strip() == "1"
        if wants:
            tokens.note_store(token, consent=True)
        elif tokens.store_told(token):
            tokens.note_store(token, consent=False)     # it knew, and sent no store=1
        if not wants:
            return ""
        return history.SOURCE_PC if (client or "").strip().lower() == "desktop" else history.SOURCE_PHONE

    def keep_dictation(name, source, text, raw, secs, app_name, mode):
        """A dictation the device agreed to have kept, into this PC's history.
        Neither the text nor a failure's details go into the log."""
        try:
            history.add(cfg, history.make_entry(text, raw, secs, app=app_name, mode=mode, source=source,
                                                device=name), path=history_path)
        except Exception as e:
            core.log.warning("%s: could not keep the dictation in the history (%s)", name, type(e).__name__)

    def work(name, token, *args):
        """Everything heavy, in a worker thread."""
        try:
            return _work(name, *args)
        finally:
            admission.leave(token)

    def _work(name, per_token, data, polish, mode, app_name, title, notes, selection,
              context_before, context_after, language, response_format, keep=""):
        try:
            audio = decode_audio(data)
        except Exception as e:
            raise HTTPException(400, f"could not read the audio: {e}")
        del data
        secs = len(audio) / core.SAMPLE_RATE
        if secs < 0.1:
            raise HTTPException(400, "audio is empty")
        t0 = time.monotonic()
        try:
            raw = pool.transcribe(audio)
        except TimeoutError:
            raise HTTPException(503, "server busy, try again", headers={"Retry-After": retry_after()})
        decode_s = time.monotonic() - t0
        # The server's vocabulary, then the token's own (S.5).
        _, repl = core.parse_vocabulary(cfg.get("vocabulary"))
        raw = core.apply_replacements(raw, repl)
        if per_token.get("vocabulary"):
            _, token_repl = core.parse_vocabulary(per_token["vocabulary"])
            raw = core.apply_replacements(raw, token_repl)
        # Notes: the client's per-app notes first, then the token's (S.3, S.5).
        all_notes = "\n".join(x.strip() for x in (notes, per_token.get("notes", "")) if x and x.strip())
        text, polished, skipped = raw, False, ""
        polish_mod = polish_module()
        want_polish = cfg.get("polish_enabled") if polish is None else polish.lower() in ("1", "true", "yes")
        if selection.strip():
            # S.2: edit mode needs the language model; without it there is nothing sensible to return.
            if polish_mod is None:
                raise HTTPException(422, "editing a selection needs written text on this server")
            want_polish = True
        if want_polish and polish_mod is not None and raw:
            t1 = time.monotonic()
            polish_cfg = cfg
            if per_token.get("vocabulary"):
                polish_cfg = dict(cfg, vocabulary=(cfg.get("vocabulary") or "") + "\n" + per_token["vocabulary"])
            try:
                text = polish_gate.run(
                    lambda left: polish_mod.polish(polish_cfg, raw, app_name, title, mode=resolve_mode(cfg, mode),
                                                   notes=all_notes, selection=selection,
                                                   context_before=context_before, context_after=context_after,
                                                   timeout=left),
                    timeout=float(cfg.get("polish_timeout", POLISH_TIMEOUT)))
                polished = True
            except Exception as e:
                skipped = "busy" if isinstance(e, PolishBusy) else "error"
                core.log.warning("polish skipped after %.1fs: %s", time.monotonic() - t1, e)
                text = raw
                if selection.strip():
                    raise HTTPException(503, "the editing model is busy or not ready",
                                        headers={"Retry-After": "5"})
        if not polished and context_before.strip():
            # Without the model only the first letter follows the field: a
            # capital at the start of a sentence (German nouns rule out
            # making it small in the middle of one).
            text = core.fit_to_context(text, context_before)
        usage.record(name, secs, history.word_count(text), per_person=usage_mod.per_person(cfg))
        if keep:
            keep_dictation(name, keep, text, raw, secs, app_name, mode)
        core.log.info("%s: %.1fs audio -> %d chars in %.2fs%s", name, secs, len(text), decode_s,
                      ", polished" if polished else (f", polish skipped ({skipped})" if skipped else ""))
        if response_format == "text":
            return PlainTextResponse(text)
        body = {"text": text}
        if response_format == "verbose_json" or polished or skipped or mode or selection.strip():
            body.update({"raw": raw, "polished": polished, "duration": round(secs, 2),
                         "decode_s": round(decode_s, 3), "language": language or server_languages(cfg)[0]})
            if skipped:
                body["polish_skipped"] = skipped
        return JSONResponse(body)

    return app
