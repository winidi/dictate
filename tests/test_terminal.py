"""Continue in terminal: the command that resumes the bot's own session, and
the terminal window that runs it."""

import claude_code
import terminal


def test_the_commands_resume_the_bots_own_session(monkeypatch):
    monkeypatch.setattr(claude_code, "program", lambda: "/usr/bin/claude")
    assert terminal.claude_command("4f1c-9a") == ["/usr/bin/claude", "--resume", "4f1c-9a"]
    assert terminal.hermes_command("243835a6-6b9a", "ben") == ["hermes", "-p", "ben", "--resume", "243835a6-6b9a"]
    assert terminal.hermes_command("243835a6-6b9a", "default") == ["hermes", "--resume", "243835a6-6b9a"]
    # Whatever a bot sends as its session, it never becomes more than one word.
    assert terminal.claude_command("x; rm -rf ~") == [] and terminal.hermes_command("-p other") == []
    assert terminal.is_here("http://127.0.0.1:8642/p/ben/v1") and not terminal.is_here("http://100.64.0.2:8765/v1")
    assert terminal.profile_of("http://127.0.0.1:8642/p/ben/v1") == "ben"


def test_a_terminal_window_is_found_on_every_system():
    argv, cwd = ["/usr/bin/claude", "--resume", "s1"], "/home/u/.cache/dictate/claude"
    assert terminal.launch_args(argv, cwd, "win32") == argv                 # a console of its own
    npm = [r"C:\Users\Anna Berg\AppData\Roaming\npm\pi.cmd", "--session", "s1"]
    assert terminal.launch_args(npm, cwd, "win32") == ["cmd", "/k", "call"] + npm
    mac = terminal.launch_args(argv, cwd, "darwin")
    assert mac[0] == "osascript" and "cd /home/u/.cache/dictate/claude && /usr/bin/claude --resume s1" in mac[2]
    found = {"konsole": "/usr/bin/konsole", "xterm": "/usr/bin/xterm"}
    assert terminal.launch_args(argv, cwd, "linux", found.get) == ["/usr/bin/konsole", "-e"] + argv
    assert terminal.launch_args(argv, cwd, "linux", {"gnome-terminal": "/g"}.get) == ["/g", "--"] + argv
    assert terminal.launch_args(argv, cwd, "linux", lambda name: None) is None


def test_open_terminal_starts_it_in_the_sessions_folder(monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(terminal, "launch_args", lambda argv, cwd: ["term", "-e"] + argv)
    monkeypatch.setattr(terminal.subprocess, "Popen", lambda args, **kw: started.append((args, kw["cwd"])))
    assert terminal.open_terminal(["claude", "--resume", "s1"], str(tmp_path))
    assert started == [(["term", "-e", "claude", "--resume", "s1"], str(tmp_path))]
    assert not terminal.open_terminal([], str(tmp_path))
    monkeypatch.setattr(terminal, "launch_args", lambda argv, cwd: None)
    assert not terminal.open_terminal(["claude"], str(tmp_path))
