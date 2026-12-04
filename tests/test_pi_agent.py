"""Pi as a bot: started lean in RPC mode, its events become text, steps and
cards, a follow-up and "Continue in terminal" carry its session on."""
import json
import sys
import textwrap

import pytest

import bot
import pi_agent
import pie
import terminal

FAKE = textwrap.dedent('''\
    import json, os, sys
    record = json.loads(sys.stdin.readline())
    seen = {"argv": sys.argv[1:], "record": record}
    if "--append-system-prompt" in sys.argv:
        seen["system"] = open(sys.argv[sys.argv.index("--append-system-prompt") + 1], encoding="utf-8").read()
    open(os.environ["FAKE_SEEN"], "a").write(json.dumps(seen) + "\\n")
    out = lambda ev: print(json.dumps(ev), flush=True)
    out({"id": record.get("id"), "type": "response", "command": "prompt", "success": True,
         "data": {"disposition": "started"}})
    if os.environ.get("FAKE_FAIL"):
        out({"type": "message_end", "message": {"role": "assistant", "content": [], "stopReason": "error",
                                                "errorMessage": "No API key for provider"}})
        out({"type": "agent_settled", "aborted": False})
        sys.exit(0)
    cards = json.dumps({"cards": [{"type": "events_found", "events": [{"title": "Sprechstunde",
                                                                       "starts_at": "2026-11-19T09:00:00"}]}]})
    out({"type": "tool_execution_start", "toolCallId": "c1", "toolName": "mcp__yorik__check_calendar", "args": {}})
    out({"type": "tool_execution_end", "toolCallId": "c1", "toolName": "mcp__yorik__check_calendar",
         "result": {"content": [{"type": "text", "text": cards}]}, "isError": False})
    for piece in ("Heute ", "ein Termin."):
        out({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": piece}})
    out({"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "hm"}})
    out({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text",
                                                                              "text": "Heute ein Termin."}]}})
    out({"type": "agent_settled", "aborted": False})
    sys.stdin.read()          # Pi ends with its input
''')


@pytest.fixture
def fake(tmp_path, monkeypatch):
    script = tmp_path / "pi.py"
    script.write_text(FAKE)
    if sys.platform == "win32":
        prog = tmp_path / "pi.cmd"
        prog.write_text(f'@"{sys.executable}" "{script}" %*\n')
    else:
        prog = tmp_path / "pi"
        prog.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        prog.chmod(0o755)
    seen = tmp_path / "seen.jsonl"
    monkeypatch.setenv("FAKE_SEEN", str(seen))
    monkeypatch.setattr(pi_agent, "program", lambda: str(prog))
    monkeypatch.setattr(pi_agent, "WORK_DIR", tmp_path / "work")
    return lambda: [json.loads(x) for x in seen.read_text().splitlines()]


def test_pi_answers_with_steps_cards_and_text_and_carries_its_session_on(fake):
    msgs = bot.build_messages("Termine heute?", None, b"\xff\xd8jpeg")
    client = pi_agent.PiClient({"pi_enabled": True, "pi_model": "local/qwen3.8-27b"}, "medium")
    pieces = list(client.stream(msgs))
    assert [p for p in pieces if isinstance(p, bot.Progress)] == [bot.Progress("yorik: check_calendar")]
    assert [p for p in pieces if isinstance(p, bot.Cards)][0][0]["type"] == "events_found"
    assert "".join(p for p in pieces if isinstance(p, str)) == "Heute ein Termin."      # once, no thinking
    session = client.response_id
    assert len(session) == 36 and not list(pi_agent.WORK_DIR.glob("system-*"))

    run = fake()[0]
    argv = run["argv"]
    assert argv[:2] == ["--mode", "rpc"] and argv[argv.index("--session-id") + 1] == session
    assert "--no-tools" in argv and "--no-mcp" in argv and "--no-context-files" in argv     # lean
    assert argv[argv.index("--thinking") + 1] == "medium" and argv[argv.index("--model") + 1] == "local/qwen3.8-27b"
    assert run["system"].startswith("You are the assistant behind Brepper") and bot.CARDS_NOTE in run["system"]
    assert run["record"]["message"] == "Termine heute?"
    assert run["record"]["images"][0]["mimeType"] == "image/jpeg"

    msgs += [{"role": "assistant", "content": "Heute ein Termin."}, {"role": "user", "content": "Und morgen?"}]
    list(pi_agent.PiClient({"pi_own_setup": True}, "none").stream(msgs, previous=session))
    again = fake()[1]
    assert again["argv"][again["argv"].index("--session-id") + 1] == session
    assert again["record"]["message"] == "Und morgen?"
    assert "--no-builtin-tools" in again["argv"] and "--no-mcp" not in again["argv"]    # their own setup
    assert again["argv"][again["argv"].index("--thinking") + 1] == "off"
    assert terminal.pi_command(session) == [pi_agent.program(), "--session", session]


def test_pi_says_what_went_wrong(fake, monkeypatch):
    monkeypatch.setenv("FAKE_FAIL", "1")
    client = pi_agent.PiClient({}, "")
    with pytest.raises(RuntimeError, match="No API key"):
        list(client.stream(bot.build_messages("Hallo", None)))
    assert client.response_id == ""


def test_pi_is_a_piece_of_ask_your_bot_when_switched_on_and_installed(monkeypatch):
    monkeypatch.setattr(pi_agent, "program", lambda: "/usr/bin/pi")
    cfg = {"bot_url": "http://x/v1", "pi_enabled": True, "pie_slots": ["", "", pie.CLEAN_ID, pie.ASK_ID]}
    assert pie.ASK_PI_ID not in [c["id"] for c in pie.catalog(cfg)]
    ask = pie.ring(cfg)[pie.LEFT]
    assert [c["id"] for c in ask["children"]] == [pie.BACKEND_BOT, pie.BACKEND_PI]
    assert pie.backend_of({"id": pie.ASK_ID, "choices": [pie.BACKEND_PI, "effort:high"]}) == ("pi", "high", "")
    assert pie.backend_of({"id": pie.ASK_PI_ID, "choice": "effort:none"}) == ("pi", "none", "")
    # Pi alone: its arcs at once, and it is the one asked.
    alone = next(c for c in pie.catalog({"pi_enabled": True}) if c["id"] == pie.ASK_ID)
    assert alone["backend"] == "pi" and pie.backend_of(dict(alone, choice="effort:low")) == ("pi", "low", "")
