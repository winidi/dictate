"""tailscale_util: reading `tailscale status/serve --json` and the CLI's words."""
import sys
import time
from urllib.parse import parse_qs, urlparse

import tailscale_util as ts

STATUS_RUNNING = {
    "BackendState": "Running",
    "AuthURL": "",
    "TailscaleIPs": ["100.86.123.74", "fd7a:115c:a1e0::2c3b:7b4b"],
    "Self": {"HostName": "DESKTOP-0UE41SJ", "DNSName": "desktop-0ue41sj.tailf0bde1.ts.net.",
             "UserID": 2711359032731756, "TailscaleIPs": ["100.86.123.74"]},
    "MagicDNSSuffix": "tailf0bde1.ts.net",
    "CurrentTailnet": {"Name": "anna@example.com", "MagicDNSSuffix": "tailf0bde1.ts.net", "MagicDNSEnabled": True},
    "User": {"2711359032731756": {"ID": 2711359032731756, "LoginName": "anna@example.com", "DisplayName": "Anna"},
             "7127144215578274": {"ID": 7127144215578274, "LoginName": "ben@example.com"}},
    "Health": [],
}

SERVE = {"TCP": {"8000": {"HTTP": True}, "9000": {"TCPForward": "127.0.0.1:22"}},
         "Web": {"desktop-0ue41sj.tailf0bde1.ts.net:8000": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8000"}}}}}


def test_parse_status_ready():
    s = ts.parse_status(STATUS_RUNNING)
    assert s.ready and s.running and s.magic_dns
    assert s.dns_name == "desktop-0ue41sj.tailf0bde1.ts.net"      # no trailing dot
    assert s.login_name == "anna@example.com"                      # the user of Self, not another one
    assert s.host_name == "DESKTOP-0UE41SJ"


def test_parse_status_not_ready():
    s = ts.parse_status({"BackendState": "NeedsLogin", "AuthURL": "https://login.tailscale.com/a/x", "Self": {}})
    assert not s.ready and s.state == "NeedsLogin" and s.auth_url.endswith("/a/x")
    off = dict(STATUS_RUNNING, CurrentTailnet={"Name": "anna@example.com", "MagicDNSEnabled": False})
    s = ts.parse_status(off)
    assert s.running and not s.magic_dns and not s.ready


def test_status_without_tailscale(monkeypatch):
    monkeypatch.setattr(ts, "find_cli", lambda: None)
    assert ts.status().installed is False


def test_status_daemon_down(monkeypatch):
    monkeypatch.setattr(ts, "find_cli", lambda: "tailscale")
    monkeypatch.setattr(ts, "run", lambda *a, **k: ts.Run(1, "failed to connect to local tailscaled; it doesn't appear to be running"))
    s = ts.status()
    assert s.installed and s.state == "NoDaemon"


def test_status_json_after_warning(monkeypatch):
    import json
    monkeypatch.setattr(ts, "find_cli", lambda: "tailscale")
    monkeypatch.setattr(ts, "run", lambda *a, **k: ts.Run(0, "Warning: client version mismatch\n" + json.dumps(STATUS_RUNNING)))
    assert ts.status().ready


def test_serve_target():
    assert ts.serve_target(SERVE, 8000) == "http://127.0.0.1:8000"
    assert ts.serve_target(SERVE, 8770) is None
    assert ts.serve_target(SERVE, 9000) == ""          # something else, not ours to touch
    assert ts.serve_target({}, 8000) is None and ts.serve_target(None, 8000) is None


def test_classify_serve_output():
    ok = ("Available within your tailnet:\n\nhttp://pc.tail.ts.net:8770/\n|-- proxy http://127.0.0.1:8770\n\n"
          "Serve started and running in the background.\n")
    assert ts.classify_serve_output(ok, True, 0).kind == "ok"
    denied = ("sending serve config: Access denied: serve config denied\n\nUse 'sudo tailscale serve --bg 8770'.\n"
              "To not require root, use 'sudo tailscale set --operator=$USER' once.\n")
    assert ts.classify_serve_output(denied, True, 1).kind == "operator"
    enable = "Serve is not enabled on your tailnet.\nTo enable, visit:\n\n         https://login.tailscale.com/f/serve?node=n123\n"
    r = ts.classify_serve_output(enable, False, None)
    assert r.kind == "enable" and r.url == "https://login.tailscale.com/f/serve?node=n123"
    assert ts.classify_serve_output("", False, None) is None          # still waiting
    assert ts.classify_serve_output("something odd", True, 1).kind == "error"


def test_watch_stops_a_command_that_waits_for_the_browser():
    """`tailscale serve` waits until Serve is enabled; the URL is enough for us."""
    script = ("import sys,time; print('Serve is not enabled on your tailnet.'); print('To enable, visit:'); "
              "print('  https://login.tailscale.com/f/serve?node=abc'); sys.stdout.flush(); time.sleep(60)")
    t = time.monotonic()
    result, _ = ts._watch(["-c", script], sys.executable, 20, ts.classify_serve_output)
    assert result.kind == "enable" and result.url.endswith("node=abc")
    assert time.monotonic() - t < 15


def test_watch_times_out():
    result, _ = ts._watch(["-c", "import time; time.sleep(30)"], sys.executable, 1.0, ts.classify_serve_output)
    assert result is None


def test_find_auth_url():
    out = "\nTo authenticate, visit:\n\n\thttps://login.tailscale.com/a/1a2b3c4d\n\n"
    assert ts.find_auth_url(out) == "https://login.tailscale.com/a/1a2b3c4d"
    assert ts.find_auth_url("nothing here") == ""
    assert ts.needs_all_flags("Error: changing settings via 'tailscale up' requires mentioning all\n"
                              "non-default flags. To proceed, either re-run your command with --reset")


def test_login_process_reports_url():
    script = "print('To authenticate, visit:'); print('  https://login.tailscale.com/a/xyz'); import sys; sys.stdout.flush()"
    seen = []
    lp = ts.LoginProcess(args=("-c", script), cli=sys.executable, on_url=seen.append).start()
    assert lp.done.wait(15)
    assert seen == ["https://login.tailscale.com/a/xyz"] and lp.rc == 0


def test_linux_commands_are_the_official_ones():
    assert ts.LINUX_INSTALL_CMD.startswith("curl -fsSL https://tailscale.com/install.sh | sh")
    assert "--operator=$USER" in ts.LINUX_OPERATOR_CMD
    q = parse_qs(urlparse(ts.PLAY_STORE_URL).query)
    assert q["id"] == ["com.tailscale.ipn"]
