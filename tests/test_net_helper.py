"""The built-in network: net_helper (codes, the helper process) and
phone_link's built-in mode, with a fake dictate-net that speaks the same
JSON lines (tests/fake_dictate_net.py)."""
import json
import socket
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

import net_helper
import phone_link
from server.tokens import TokenStore

FAKE = [sys.executable, str(Path(__file__).with_name("fake_dictate_net.py"))]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def query(code):
    return {k: v[0] for k, v in parse_qs(urlparse(code.replace("dictate://", "http://", 1)).query).items()}


# --- codes -------------------------------------------------------------------------

def test_join_code_carries_network_key_server_token():
    code = net_helper.join_code("https://hs.example.com", "hskey-auth-x", "http://dictate-pc.hs.example:8000",
                                "dk_a", "Mein PC")
    assert code.startswith("dictate://join?") and "+" not in code
    assert query(code) == {"control": "https://hs.example.com", "key": "hskey-auth-x",
                           "server": "http://dictate-pc.hs.example:8000", "token": "dk_a", "name": "Mein PC"}


def test_join_code_for_tailscale_has_no_key():
    q = query(net_helper.join_code("", "", "http://dictate-pc.tail1.ts.net:8000", "dk_a", "PC"))
    assert q["control"] == net_helper.TAILSCALE_CONTROL and "key" not in q


def test_join_code_pins_the_pc_node_key():
    pin = "nodekey:" + "0f" * 32
    code = net_helper.join_code("https://hs.example.com", "hskey-auth-x", "http://dictate-pc.x:8000", "dk_a", "PC",
                                pin=pin)
    assert query(code)["pin"] == pin
    assert net_helper.parse_join(code).pin == pin
    assert "pin" not in query(net_helper.join_code("https://hs.example.com", "k", "http://x:1", "t", "PC"))


def test_join_code_pins_the_pc_certificate():
    fp = "sha256:" + "a1" * 32
    code = net_helper.join_code("https://hs.example.com", "k", "https://dictate-pc.x:8443", "dk_a", "PC",
                                pin="nodekey:" + "0f" * 32, tls=fp)
    q = query(code)
    assert q["tls"] == fp and q["server"] == "https://dictate-pc.x:8443"
    info = net_helper.parse_join(code)
    assert info.tls == fp and info.server == "https://dictate-pc.x:8443"
    assert net_helper.parse_join(code.replace("sha256%3Aa1", "SHA256%3AA1")).tls == fp
    plain = net_helper.join_code("https://hs.example.com", "k", "http://x:1", "t", "PC")
    assert "tls" not in query(plain) and net_helper.parse_join(plain).tls == ""


def test_parse_join_and_control_check():
    info = net_helper.parse_join("dictate://join?control=https%3A%2F%2Fhs.example.com&key=hskey-1&server=http%3A%2F%2Fx%3A1&token=dk_1")
    assert (info.control, info.key, info.server, info.token) == ("https://hs.example.com", "hskey-1", "http://x:1", "dk_1")
    assert net_helper.parse_join("https://hs.example.com/").control == "https://hs.example.com"
    assert net_helper.parse_join("http://127.0.0.1:18080").control == "http://127.0.0.1:18080"
    for bad in ("http://hs.example.com", "dictate://setup?server=x&token=y", "ftp://x", "dictate://join?key=k"):
        with pytest.raises(ValueError):
            net_helper.parse_join(bad)


def test_key_errors():
    assert net_helper.is_key_error("invalid pre auth key")
    assert net_helper.is_key_error("authkey <redacted> used")
    assert net_helper.is_key_error("handling register with auth key: failed to parse auth-key: key too short")
    assert not net_helper.is_key_error("connection refused")


# --- the helper process ----------------------------------------------------------------

def test_helper_runs_key_goes_through_environment(tmp_path, monkeypatch):
    rec = tmp_path / "rec.json"
    monkeypatch.setenv("FAKE_NET_RECORD", str(rec))
    monkeypatch.setenv("TS_AUTHKEY", "stray-key-from-the-environment")
    events = []
    h = net_helper.NetHelper(FAKE, tmp_path / "state", "dictate-pc", "https://hs.example.com", 8000, 8000,
                             auth_key="hskey-secret", on_event=events.append)
    h.start()
    try:
        st = h.wait_settled(15)
        assert st.state == "running" and st.name == "dictate-pc.tail-test.ts.net" and st.ips == ["100.64.0.9"]
        assert st.tailscale_version == "v0.0.0"
        r = json.loads(rec.read_text())
        assert r["key"] == "hskey-secret"
        assert "hskey-secret" not in " ".join(r["argv"])            # never on the command line
        assert "--control-url" in r["argv"]
        assert "--tls-port" not in r["argv"] and st.tls_fingerprint == ""     # not asked for: no TLS port
        assert net_helper.registered(tmp_path / "state")
    finally:
        h.stop()
    assert not h.alive
    assert any(e.get("event") == "stopped" for e in events)


def test_helper_reports_the_tls_fingerprint(tmp_path, monkeypatch):
    rec = tmp_path / "rec.json"
    monkeypatch.setenv("FAKE_NET_RECORD", str(rec))
    events = []
    h = net_helper.NetHelper(FAKE, tmp_path / "state", "dictate-pc", "https://hs.example.com", 8000, 8000,
                             on_event=events.append, tls_port=8443)
    h.start()
    try:
        st = h.wait_settled(15)
        assert st.state == "running"
        assert st.tls_fingerprint == "sha256:" + "cd" * 32 and st.tls_port == 8443
        argv = json.loads(rec.read_text())["argv"]
        assert argv[argv.index("--tls-port") + 1] == "8443"
        assert [e["event"] for e in events if e.get("event") in ("tls", "running")] == ["tls", "running"]
    finally:
        h.stop()


def test_helper_ignores_a_malformed_fingerprint(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_NET_TLS", "bad")
    h = net_helper.NetHelper(FAKE, tmp_path / "state", "pc", "", 8000, 8000, tls_port=8443)
    h.start()
    try:
        st = h.wait_settled(15)
        assert st.state == "running" and st.tls_fingerprint == "" and st.tls_port == 0
    finally:
        h.stop()


def test_helper_stray_ts_authkey_is_not_passed(tmp_path, monkeypatch):
    rec = tmp_path / "rec.json"
    monkeypatch.setenv("FAKE_NET_RECORD", str(rec))
    monkeypatch.setenv("DICTATE_NET_AUTHKEY", "stray")
    h = net_helper.NetHelper(FAKE, tmp_path / "state", "pc", "", 8000, 8000)
    h.start()
    try:
        h.wait_settled(15)
        assert json.loads(rec.read_text())["key"] == ""
    finally:
        h.stop()


def test_helper_login_then_running(tmp_path, monkeypatch):
    done = tmp_path / "login-done"
    monkeypatch.setenv("FAKE_NET_MODE", "login")
    monkeypatch.setenv("FAKE_NET_LOGIN_DONE", str(done))
    h = net_helper.NetHelper(FAKE, tmp_path / "state", "pc", "", 8000, 8000)
    h.start()
    try:
        st = h.wait_settled(15)
        assert st.state == "login" and st.login_url == "https://login.tailscale.com/a/abc123"
        done.write_text("x")
        assert h.wait_for(lambda s: s.state == "running", 15)
        assert h.snapshot().login_url == ""
    finally:
        h.stop()


def test_helper_bad_key_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_NET_MODE", "badkey")
    h = net_helper.NetHelper(FAKE, tmp_path / "state", "pc", "https://hs.example.com", 8000, 8000, auth_key="nope")
    h.start()
    try:
        st = h.wait_settled(15)
        assert st.state == "error" and "invalid" in st.error
    finally:
        h.stop()


# --- phone_link, built-in mode ----------------------------------------------------------

class FakeRecognizer:
    num_threads = 2

    def is_ready(self):
        return True

    def transcribe(self, audio):
        return "hallo"


@pytest.fixture
def builtin(tmp_path, monkeypatch):
    import local_stt
    monkeypatch.setattr(local_stt, "get_recognizer", lambda n=4: FakeRecognizer())
    monkeypatch.setattr(local_stt, "model_installed", lambda model="": True)
    monkeypatch.setattr(local_stt, "LocalRecognizer", lambda n: FakeRecognizer())
    monkeypatch.setattr(net_helper, "find_helper", lambda cfg=None: FAKE)
    monkeypatch.setattr(phone_link, "NET_WAIT_S", 15.0)
    acc = phone_link.PhoneAccess({"phone_port": free_port()}, store=TokenStore(tmp_path / "t.json"))
    acc.net_state_dir = tmp_path / "net"
    yield acc
    acc.stop()


def test_builtin_needs_a_choice_first(builtin):
    builtin.cfg["phone_net"] = phone_link.MODE_BUILTIN
    r = builtin.ensure()
    assert not r.ok and r.code == "netsetup"


def test_builtin_headscale_runs_and_code_is_a_join_code(builtin, monkeypatch, tmp_path):
    rec = tmp_path / "rec.json"
    monkeypatch.setenv("FAKE_NET_RECORD", str(rec))
    with pytest.raises(ValueError):
        builtin.net_setup("https://hs.example.com")                  # a Headscale needs a key for the PC
    builtin.net_setup("https://hs.example.com", pc_key="hskey-pc", phone_key="hskey-phone")
    steps = []
    r = builtin.ensure(steps.append)
    assert r.ok, r
    assert steps == ["net", "server", "connect", "selfcheck"]
    started = json.loads(rec.read_text())
    assert started["key"] == "hskey-pc"
    assert started["argv"][started["argv"].index("--tls-port") + 1] == str(net_helper.DEFAULT_TLS_PORT)
    host = phone_link.node_hostname()
    assert builtin.url == f"http://{host}.tail-test.ts.net:{r.port}"
    name, token = builtin.pending_phone()
    q = query(builtin.code_for(token))
    # The helper's TLS port listens: the phone gets the https address and pins the certificate.
    assert q == {"control": "https://hs.example.com", "key": "hskey-phone",
                 "server": f"https://{host}.tail-test.ts.net:8443", "token": token, "name": host,
                 "pin": "nodekey:" + "ab" * 32, "tls": "sha256:" + "cd" * 32}
    # Again: nothing restarts, and the PC key is not sent a second time.
    rec.unlink()
    assert builtin.ensure().ok and not rec.exists()
    # Restart: the node is registered now and starts without a key.
    builtin.stop()
    assert not builtin.on and builtin.net is None
    assert builtin.ensure().ok
    assert json.loads(rec.read_text())["key"] == ""


def test_builtin_code_stays_plain_without_a_tls_port(builtin, monkeypatch):
    monkeypatch.setenv("FAKE_NET_TLS", "off")          # its TLS port did not come up
    builtin.net_setup("https://hs.example.com", pc_key="hskey-pc", phone_key="hskey-phone")
    assert builtin.ensure().ok
    _, token = builtin.pending_phone()
    q = query(builtin.code_for(token))
    assert q["server"] == builtin.url and builtin.url.startswith("http://") and "tls" not in q
    assert q["pin"] == "nodekey:" + "ab" * 32


def test_builtin_tailscale_login_flow(builtin, monkeypatch, tmp_path):
    done = tmp_path / "login-done"
    monkeypatch.setenv("FAKE_NET_MODE", "login")
    monkeypatch.setenv("FAKE_NET_LOGIN_DONE", str(done))
    builtin.net_setup("")
    r = builtin.ensure()
    assert not r.ok and r.code == "login" and r.url.startswith("https://login.tailscale.com/a/")
    done.write_text("x")
    r = builtin.ensure()                       # the same helper keeps waiting; no second start
    assert r.ok, r
    _, token = builtin.pending_phone()
    q = query(builtin.code_for(token))
    assert q["control"] == net_helper.TAILSCALE_CONTROL and "key" not in q


def test_builtin_bad_key_is_reported_and_forgotten(builtin, monkeypatch):
    monkeypatch.setenv("FAKE_NET_MODE", "badkey")
    builtin.net_setup("https://hs.example.com", pc_key="wrong")
    r = builtin.ensure()
    assert not r.ok and r.code == "netkey" and "invalid" in r.detail
    assert builtin.net is None                 # not left retrying the key forever


def test_builtin_forget_signs_out_and_deletes_state(builtin):
    builtin.net_setup("https://hs.example.com", pc_key="hskey-pc")
    assert builtin.ensure().ok
    assert net_helper.registered(builtin.net_state_dir)
    builtin.net_forget()
    assert not net_helper.registered(builtin.net_state_dir) and not builtin.on
    assert builtin.ensure().code == "netsetup"


def test_switching_network_drops_the_old_node(builtin):
    builtin.net_setup("https://hs.example.com", pc_key="hskey-pc")
    assert builtin.ensure().ok
    builtin.net_setup("")                      # to Tailscale: the Headscale node is gone
    assert not net_helper.registered(builtin.net_state_dir)


def test_system_mode_is_unchanged(builtin):
    assert builtin.mode == phone_link.MODE_SYSTEM
    _, token = builtin.pending_phone()
    builtin.url, builtin.pc_name = "http://pc.example.ts.net:8000", "PC"
    assert builtin.code_for(token).startswith("dictate://setup?")


# --- anonymous registration (dictate-register) ----------------------------------------

class FakeRegister:
    """The registration service's three calls, on 127.0.0.1."""

    def __init__(self):
        import http.server
        import threading
        self.calls, self.n = [], 0
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"null")
                outer.calls.append((self.path, body))
                outer.n += 1
                if self.path == "/v1/register":
                    code, out = 201, {"control_url": "http://127.0.0.1:18080", "account": "d-abc",
                                      "account_secret": "s3cret", "pc_key": "hskey-auth-pc",
                                      "phone_key": "hskey-auth-phone1",
                                      "phone_key_expires": "2000-01-01T00:00:00Z"}   # already expired
                elif self.path == "/v1/phone-key":
                    ok = body == {"account": "d-abc", "account_secret": "s3cret"}
                    code, out = (200, {"phone_key": f"hskey-auth-phone{outer.n}",
                                       "expires": "2999-01-01T00:00:00Z"}) if ok else (403, {"error": "unknown account"})
                elif self.path == "/v1/forget":
                    code, out = 204, None
                else:
                    code, out = 404, {"error": "no"}
                data = json.dumps(out).encode() if out is not None else b""
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


@pytest.fixture
def fake_register():
    f = FakeRegister()
    yield f
    f.close()


def test_register_refuses_plain_http_elsewhere():
    with pytest.raises(ValueError):
        net_helper.register("http://register.example.com")


def test_expired():
    assert net_helper.expired("2000-01-01T00:00:00Z")
    assert not net_helper.expired("2999-01-01T00:00:00Z")
    assert not net_helper.expired("")


def test_builtin_registers_anonymously_and_pins(builtin, fake_register, monkeypatch, tmp_path):
    rec = tmp_path / "rec.json"
    monkeypatch.setenv("FAKE_NET_RECORD", str(rec))
    builtin.net_register(fake_register.url)
    assert builtin.cfg["net_account"] == "d-abc" and builtin.control_url == "http://127.0.0.1:18080"
    r = builtin.ensure()
    assert r.ok, r
    started = json.loads(rec.read_text())
    assert started["key"] == "hskey-auth-pc" and started["control"] == "http://127.0.0.1:18080"
    assert "dictate-pc" in started["argv"]                 # generic name, not this PC's name
    _, token = builtin.pending_phone()
    q = query(builtin.code_for(token))
    # the registration's phone key had expired: a fresh one was fetched with the account secret
    assert q["key"] == "hskey-auth-phone2" and q["pin"] == "nodekey:" + "ab" * 32
    assert q["control"] == "http://127.0.0.1:18080" and q["token"] == token
    assert fake_register.calls[1] == ("/v1/phone-key", {"account": "d-abc", "account_secret": "s3cret"})
    # still valid: no new request
    query(builtin.code_for(token))
    assert len(fake_register.calls) == 2
    # the code shown again (the dialog opened again): a fresh key, the old one may be used
    query(builtin.code_for(token, fresh=True))
    assert len(fake_register.calls) == 3 and fake_register.calls[2][0] == "/v1/phone-key"
    # leaving the network deletes the account on the server too
    builtin.net_forget()
    assert fake_register.calls[-1] == ("/v1/forget", {"account": "d-abc", "account_secret": "s3cret"})
    assert "net_account" not in builtin.cfg
