import types

import agent_finder


def fake_get(answers):
    """requests.get that answers per address: status code and models, or raises."""
    def get(url, headers=None, timeout=None):
        key = (url, (headers or {}).get("Authorization", ""))
        if key not in answers:
            raise agent_finder.requests.ConnectionError("nothing there")
        code, models = answers[key]
        return types.SimpleNamespace(status_code=code, json=lambda: {"data": [{"id": m} for m in models]})
    return get


def test_servers_found_here_with_hermes_own_key(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("OTHER=1\nAPI_SERVER_KEY='hk-123'\n")
    monkeypatch.setattr(agent_finder.requests, "get", fake_get({
        ("http://127.0.0.1:8642/v1/models", ""): (401, []),
        ("http://127.0.0.1:8642/v1/models", "Bearer hk-123"): (200, ["hermes-agent"]),
        ("http://127.0.0.1:11434/v1/models", ""): (200, ["gemma4:e2b", "qwen3:8b"]),
    }))
    found = agent_finder.servers(home=tmp_path)
    assert [(s["name"], s["key"], s["model"], s["ok"]) for s in found] == [
        ("Hermes", "hk-123", "hermes-agent", True), ("Ollama", "", "", True)]


def test_a_server_that_wants_a_key_brepper_lacks_is_still_listed(monkeypatch, tmp_path):
    monkeypatch.setattr(agent_finder.requests, "get", fake_get({
        ("http://127.0.0.1:8642/v1/models", ""): (401, []),
    }))
    assert [(s["name"], s["ok"]) for s in agent_finder.servers(home=tmp_path)] == [("Hermes", False)]
    assert agent_finder.hermes_key(tmp_path) == ""


def test_claude_install_command_fits_the_system(monkeypatch):
    monkeypatch.setattr(agent_finder.sys, "platform", "win32")
    assert agent_finder.claude_install_command().startswith("irm ") and agent_finder.claude_install_shell() == "PowerShell"
    monkeypatch.setattr(agent_finder.sys, "platform", "linux")
    assert "install.sh | bash" in agent_finder.claude_install_command()
