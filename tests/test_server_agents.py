"""The phone asks Claude Code and Pi through the workstation (server/agents.py):
who may, the stream it gets back, and that the program goes when the phone
hangs up. A fake stands in for ClaudeCodeClient / PiClient."""
import io
import json
import logging
import socket
import threading
import time

import pytest
import requests
from requests.structures import CaseInsensitiveDict

import bot
import claude_code
import core
import i18n
import pi_agent
from server import pool as pool_mod
from server.people import PeopleStore
from server.pool import RecognizerPool
from server.tokens import TokenStore

fastapi = pytest.importorskip("fastapi")
pytest.importorskip("httpx")

CARD = {"type": "confirm", "title": "Claude would like to use", "text": "Gmail: create draft",
        "actions": [{"label": "Allow once", "say": "Allowed, go on.", "allow": ["mcp__claude_ai_Gmail__create_draft"],
                     "always": False},
                    {"label": "Always allow", "say": "Allowed, go on.", "allow": ["mcp__claude_ai_Gmail__create_draft"],
                     "always": True}]}
QUESTION = "Schreib Anna, dass ich am Donnerstag kann"


class FakeAgent:
    """Fixed pieces, a step and a card, like a turn of Claude Code or Pi.
    With `hold` set the turn waits before its last piece until the hold is
    released or the turn is cancelled."""
    made = []
    hold = None
    fail = ""

    def __init__(self, cfg, reasoning="", model="", allow_once=()):
        self.cfg, self.reasoning, self.model, self.allow_once = cfg, reasoning, model, list(allow_once)
        self.response_id = ""
        self.messages, self.previous = None, None
        self.started, self.cancelled, self.closed = threading.Event(), threading.Event(), threading.Event()
        FakeAgent.made.append(self)

    def cancel(self):
        self.cancelled.set()

    def stream(self, messages, previous="", timeout=None):
        self.messages, self.previous = messages, previous
        self.started.set()
        try:
            if self.fail:
                raise RuntimeError(self.fail)
            yield "Gerne, "
            yield bot.Progress("Gmail: search")
            yield bot.Cards([CARD])
            hold = FakeAgent.hold
            if hold is not None:
                while not hold.wait(0.02) and not self.cancelled.is_set():
                    pass
                if self.cancelled.is_set():
                    raise RuntimeError("Claude Code ended without an answer.")   # its program was killed
            yield "hier ist der Text."
            self.response_id = "sess-1"
        finally:
            self.closed.set()


@pytest.fixture
def agents_env(tmp_path, monkeypatch):
    """A workstation with a bot, Claude and Pi switched on, and three people:
    the owner's phone, Anna with her own Hermes profile, a guest without a bot."""
    FakeAgent.made, FakeAgent.hold, FakeAgent.fail = [], None, ""
    monkeypatch.setattr(i18n, "_lang", "en")          # the server's messages follow the PC's language
    monkeypatch.setattr(pool_mod.local_stt, "LocalRecognizer", lambda num_threads: None)
    monkeypatch.setattr(claude_code, "ClaudeCodeClient", FakeAgent)
    monkeypatch.setattr(pi_agent, "PiClient", FakeAgent)
    monkeypatch.setattr(claude_code, "program", lambda: "/usr/local/bin/claude")
    monkeypatch.setattr(pi_agent, "program", lambda: "/usr/local/bin/pi")
    saved = []
    monkeypatch.setattr(core, "save_config", lambda cfg: saved.append(dict(cfg)))
    store = TokenStore(tmp_path / "tokens.json")
    tokens = {name: store.add(name) for name in ("Owner Phone", "Anna", "Guest")}
    people = PeopleStore(tmp_path / "people.json")
    people.set("Owner Phone", {"bot": "workstation"})
    people.set("Anna", {"bot": "own", "url": "http://127.0.0.1:9/p/anna/v1", "key": "anna-key"})
    people.set("Guest", {"bot": "none"})
    cfg = dict(core.DEFAULT_CONFIG, bot_url="http://127.0.0.1:8642/v1", claude_code_enabled=True, pi_enabled=True,
               claude_code_effort="high", pi_thinking="low")
    pool = RecognizerPool([1], min_free_mb=0)
    return {"cfg": cfg, "store": store, "tokens": tokens, "people": people, "pool": pool, "saved": saved}


def _client(env):
    from fastapi.testclient import TestClient

    from server.app import create_app
    return TestClient(create_app(env["cfg"], env["store"], env["pool"], people=env["people"]))


def _auth(env, who="Owner Phone"):
    return {"Authorization": f"Bearer {env['tokens'][who]}"}


def _events(text):
    """The data records of an event stream, with the event name of each."""
    out, event = [], ""
    for line in text.splitlines():
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            payload = line[5:].strip()
            out.append((event, payload if payload == "[DONE]" else json.loads(payload)))
            event = ""
    return out


def _ask(c, env, backend="claude", who="Owner Phone", **body):
    body.setdefault("input", [{"role": "user", "content": [{"type": "input_text", "text": QUESTION}]}])
    body.setdefault("instructions", "You are the assistant behind Brepper.")
    body.setdefault("stream", True)
    return c.post("/v1/responses", headers=_auth(env, who), json=dict(body, brepper_backend=backend))


# --- 1. whom the phone may ask ----------------------------------------------------------

def test_the_owner_may_ask_all_three_others_only_their_bot(agents_env, monkeypatch):
    c = _client(agents_env)
    bots = lambda who: c.get("/api/modes", headers=_auth(agents_env, who)).json()["bots"]  # noqa: E731
    assert bots("Owner Phone") == [{"id": "bot", "label": "Hermes"}, {"id": "claude", "label": "Claude"},
                                   {"id": "pi", "label": "Pi"}]
    assert bots("Anna") == [{"id": "bot", "label": "Hermes"}]
    assert bots("Guest") == []
    # Older phone apps read /api/tokens; the old "bot" flag stays.
    assert c.get("/api/tokens", headers=_auth(agents_env)).json()["bots"] == bots("Owner Phone")
    assert c.get("/api/modes", headers=_auth(agents_env, "Anna")).json()["bot"] is True
    # Claude switched off, Pi not installed: they leave the list.
    agents_env["cfg"]["claude_code_enabled"] = False
    monkeypatch.setattr(pi_agent, "program", lambda: "")
    assert bots("Owner Phone") == [{"id": "bot", "label": "Hermes"}]
    # Another bot than Hermes is called what it is.
    agents_env["cfg"]["bot_url"] = "http://127.0.0.1:3000/api/v1"
    assert bots("Owner Phone") == [{"id": "bot", "label": "Bot"}]


# --- 2.–5. the stream, the session, pictures, permissions --------------------------------

def test_claude_answers_in_the_responses_stream(agents_env):
    c = _client(agents_env)
    r = _ask(c, agents_env, model="opus")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = [d for _, d in _events(r.text)]
    kinds = [e["type"] for e in events]
    assert kinds == ["response.created", "response.output_text.delta", "response.output_item.added",
                     "response.output_item.done", "response.output_text.delta", "response.completed"]
    assert events[2]["item"] == {"type": "function_call", "call_id": "brepper-1", "name": "Gmail: search",
                                 "arguments": ""}
    assert json.loads(events[3]["item"]["output"]) == {"cards": [CARD]}      # allow and always go through
    assert events[-1]["response"]["id"] == "sess-1"
    fake = FakeAgent.made[-1]
    # The workstation's thinking time and model, never the body's.
    assert fake.reasoning == "high" and fake.model == ""
    assert fake.messages == [{"role": "system", "content": "You are the assistant behind Brepper."},
                             {"role": "user", "content": QUESTION}]
    assert fake.previous == ""


def test_bot_py_reads_the_stream_back_into_the_same_pieces(agents_env, monkeypatch):
    c = _client(agents_env)
    token = agents_env["tokens"]["Owner Phone"]

    def post(url, json=None, headers=None, stream=False, timeout=None):
        r = c.post("/v1" + url.split("/v1", 1)[1], headers={"Authorization": f"Bearer {token}"},
                   json=dict(json, brepper_backend="claude"))
        out = requests.Response()
        out.status_code, out.headers, out.raw, out.url = r.status_code, CaseInsensitiveDict(r.headers), \
            io.BytesIO(r.content), url
        return out
    monkeypatch.setattr(requests, "post", post)
    client = bot.BotClient("http://workstation.test/v1", "key")
    pieces = list(client.stream(bot.build_messages(QUESTION)))
    assert pieces == ["Gerne, ", bot.Progress("Gmail: search"), bot.Cards([CARD]), "hier ist der Text."]
    assert client.response_id == "sess-1"
    # A follow-up carries the session on: only the new question goes.
    list(client.stream(bot.build_messages(QUESTION) + [{"role": "assistant", "content": "Gerne"},
                                                      {"role": "user", "content": "Förmlicher"}],
                       previous=client.response_id))
    assert FakeAgent.made[-1].previous == "sess-1"
    assert [m["role"] for m in FakeAgent.made[-1].messages] == ["system", "user"]


def test_the_session_and_a_picture_reach_the_client(agents_env):
    c = _client(agents_env)
    picture = "data:image/jpeg;base64,/9j/4AAQ"
    r = _ask(c, agents_env, previous_response_id="sess-0",
             input=[{"role": "assistant", "content": [{"type": "output_text", "text": "Gerne"}]},
                    {"role": "user", "content": [{"type": "input_text", "text": "Mit Bild"},
                                                 {"type": "input_image", "image_url": picture}]}])
    assert r.status_code == 200
    fake = FakeAgent.made[-1]
    assert fake.previous == "sess-0"
    assert fake.messages[-2] == {"role": "assistant", "content": "Gerne"}
    assert fake.messages[-1] == {"role": "user", "content": [
        {"type": "text", "text": "Mit Bild"}, {"type": "image_url", "image_url": {"url": picture}}]}


def test_allowed_tools_reach_claude_and_always_is_kept(agents_env):
    c = _client(agents_env)
    r = _ask(c, agents_env, brepper_allow=["mcp__claude_ai_Gmail__create_draft", "Bash", "WebFetch", 7])
    assert r.status_code == 200
    assert FakeAgent.made[-1].allow_once == ["mcp__claude_ai_Gmail__create_draft"]     # only mcp__ names
    assert agents_env["saved"] == []                                                 # once: nothing kept
    r = _ask(c, agents_env, brepper_allow=["mcp__claude_ai_Gmail__create_draft", "Bash"], brepper_allow_always=True)
    assert r.status_code == 200
    assert agents_env["cfg"]["claude_code_allowed_tools"] == ["mcp__claude_ai_Gmail__create_draft"]
    assert agents_env["saved"][-1]["claude_code_allowed_tools"] == ["mcp__claude_ai_Gmail__create_draft"]
    # Pi asks no permission: nothing is kept for it.
    agents_env["saved"].clear()
    assert _ask(c, agents_env, backend="pi", brepper_allow=["mcp__x__y"], brepper_allow_always=True).status_code == 200
    assert agents_env["saved"] == [] and FakeAgent.made[-1].reasoning == "low"


# --- 6. the owner's devices only --------------------------------------------------------

def test_nobody_but_the_owner_reaches_claude_or_pi(agents_env):
    c = _client(agents_env)
    for who in ("Anna", "Guest"):
        for backend in ("claude", "pi"):
            r = _ask(c, agents_env, backend=backend, who=who)
            assert r.status_code == 403 and "owner" in r.json()["detail"]
    r = c.post("/v1/chat/completions", headers=_auth(agents_env, "Anna"),
               json={"messages": [{"role": "user", "content": QUESTION}], "brepper_backend": "claude"})
    assert r.status_code == 403
    assert FakeAgent.made == []                                    # nothing was started
    # A device nobody chose a bot for is no owner's device either.
    new = agents_env["store"].add("New tablet")
    r = c.post("/v1/responses", headers={"Authorization": f"Bearer {new}"},
               json={"input": "Hallo", "brepper_backend": "claude"})
    assert r.status_code == 403 and FakeAgent.made == []


def test_switched_off_or_missing_is_a_404_that_says_what_to_do(agents_env, monkeypatch):
    c = _client(agents_env)
    agents_env["cfg"]["claude_code_enabled"] = False
    r = _ask(c, agents_env)
    assert r.status_code == 404 and "Settings" in r.json()["detail"]
    monkeypatch.setattr(pi_agent, "program", lambda: "")
    r = _ask(c, agents_env, backend="pi")
    assert r.status_code == 404 and "not installed" in r.json()["detail"]
    assert FakeAgent.made == []
    assert _ask(c, agents_env, backend="hermes").status_code == 400


def test_bad_bodies_get_a_400(agents_env):
    c = _client(agents_env)
    auth = _auth(agents_env)
    assert c.post("/v1/responses", headers=auth, content=b"not json").status_code == 400
    assert c.post("/v1/responses", headers=auth, json=["x"]).status_code == 400
    assert c.post("/v1/responses", headers=auth, json={"brepper_backend": "claude", "input": []}).status_code == 400
    assert c.post("/v1/responses", headers=auth, json={"brepper_backend": "claude", "input": 3}).status_code == 400
    assert c.post("/v1/chat/completions", headers=auth,
                  json={"brepper_backend": "pi", "messages": [{"role": "system", "content": "x"}]}).status_code == 400
    assert FakeAgent.made == []


def test_a_failure_arrives_as_response_failed(agents_env):
    c = _client(agents_env)
    FakeAgent.fail = "Claude Code is not logged in."
    events = [d for _, d in _events(_ask(c, agents_env).text)]
    assert [e["type"] for e in events] == ["response.created", "response.failed"]
    assert events[-1]["response"]["error"]["message"] == "Claude Code is not logged in."


def test_the_chat_way_streams_text_and_steps(agents_env):
    c = _client(agents_env)
    r = c.post("/v1/chat/completions", headers=_auth(agents_env),
               json={"stream": True, "brepper_backend": "pi", "messages": [{"role": "user", "content": QUESTION}]})
    events = _events(r.text)
    text = "".join(d["choices"][0]["delta"].get("content", "") for e, d in events if not e and d != "[DONE]")
    assert text == "Gerne, hier ist der Text."
    assert ("hermes.tool.progress", {"status": "running", "label": "Gmail: search"}) in events
    assert events[-1] == ("", "[DONE]")
    r = c.post("/v1/chat/completions", headers=_auth(agents_env),
               json={"stream": False, "brepper_backend": "claude", "messages": [{"role": "user", "content": "Hi"}]})
    assert r.json()["choices"][0]["message"]["content"] == "Gerne, hier ist der Text."


def test_the_log_names_who_asked_whom_but_not_what(agents_env, caplog):
    c = _client(agents_env)
    with caplog.at_level(logging.INFO, logger="dictate"):
        _ask(c, agents_env)
        _ask(c, agents_env, who="Anna")
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "Owner Phone: asks claude" in logged and "Anna: asked claude, refused" in logged
    assert QUESTION not in logged and "hier ist der Text" not in logged


# --- 7. Hermes never sees brepper_* -----------------------------------------------------

def test_brepper_fields_do_not_reach_the_bot(agents_env):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    seen = []

    class Bot(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"choices": [{"message": {"content": "ok"}}]}')

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Bot)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        agents_env["cfg"]["bot_url"] = f"http://127.0.0.1:{srv.server_port}/v1"
        c = _client(agents_env)
        for path, body in (("/v1/responses", {"input": "Hallo"}),
                           ("/v1/chat/completions", {"messages": [{"role": "user", "content": "Hallo"}]})):
            r = c.post(path, headers=_auth(agents_env), json=dict(
                body, brepper_backend="bot", brepper_allow=["mcp__a__b"], brepper_allow_always=True, brepper_x=1))
            assert r.status_code == 200
            assert not [k for k in seen[-1] if k.startswith("brepper_")]
        # Without the field it is the bot, as for every phone so far.
        assert c.post("/v1/responses", headers=_auth(agents_env), json={"input": "Hallo"}).status_code == 200
        assert len(seen) == 3 and FakeAgent.made == []
    finally:
        srv.shutdown()


# --- 8.–9. hanging up, and two at a time: a real server -----------------------------------

@pytest.fixture
def live(agents_env):
    import uvicorn

    from server.app import create_app
    app = create_app(agents_env["cfg"], agents_env["store"], agents_env["pool"], people=agents_env["people"])
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off", http="h11"))
    t = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    t.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}", agents_env
    if FakeAgent.hold is not None:
        FakeAgent.hold.set()
    server.should_exit = True
    t.join(5)


def _open_stream(base, env, backend="claude"):
    """A streaming request, read up to the card (the turn now waits on the hold).
    The line reader comes along: dropped, urllib3 would close the connection."""
    r = requests.post(base + "/v1/responses", headers=_auth(env), stream=True, timeout=10,
                      json={"input": QUESTION, "brepper_backend": backend})
    assert r.status_code == 200
    lines = r.iter_lines(decode_unicode=True)
    for line in lines:
        if "function_call_output" in line:
            break
    return r, lines


def test_hanging_up_stops_the_program(live):
    base, env = live
    FakeAgent.hold = threading.Event()
    r, lines = _open_stream(base, env)
    fake = FakeAgent.made[-1]
    time.sleep(0.3)
    assert not fake.cancelled.is_set()                          # still listening: it goes on
    assert not fake.closed.is_set()
    r.close()                                                   # the phone hangs up
    assert fake.cancelled.wait(5), "the program was not stopped"
    assert fake.closed.wait(5), "the stream was not closed"
    # The slot is free again: a new question gets an answer.
    FakeAgent.hold = None
    deadline = time.monotonic() + 5
    while True:
        r = requests.post(base + "/v1/responses", headers=_auth(env), timeout=10,
                          json={"input": QUESTION, "brepper_backend": "claude"})
        if r.status_code == 200 or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert r.status_code == 200 and "response.completed" in r.text


def test_a_third_run_at_once_gets_503(live):
    base, env = live
    FakeAgent.hold = threading.Event()
    (first, first_lines), (second, second_lines) = _open_stream(base, env), _open_stream(base, env, backend="pi")
    r = requests.post(base + "/v1/responses", headers=_auth(env), timeout=10,
                      json={"input": QUESTION, "brepper_backend": "claude"})
    assert r.status_code == 503 and r.headers["Retry-After"] == "5" and "busy" in r.json()["detail"]
    assert len(FakeAgent.made) == 2
    FakeAgent.hold.set()                                        # both finish
    assert "response.completed" in "".join(first_lines)
    assert "response.completed" in "".join(second_lines)
    deadline = time.monotonic() + 5
    while True:
        r = requests.post(base + "/v1/responses", headers=_auth(env), timeout=10,
                          json={"input": QUESTION, "brepper_backend": "claude"})
        if r.status_code == 200 or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert r.status_code == 200
