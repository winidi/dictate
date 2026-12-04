"""Claude Code as a second bot: the program is started lean, its stream
becomes text, steps and cards, a follow-up resumes its session."""
import json
import os
import sys
import textwrap

import pytest

import bot
import claude_code

FAKE = textwrap.dedent('''\
    import json, os, sys
    seen = {"argv": sys.argv[1:], "stdin": sys.stdin.read(), "key": os.environ.get("ANTHROPIC_API_KEY")}
    if "--system-prompt-file" in sys.argv:
        seen["system"] = open(sys.argv[sys.argv.index("--system-prompt-file") + 1], encoding="utf-8").read()
    open(os.environ["FAKE_SEEN"], "a").write(json.dumps(seen) + "\\n")
    if os.environ.get("FAKE_DENY"):
        print(json.dumps({"type": "result", "is_error": False, "result": "Das Werkzeug ist nicht freigegeben.",
                          "session_id": "s2", "permission_denials": [
                              {"tool_name": "mcp__claude_ai_Gmail__create_draft", "tool_input": {}},
                              {"tool_name": "mcp__claude_ai_Gmail__create_draft", "tool_input": {}},
                              {"tool_name": "Bash", "tool_input": {}}]}))
        sys.exit(0)
    if os.environ.get("FAKE_FAIL"):
        print(json.dumps({"type": "result", "is_error": True, "result": "Not logged in", "session_id": "s0"}))
        sys.exit(0)
    cards = json.dumps({"result": {"events": []}, "cards": [{"type": "events_found",
                        "events": [{"title": "Sprechstunde", "starts_at": "2026-11-19T09:00:00"}]}]})
    for ev in (
        {"type": "system", "subtype": "init"},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "mcp__yorik__check_calendar",
                                                       "input": {}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": [{"type": "text",
                                                                                       "text": cards}]}]}},
        {"type": "stream_event", "event": {"type": "content_block_delta",
                                           "delta": {"type": "text_delta", "text": "Heute "}}},
        {"type": "stream_event", "event": {"type": "content_block_delta",
                                           "delta": {"type": "text_delta", "text": "ein Termin."}}},
        {"type": "result", "is_error": False, "result": "Heute ein Termin.", "session_id": "sess-1",
         "duration_ms": 5},
    ):
        print(json.dumps(ev), flush=True)
''')


@pytest.fixture
def fake(tmp_path, monkeypatch):
    script = tmp_path / "claude.py"
    script.write_text(FAKE)
    if sys.platform == "win32":
        prog = tmp_path / "claude.cmd"
        prog.write_text(f'@"{sys.executable}" "{script}" %*\n')
    else:
        prog = tmp_path / "claude"
        prog.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        prog.chmod(0o755)
    seen = tmp_path / "seen.jsonl"
    monkeypatch.setenv("FAKE_SEEN", str(seen))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-would-be-billed")
    monkeypatch.setattr(claude_code, "program", lambda: str(prog))
    monkeypatch.setattr(claude_code, "WORK_DIR", tmp_path / "work")
    mcp = tmp_path / "claude-mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {"yorik": {"type": "http", "url": "http://127.0.0.1:8000/mcp"}}}))
    monkeypatch.setattr(claude_code, "MCP_FILE", mcp)
    return lambda: [json.loads(x) for x in seen.read_text().splitlines()]


def test_claude_code_answers_with_steps_cards_and_text_and_resumes(fake):
    msgs = bot.build_messages("Termine heute?", None, b"\xff\xd8jpeg")
    client = claude_code.ClaudeCodeClient({"claude_code_enabled": True}, "medium")
    pieces = list(client.stream(msgs))
    assert [p for p in pieces if isinstance(p, bot.Progress)] == [bot.Progress("yorik: check_calendar")]
    cards = [p for p in pieces if isinstance(p, bot.Cards)]
    assert cards and cards[0][0]["type"] == "events_found"
    assert "".join(p for p in pieces if isinstance(p, str)) == "Heute ein Termin."      # the deltas, once
    assert client.response_id == "sess-1"
    assert not list(claude_code.WORK_DIR.glob("system-*"))       # the instructions file goes with the turn

    run = fake()[0]
    argv = run["argv"]
    assert run["key"] is None                                     # the subscription, not a billed key
    assert argv[argv.index("--setting-sources") + 1] == ""        # none of the user's MCP servers, plugins, skills
    assert "--strict-mcp-config" in argv and argv[argv.index("--mcp-config") + 1] == str(claude_code.MCP_FILE)
    assert argv[argv.index("--allowedTools") + 1] == "WebSearch,WebFetch,mcp__yorik"
    assert argv[argv.index("--tools") + 1] == "WebSearch,WebFetch"
    assert argv[argv.index("--effort") + 1] == "medium" and "--resume" not in argv
    system = run["system"]                                         # a file: cmd.exe would cut it at a line break
    assert system.startswith("You are the assistant behind Brepper") and bot.CARDS_NOTE in system
    sent = json.loads(run["stdin"])["message"]["content"]
    assert sent[0] == {"type": "text", "text": "Termine heute?"}
    assert sent[1]["type"] == "image" and sent[1]["source"]["media_type"] == "image/jpeg"

    # The follow-up carries on in the same session with only the new question.
    msgs += [{"role": "assistant", "content": "Heute ein Termin."}, {"role": "user", "content": "Und morgen?"}]
    list(claude_code.ClaudeCodeClient({}, "").stream(msgs, previous="sess-1"))
    again = fake()[1]
    assert again["argv"][again["argv"].index("--resume") + 1] == "sess-1"
    assert json.loads(again["stdin"])["message"]["content"] == [{"type": "text", "text": "Und morgen?"}]


def test_with_the_users_own_setup_claude_brings_their_connectors_and_asks_for_each_tool(fake, monkeypatch):
    """Switched to the user's own setup, Claude Code gets their connectors,
    skills and settings but still no tool that changes this computer; a
    connector tool not allowed yet comes back as a card to allow it."""
    cfg = {"claude_code_enabled": True, "claude_code_own_setup": True,
           "claude_code_allowed_tools": ["mcp__claude_ai_Google_Calendar__list_events", "Bash", 7]}
    monkeypatch.setenv("FAKE_DENY", "1")
    pieces = list(claude_code.ClaudeCodeClient(cfg, "", allow_once=["mcp__claude_ai_Drive__search"])
                  .stream(bot.build_messages("Antworte auf die Mail", None)))
    run = fake()[0]
    argv = run["argv"]
    assert claude_code.ALLOW_NOTE in run["system"]
    assert argv[argv.index("--setting-sources") + 1] == "user"
    assert "--strict-mcp-config" not in argv and "--disable-slash-commands" not in argv
    assert argv[argv.index("--tools") + 1] == "WebSearch,WebFetch,Skill"           # no Bash, no Edit
    assert argv[argv.index("--allowedTools") + 1] == ("WebSearch,WebFetch,Skill,mcp__yorik,"
                                                       "mcp__claude_ai_Google_Calendar__list_events,"
                                                       "mcp__claude_ai_Drive__search")
    assert "".join(p for p in pieces if isinstance(p, str)) == "Das Werkzeug ist nicht freigegeben."
    card = [p for p in pieces if isinstance(p, bot.Cards)][0][0]
    assert card["type"] == "confirm" and card["text"] == "Gmail: create draft"      # once, and no Bash
    assert [a["allow"] for a in card["actions"]] == [["mcp__claude_ai_Gmail__create_draft"]] * 2
    assert [a["always"] for a in card["actions"]] == [False, True]

    # Lean, as before, Claude Code is never asked to use more: no card.
    pieces = list(claude_code.ClaudeCodeClient({"claude_code_allowed_tools": ["mcp__x__y"]}, "")
                  .stream(bot.build_messages("Hallo", None)))
    assert not [p for p in pieces if isinstance(p, bot.Cards)]
    argv = fake()[1]["argv"]
    assert argv[argv.index("--allowedTools") + 1] == "WebSearch,WebFetch,mcp__yorik"


def test_claude_code_says_what_went_wrong(fake, monkeypatch):
    monkeypatch.setenv("FAKE_FAIL", "1")
    with pytest.raises(RuntimeError, match="Not logged in"):
        list(claude_code.ClaudeCodeClient({}, "").stream(bot.build_messages("Hallo", None)))


def test_claude_alone_is_asked_through_ask_your_bot(monkeypatch):
    """Claude Code without a bot service (as on a fresh Windows PC): "Ask your
    bot" is there, goes to Claude, and its arcs start with Claude's model."""
    import pie
    monkeypatch.setattr(claude_code, "program", lambda: "/usr/bin/claude")
    entries = {c["id"]: c for c in pie.catalog({"claude_code_enabled": True}, modes=[])}
    assert pie.ASK_CLAUDE_ID not in entries
    ask = entries[pie.ASK_ID]
    assert ask["backend"] == "claude" and ask["children"][0]["id"] == "model:fable"
    assert pie.backend_of(dict(ask, choices=["model:haiku", "effort:low"])) == ("claude", "low", "haiku")
    assert pie.ASK_ID in pie.slot_ids({"claude_code_enabled": True}, modes=[])     # placed by default
    monkeypatch.setattr(claude_code, "program", lambda: "")
    ask = next(c for c in pie.catalog({"claude_code_enabled": True}, modes=[]) if c["id"] == pie.ASK_ID)
    assert ask.get("setup")                              # not installed: nothing to ask yet


def test_ask_your_bot_splits_into_local_and_claude_while_claude_has_no_place(monkeypatch):
    import pie
    monkeypatch.setattr(claude_code, "program", lambda: "/usr/bin/claude")
    monkeypatch.setattr(pie, "modes_for", lambda cfg: [])
    levels = [lvl for lvl, _ in bot.REASONING_CHOICES]
    cfg = {"claude_code_enabled": True, "bot_url": "http://bot"}
    ask = next(m for m in pie.ring(cfg) if m and m["id"] == pie.ASK_ID)
    assert [c["id"] for c in ask["children"]] == [pie.BACKEND_BOT, pie.BACKEND_CLAUDE]
    local, claude = ask["children"]
    assert [c["id"] for c in local["children"]] == levels                     # Local, then how long to think
    assert [c["id"] for c in claude["children"]] == ["model:fable", "model:opus", "model:sonnet", "model:haiku"]
    assert [c["id"] for c in claude["children"][1]["children"]] == ["effort:low", "effort:medium", "effort:high",
                                                                     "effort:max"]
    picks = lambda *ids: dict(ask, choices=list(ids))
    assert pie.backend_of(picks(pie.BACKEND_CLAUDE, "model:opus", "effort:max")) == ("claude", "max", "opus")
    assert pie.backend_of(picks(pie.BACKEND_CLAUDE)) == ("claude", "", "")      # released on the first ring
    assert pie.backend_of(picks(pie.BACKEND_BOT, "high")) == ("bot", "high", "")
    assert pie.backend_of(ask) == ("bot", "", "")                     # the place itself, not out on the arcs: the bot
    # A circle saved with "Ask Claude" on a place of its own gets "Ask your bot" there.
    cfg["pie_slots"] = [pie.ASK_CLAUDE_ID, "", pie.CLEAN_ID, ""]
    assert pie.slot_ids(cfg)[0] == pie.ASK_ID
    cfg["pie_slots"] = [pie.ASK_CLAUDE_ID, "", pie.CLEAN_ID, pie.ASK_ID]
    assert pie.slot_ids(cfg) == ["", "", pie.CLEAN_ID, pie.ASK_ID]
    # Claude off: no split.
    ask = next(m for m in pie.ring({"bot_url": "http://bot"}) if m and m["id"] == pie.ASK_ID)
    assert [c["id"] for c in ask["children"]] == levels


def test_the_pointer_goes_out_ring_by_ring_and_back_in_lets_go(monkeypatch):
    import math
    import pie
    tree = [{"name": "Local", "children": [{}, {}, {}, {}]},
            {"name": "Claude", "children": [{"children": [{}, {}, {}, {}]} for _ in range(4)]}]
    t = pie.GestureTracker(lambda seg: None)
    t.start(4, subs={3: tree})                             # the place on the left (9 o'clock)

    def go(angle, level):
        """Absolute pointer position: angle clockwise from 12 o'clock, in the middle of a ring."""
        r = pie.SUB_ZONE + 5 if level is None else sum(pie.arc_ring(level)) / 2
        a = math.radians(angle)
        t.abs_move(math.sin(a) * r, -math.cos(a) * r)
    t.abs_move(0, 0)                                        # the origin
    go(290, 0)                                              # upper half of the left place: Claude
    assert t.segment == 3 and t.path == [1]
    go(232, 1)                                              # first ring keeps Claude, second: Fable
    assert t.path == [1, 0]
    go(310, 2)                                              # third ring: the last level
    assert t.path == [1, 0, 3]
    go(310, 5)                                              # further out than the rings: still the last
    assert t.path == [1, 0, 3]
    go(250, 0)                                              # back to the first ring: Local, the rest let go
    assert t.path == [0]
    go(300, 2)                                              # Local has one ring only: its levels
    assert t.path == [0, 3]
    t.abs_move(0, 0)
    assert t.segment is None and t.path == []
