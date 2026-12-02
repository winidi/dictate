"""bot.py against a small local stand-in for an OpenAI-compatible service."""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

import bot
import wm


class FakeBot(BaseHTTPRequestHandler):
    mode = "stream"          # stream | json | reject | strict (400 on unknown fields)
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/responses"):
            if FakeBot.mode not in ("responses", "forgetful", "spoilt", "retrying"):
                self.send_response(404)            # most bots have no Responses API
                self.end_headers()
                return
            FakeBot.seen.append((self.path, self.headers.get("Authorization"), body))
            if FakeBot.mode == "forgetful" and body.get("previous_response_id"):
                self.send_response(404)            # that answer is not kept (any more)
                self.end_headers()
                return
            if FakeBot.mode == "spoilt" and body.get("previous_response_id"):
                # Hermes cannot replay a picture its tools took in the kept conversation.
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                failed = {"type": "response.failed", "response": {"error": {"message": "malformed base64 media data"}}}
                self.wfile.write(f"event: response.failed\ndata: {json.dumps(failed)}\n\n".encode())
                return
            self._responses()
            return
        FakeBot.seen.append((self.path, self.headers.get("Authorization"), body))
        if FakeBot.mode == "named":
            data = json.dumps({"error": {"message": "model is required"}}).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if FakeBot.mode == "reject" or (FakeBot.mode == "strict" and "model_options" in body):
            self.send_response(401 if FakeBot.mode == "reject" else 400)
            self.end_headers()
            return
        if FakeBot.mode == "json":
            data = json.dumps({"choices": [{"message": {"content": "Der Kunde wollte 1.200 € zahlen."}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")   # no charset, on purpose
        self.end_headers()
        if FakeBot.mode == "tools":
            # Hermes: its tool calls as named events between the answer's chunks.
            for status, label in (("running", 'web_search: "Fish Audio"'), ("completed", ""),
                                  ("running", "web_extract: https://fish.audio")):
                frame = {"tool": "web_search", "emoji": "🔍", "label": label, "toolCallId": "c1", "status": status}
                self.wfile.write(f"event: hermes.tool.progress\ndata: {json.dumps(frame, ensure_ascii=False)}\n\n".encode())
            self.wfile.write(b'event: hermes.other\ndata: {"choices": [{"delta": {"content": "nope"}}]}\n\n')
        for piece in ("Der Kunde ", "wollte ", "1.200 € ", "zahlen."):
            chunk = {"choices": [{"delta": {"content": piece}}]}
            self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode())
        self.wfile.write(b'data: {"choices": [{"delta": {}}]}\n\n')    # role/finish chunks carry no text
        self.wfile.write(b"data: [DONE]\n\n")


    def _responses(self):
        """Hermes' Responses stream: a tool call, its result with cards, the answer."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("X-Hermes-Session-Id", "243835a6-6b9a")
        self.end_headers()
        result = json.dumps({"result": json.dumps({"result": {"events": [], "_llm_hint": "x"}, "cards": [
            {"type": "events_found", "events": [{"title": "Sprechstunde", "starts_at": "2026-11-19T09:00:00",
                                                  "ends_at": "2026-11-19T10:00:00"}]}]})})
        call = {"type": "function_call", "name": "tool_call", "call_id": "c1",
                "arguments": json.dumps({"calls": [{"name": "mcp__yorik__check_calendar", "arguments": {}}]})}
        events = [
            {"type": "response.created", "response": {"id": "resp_1"}},
            {"type": "response.output_item.added", "item": {"type": "function_call", "name": "tool_describe",
                                                            "arguments": "{}"}},
            {"type": "response.output_item.added", "item": call},
            {"type": "response.output_item.done", "item": {"type": "function_call_output", "call_id": "c1",
                                                           "output": [{"type": "input_text", "text": result}]}},
            {"type": "response.output_text.delta", "delta": "Heute hast du "},
            {"type": "response.output_text.delta", "delta": "einen Termin."},
            {"type": "response.output_item.done", "item": {"type": "message", "content": [
                {"type": "output_text", "text": "Heute hast du einen Termin."}]}},
            {"type": "response.completed"},
        ]
        if FakeBot.mode == "retrying":
            # Hermes' model is not reachable: it says so, tries again, then answers.
            events.insert(1, "status")
        for e in events:
            if e == "status":
                status = {"kind": "lifecycle", "text": "\u23f3 Provider temporarily unavailable \u2014 retrying "
                          "automatically in 15s (cycle 1/5); cancel the request to stop"}
                self.wfile.write(b": keepalive\n\n")
                self.wfile.write(f"event: hermes.status\ndata: {json.dumps(status)}\n\n".encode())
                continue
            self.wfile.write(f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n".encode())


@pytest.fixture
def server():
    FakeBot.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeBot)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/v1"
    srv.shutdown()


def test_streamed_answer_arrives_in_pieces_with_umlauts_intact(server):
    FakeBot.mode = "stream"
    client = bot.BotClient(server + "/", key="geheim", model="hermes-agent")
    pieces = list(client.stream(bot.build_messages("Was wollte der Kunde zahlen?")))
    assert pieces == ["Der Kunde ", "wollte ", "1.200 € ", "zahlen."]
    path, auth, body = FakeBot.seen[0]
    assert path == "/v1/chat/completions" and auth == "Bearer geheim"
    assert body["stream"] is True and body["model"] == "hermes-agent"
    assert body["messages"][-1] == {"role": "user", "content": "Was wollte der Kunde zahlen?"}


def test_a_service_that_ignores_stream_gives_one_piece(server):
    FakeBot.mode = "json"
    client = bot.BotClient(server)
    assert list(client.stream(bot.build_messages("?"))) == ["Der Kunde wollte 1.200 € zahlen."]
    _, auth, body = FakeBot.seen[0]
    assert auth is None and "model" not in body      # no key, no model: neither is sent


def test_errors_become_one_sentence(server):
    FakeBot.mode = "reject"
    with pytest.raises(requests.HTTPError) as e:
        list(bot.BotClient(server).stream(bot.build_messages("?")))
    assert "key" in bot.error_message(e.value, server)

    with socket.socket() as s:                      # a port nobody listens on
        s.bind(("127.0.0.1", 0))
        dead = f"http://127.0.0.1:{s.getsockname()[1]}/v1"
    with pytest.raises(requests.ConnectionError) as e:
        list(bot.BotClient(dead).stream(bot.build_messages("?")))
    assert dead in bot.error_message(e.value, dead)


def test_the_window_context_travels_as_text_in_the_system_message():
    info = wm.WMInfo("thunderbird", "Angebot Müller - Mozilla Thunderbird", 1, 2, "  Preis: 1.200 €  ")
    system, user = bot.build_messages("Was wollte der Kunde zahlen?", info)
    assert user["content"] == "Was wollte der Kunde zahlen?"
    assert "Program: thunderbird" in system["content"]
    assert "Window title: Angebot Müller - Mozilla Thunderbird" in system["content"]
    assert "Preis: 1.200 €" in system["content"]
    # Nothing known: no context section at all.
    assert "Context" not in bot.build_messages("?", wm.WMInfo())[0]["content"]
    assert "Context" not in bot.build_messages("?")[0]["content"]


def test_bot_is_optional():
    assert not bot.configured({}) and not bot.configured({"bot_url": "  "})
    assert bot.configured({"bot_url": "http://127.0.0.1:8642/v1"})


def test_thinking_level_goes_as_model_options_and_strict_services_get_it_without(server):
    FakeBot.mode = "stream"
    list(bot.BotClient(server, reasoning="low").stream(bot.build_messages("?")))
    assert FakeBot.seen[-1][2]["model_options"] == {"reasoning_effort": "low"}
    assert FakeBot.seen[-1][2]["reasoning_effort"] == "low"
    list(bot.BotClient(server).stream(bot.build_messages("?")))
    assert "model_options" not in FakeBot.seen[-1][2]                 # service default: nothing sent
    FakeBot.mode = "strict"
    FakeBot.seen = []
    pieces = list(bot.BotClient(server, reasoning="none").stream(bot.build_messages("?")))
    assert len(FakeBot.seen) == 2 and "model_options" not in FakeBot.seen[1][2]
    assert FakeBot.seen[1][2]["reasoning_effort"] == "none"         # the standard field stays
    assert "".join(pieces) == "Der Kunde wollte 1.200 € zahlen."
    assert bot.BotClient(server, reasoning="bogus").reasoning == ""


def test_a_window_picture_travels_as_an_image_part():
    system, user = bot.build_messages("Was steht da?", None, b"\xff\xd8jpeg")
    assert "picture" in system["content"]
    assert user["content"][0] == {"type": "text", "text": "Was steht da?"}
    assert user["content"][1]["image_url"]["url"] == "data:image/jpeg;base64,/9hqcGVn"


def test_the_browser_address_goes_with_the_context():
    full = wm.WMInfo("brave", "IronCalc - Brave", url="https://github.com/ironcalc/IronCalc", url_source="document")
    assert "Address: https://github.com/ironcalc/IronCalc" in bot.context_text(full)
    short = wm.WMInfo("brave", "IronCalc - Brave", url="github.com/ironcalc", url_source="addressbar")
    assert "Address (as the address bar shows it): github.com/ironcalc" in bot.context_text(short)


def test_the_prompt_asks_for_drafts_in_a_fenced_block():
    # the answer window gives each fenced block its own Copy and Insert
    assert "fenced block ```text ... ```" in bot.SYSTEM_PROMPT
    assert "keep explanations outside it" in bot.build_messages("?")[0]["content"]


def test_thinking_tags_are_dropped_even_when_split_across_pieces():
    f = bot.ThinkingFilter()
    pieces = ["<thi", "nk>Hmm, the user wants", " a mail.</th", "ink>\n\nHallo ", "Herr Müller<", "br> und tschüss"]
    assert "".join(f.feed(p) for p in pieces) == "\n\nHallo Herr Müller<br> und tschüss"
    assert bot.strip_thinking("<think>x</think>Antwort") == "Antwort"
    assert bot.strip_thinking("ganz normal") == "ganz normal"


def test_the_service_names_its_error(server):
    FakeBot.mode = "named"
    with pytest.raises(requests.HTTPError) as e:
        list(bot.BotClient(server).stream(bot.build_messages("?")))
    assert bot.error_message(e.value, server).endswith("model is required")


def test_the_bots_steps_arrive_as_progress_and_stay_out_of_the_answer(server):
    FakeBot.mode = "tools"
    pieces = list(bot.BotClient(server).stream(bot.build_messages("Ist das legit?")))
    assert pieces[:2] == [bot.Progress('🔍 web_search: "Fish Audio"'), bot.Progress("🔍 web_extract: https://fish.audio")]
    assert pieces[2:] == ["Der Kunde ", "wollte ", "1.200 € ", "zahlen."]      # the other named event is no answer
    assert len(bot.Progress("x" * 300).text) == bot.Progress.MAX
    assert bot.progress_of("not json") is None and bot.progress_of('{"status": "completed"}') is None


def test_a_bot_with_the_responses_api_sends_steps_and_cards(server):
    FakeBot.mode = "responses"
    try:
        msgs = bot.build_messages("Termine heute?", None, b"\xff\xd8jpeg")
        pieces = list(bot.BotClient(server, "k").stream(msgs))
    finally:
        FakeBot.mode = "stream"
    path, _, body = FakeBot.seen[0]
    assert path.endswith("/responses") and body["instructions"].startswith("You are the assistant behind Brepper")
    user = body["input"][0]
    assert user["role"] == "user" and user["content"][0] == {"type": "input_text", "text": "Termine heute?"}
    assert user["content"][1]["type"] == "input_image" and user["content"][1]["image_url"].startswith("data:image")
    # The agent finding its tools shows no step; the Yorik call does, by its own name.
    steps = [p for p in pieces if isinstance(p, bot.Progress)]
    assert steps == [bot.Progress("yorik: check_calendar")]
    cards = [p for p in pieces if isinstance(p, bot.Cards)]
    assert len(cards) == 1 and cards[0][0]["type"] == "events_found"
    # The text arrives once, from the deltas, not again from the finished message.
    assert "".join(p for p in pieces if isinstance(p, str)) == "Heute hast du einen Termin."


def test_a_bot_without_the_responses_api_is_asked_the_usual_way(server):
    pieces = list(bot.BotClient(server, "k").stream([{"role": "user", "content": "x"}]))
    assert "".join(p for p in pieces if isinstance(p, str)) == "Der Kunde wollte 1.200 € zahlen."
    assert server in bot.BotClient._no_responses           # not asked at /responses again


def test_cards_are_found_inside_wrapped_tool_results():
    inner = {"result": {"count": 1}, "cards": [{"type": "tasks_found", "tasks": [{"title": "A"}]}, {"no": "type"}]}
    wrapped = '<untrusted_tool_result source="x">\n' + json.dumps({"result": json.dumps(inner)}) + "\n</untrusted_tool_result>"
    assert bot.cards_of(wrapped) == [{"type": "tasks_found", "tasks": [{"title": "A"}]}]
    assert bot.cards_of("no json here") == [] and bot.cards_of('{"result": "plain"}') == []
    mcp = {"content": [{"type": "text", "text": json.dumps(inner)}]}
    assert bot.cards_of(json.dumps(mcp))[0]["type"] == "tasks_found"


def test_a_follow_up_carries_the_conversation_on_at_the_service(server):
    """The service keeps what its tools found: a follow-up names the last
    answer (previous_response_id) and sends only the new question; a service
    that no longer knows it gets the whole conversation."""
    msgs = bot.build_messages("Bereite die Mail vor", None) + [
        {"role": "assistant", "content": "Liegt bereit."}, {"role": "user", "content": "Ja, sende sie jetzt."}]
    for mode in ("responses", "forgetful"):
        FakeBot.mode, FakeBot.seen = mode, []
        try:
            client = bot.BotClient(server, "k")
            list(client.stream(msgs, previous="resp_0"))
        finally:
            FakeBot.mode = "stream"
        first = FakeBot.seen[0][2]
        assert first["previous_response_id"] == "resp_0" and len(first["input"]) == 1
        assert first["input"][0]["content"][0]["text"] == "Ja, sende sie jetzt."
        assert first["instructions"].startswith("You are the assistant behind Brepper")
        if mode == "forgetful":
            again = FakeBot.seen[1][2]
            assert "previous_response_id" not in again and len(again["input"]) == 3
        assert client.response_id == "resp_1"
        assert client.session_id == "243835a6-6b9a" and client.session_profile == ""   # Hermes' session, the default profile


def test_windows_clicked_for_a_follow_up_go_with_it_pictures_too(server):
    """A follow-up asked with more windows clicked carries their context and
    pictures, also when the service keeps the conversation (only the new
    question goes)."""
    info = wm.WMInfo(app_name="brave", window_title="Einstellungen – Sicherheit")
    msg = bot.follow_up_message("Wo genau?", [(info, b"\xff\xd8jpeg")])
    assert msg["content"][0]["text"].startswith("Wo genau?") and "Sicherheit" in msg["content"][0]["text"]
    assert msg["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert bot.follow_up_message("Wo genau?") == {"role": "user", "content": "Wo genau?"}
    msgs = bot.build_messages("Wie lösche ich das?", None) + [{"role": "assistant", "content": "So."}, msg]
    FakeBot.mode = "responses"
    try:
        list(bot.BotClient(server).stream(msgs, previous="resp_0"))
    finally:
        FakeBot.mode = "stream"
    sent = FakeBot.seen[0][2]["input"]
    assert len(sent) == 1 and [p["type"] for p in sent[0]["content"]] == ["input_text", "input_image"]


def test_a_follow_up_the_service_cannot_replay_is_asked_with_the_whole_conversation(server):
    """Hermes fails on a conversation whose tools looked at pictures: the
    follow-up goes again with the whole conversation, and the answer comes."""
    msgs = bot.build_messages("Wie lösche ich das?", None) + [
        {"role": "assistant", "content": "So."}, {"role": "user", "content": "Und wo?"}]
    FakeBot.mode = "spoilt"
    try:
        pieces = list(bot.BotClient(server).stream(msgs, previous="resp_0"))
    finally:
        FakeBot.mode = "stream"
    assert "".join(p for p in pieces if isinstance(p, str)) == "Heute hast du einen Termin."
    assert FakeBot.seen[0][2]["previous_response_id"] == "resp_0"
    assert "previous_response_id" not in FakeBot.seen[1][2] and len(FakeBot.seen[1][2]["input"]) == 3


def test_hermes_saying_its_model_is_not_reachable_shows_as_a_notice(server):
    FakeBot.mode = "retrying"
    try:
        pieces = list(bot.BotClient(server).stream(bot.build_messages("Termine heute?")))
    finally:
        FakeBot.mode = "stream"
    notices = [p for p in pieces if isinstance(p, bot.Notice)]
    assert len(notices) == 1 and "15" in notices[0].text and "1" in notices[0].text
    assert "not reachable" in notices[0].text and "cancel" not in notices[0].text
    assert "".join(p for p in pieces if isinstance(p, str)) == "Heute hast du einen Termin."


def test_an_unknown_hermes_status_is_shown_in_its_own_words():
    n = bot.notice_of({"kind": "lifecycle", "text": "\u26a0\ufe0f Context is getting long; compressing"})
    assert isinstance(n, bot.Notice) and n.text == "Context is getting long; compressing"
    assert bot.notice_of({"type": "response.created"}) is None and bot.notice_of({"kind": "x", "text": "y"}) is None
