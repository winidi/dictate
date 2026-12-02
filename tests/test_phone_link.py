"""phone_link: the setup code, phone tokens, the in-process server, and step 2
with Tailscale replaced by stand-ins."""
import socket
import time
from urllib.parse import parse_qs, urlparse

import pytest

import phone_link
import tailscale_util as ts
from server.tokens import TokenStore

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")
requests = pytest.importorskip("requests")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# --- small pieces ---------------------------------------------------------------

def test_setup_code_is_what_the_phone_parses():
    code = phone_link.setup_code("http://pc.tailf0bde1.ts.net:8000", "dk_a-b_c", "Mein PC")
    assert code.startswith("dictate://setup?")
    assert "+" not in code and "%20" in code          # the app reads "+" literally
    q = parse_qs(urlparse(code.replace("dictate://", "http://", 1)).query)
    assert q == {"server": ["http://pc.tailf0bde1.ts.net:8000"], "token": ["dk_a-b_c"], "name": ["Mein PC"]}


def test_unique_name():
    assert phone_link.unique_name([], "Handy") == "Handy"
    assert phone_link.unique_name(["Handy", "Handy 2"], "Handy") == "Handy 3"
    assert phone_link.unique_name(["x"], "  ") == "Handy"


def test_port_free():
    port = free_port()
    assert phone_link.port_free(port)
    with socket.socket() as s:
        s.bind(("127.0.0.1", port))
        s.listen(1)
        assert not phone_link.port_free(port)


# --- tokens -----------------------------------------------------------------------

def test_token_use_is_noted_and_seen_by_other_processes(tmp_path):
    a = TokenStore(tmp_path / "t.json")
    b = TokenStore(tmp_path / "t.json")              # e.g. the CLI next to the running app
    token = a.add("Handy", kind="phone")
    assert b.lookup(token) == "Handy"                # read again because the file changed
    assert a.used(token) is None
    now = time.time()
    b.touch(token, now=now)
    assert a.used(token)
    first = a.used(token)
    b.touch(token, now=now + 5)                      # within USED_EVERY_S: not written again
    assert a.used(token) == first
    b.touch(token, now=now + 3600)
    assert a.used(token) != first
    a.remove("Handy")
    assert b.lookup(token) is None                   # revoked at once


def test_phone_tokens(tmp_path):
    acc = phone_link.PhoneAccess({}, store=TokenStore(tmp_path / "t.json"))
    name, token = acc.pending_phone("Handy")
    assert name == "Handy"
    assert acc.pending_phone("Handy") == (name, token)     # reopening the window reuses the unscanned code
    acc.store.touch(token)
    name2, token2 = acc.pending_phone("Handy")
    assert name2 == "Handy 2" and token2 != token
    assert acc.rename(token2, "Handy") == "Handy 2"        # taken: stays unique
    assert acc.rename(token2, "Annas Pixel") == "Annas Pixel"
    phones = acc.phones()
    assert [p["name"] for p in phones] == ["Handy", "Annas Pixel"]
    assert phones[0]["used"] and not phones[1]["used"]
    assert acc.phones_in_use()
    acc.remove("Handy")
    assert acc.store.lookup(token) is None


# --- the server in this process ------------------------------------------------------

class FakeRecognizer:
    num_threads = 2

    def is_ready(self):
        return True

    def transcribe(self, audio):
        return "hallo"


@pytest.fixture
def fake_model(monkeypatch):
    import local_stt
    monkeypatch.setattr(local_stt, "get_recognizer", lambda n=4: FakeRecognizer())
    monkeypatch.setattr(local_stt, "model_installed", lambda model="": True)
    monkeypatch.setattr(local_stt, "LocalRecognizer", lambda n: FakeRecognizer())


def test_phone_server_serves_and_notes_the_first_request(tmp_path, fake_model):
    store = TokenStore(tmp_path / "t.json")
    token = store.add("Handy", kind="phone")
    port = free_port()
    srv = phone_link.PhoneServer({"polish_enabled": False}, store, port, "inst-1")
    srv.start()
    try:
        assert srv.running
        body = phone_link.health(f"http://127.0.0.1:{port}")
        assert body["instance"] == "inst-1"
        assert store.used(token) is None                       # /health needs no token
        r = requests.get(f"http://127.0.0.1:{port}/api/tokens", headers={"Authorization": f"Bearer {token}"}, timeout=5)
        assert r.status_code == 200 and r.json() == {"tokens": [{"name": "Handy"}], "bots": []}
        assert store.used(token)
        # A second server cannot take the same port.
        with pytest.raises(OSError):
            phone_link.PhoneServer({}, store, port, "inst-2").start()
    finally:
        srv.stop()
    assert not srv.running
    assert phone_link.port_free(port)


class FakeTailscale:
    """Stands in for tailscale_util in phone_link: a ready Tailscale whose
    Serve maps ports to whatever serve_http was asked for."""

    def __init__(self, monkeypatch, enable_first=False):
        self.mapped = {}
        self.calls = []
        self.enable_first = enable_first
        st = ts.parse_status({"BackendState": "Running", "Self": {"DNSName": "pc.example.ts.net.", "HostName": "PC"},
                              "CurrentTailnet": {"Name": "anna@example.com", "MagicDNSEnabled": True}})
        monkeypatch.setattr(phone_link.ts, "status", lambda: st)
        monkeypatch.setattr(phone_link.ts, "serve_status", self.serve_status)
        monkeypatch.setattr(phone_link.ts, "serve_http", self.serve_http)
        monkeypatch.setattr(phone_link.ts, "serve_off", lambda port: self.mapped.pop(port, None))
        # The MagicDNS name leads to the local port, as Serve would do it.
        monkeypatch.setattr(phone_link, "phone_url", lambda dns, port: f"http://127.0.0.1:{port}")
        monkeypatch.setattr(phone_link, "HEALTH_WAIT_S", 3.0)

    def serve_status(self):
        return {"Web": {f"pc.example.ts.net:{p}": {"Handlers": {"/": {"Proxy": t}}} for p, t in self.mapped.items()},
                "TCP": {str(p): {"HTTP": True} for p in self.mapped}}

    def serve_http(self, port, local_port):
        self.calls.append((port, local_port))
        if self.enable_first:
            self.enable_first = False
            return ts.ServeResult("enable", url="https://login.tailscale.com/f/serve?node=x")
        self.mapped[port] = ts.local_target(local_port)
        return ts.ServeResult("ok")


def test_ensure_starts_server_and_serve(tmp_path, monkeypatch, fake_model):
    fake = FakeTailscale(monkeypatch)
    port = free_port()
    acc = phone_link.PhoneAccess({"phone_port": port}, store=TokenStore(tmp_path / "t.json"))
    try:
        steps = []
        r = acc.ensure(steps.append)
        assert r.ok and r.port == port, r
        assert steps == ["tailscale", "server", "serve", "selfcheck"]
        assert fake.calls == [(port, port)]
        assert acc.on and acc.url == f"http://127.0.0.1:{port}"
        assert acc.pc_name == "PC"
        r = acc.ensure()                                   # again: nothing new to do
        assert r.ok and fake.calls == [(port, port)]
        name, token = acc.pending_phone()
        q = parse_qs(urlparse(acc.code_for(token).replace("dictate://", "http://", 1)).query)
        assert q["server"] == [acc.url] and q["name"] == ["PC"]
        acc.stop(unmap=True)
        assert not acc.on and port not in fake.mapped
    finally:
        acc.stop()


def test_ensure_moves_to_the_next_port_while_no_phone_uses_it(tmp_path, monkeypatch, fake_model):
    FakeTailscale(monkeypatch)
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    port = busy.getsockname()[1]
    store = TokenStore(tmp_path / "t.json")
    acc = phone_link.PhoneAccess({"phone_port": port}, store=store)
    try:
        r = acc.ensure()
        assert r.ok and r.port != port and port < r.port <= port + phone_link.PORT_TRIES
        acc.stop()
        # Once a phone connected with that port, Dictate must not move silently.
        acc.cfg["phone_port"] = port
        t = store.add("Handy", kind="phone")
        store.touch(t)
        r = acc.ensure()
        assert not r.ok and r.code == "port"
    finally:
        acc.stop()
        busy.close()


def test_ensure_reports_enable_url_then_succeeds(tmp_path, monkeypatch, fake_model):
    FakeTailscale(monkeypatch, enable_first=True)
    acc = phone_link.PhoneAccess({"phone_port": free_port()}, store=TokenStore(tmp_path / "t.json"))
    try:
        r = acc.ensure()
        assert not r.ok and r.code == "enable" and r.url.startswith("https://login.tailscale.com/")
        r = acc.ensure()
        assert r.ok
    finally:
        acc.stop()


def test_ensure_needs_tailscale_and_model(tmp_path, monkeypatch):
    st = ts.Status(installed=True, state="NeedsLogin")
    monkeypatch.setattr(phone_link.ts, "status", lambda: st)
    acc = phone_link.PhoneAccess({}, store=TokenStore(tmp_path / "t.json"))
    r = acc.ensure()
    assert not r.ok and r.code == "tailscale" and r.status is st
    FakeTailscale(monkeypatch)
    import local_stt
    monkeypatch.setattr(local_stt, "model_installed", lambda model="": False)
    assert acc.ensure().code == "model"


def test_selfcheck_rejects_another_program_behind_the_name(tmp_path, monkeypatch, fake_model):
    FakeTailscale(monkeypatch)
    monkeypatch.setattr(phone_link, "health", lambda url, timeout=4.0: {"status": "ok", "instance": "someone-else"})
    acc = phone_link.PhoneAccess({"phone_port": free_port()}, store=TokenStore(tmp_path / "t.json"))
    try:
        r = acc.ensure()
        assert not r.ok and r.code == "selfcheck"
    finally:
        acc.stop()


# --- the code in the built-in mode ---------------------------------------------------------

class StubNet:
    def __init__(self, st):
        self.st = st

    def snapshot(self):
        return self.st


def test_builtin_code_carries_https_and_the_certificate_pin(tmp_path):
    import net_helper
    acc = phone_link.PhoneAccess({"phone_net": phone_link.MODE_BUILTIN, "net_control_url": "https://hs.example.com",
                                  "net_phone_key": "hskey-phone"}, store=TokenStore(tmp_path / "t.json"))
    acc.url, acc.pc_name = "http://dictate-pc.hs.example:8000", "PC"
    fp = "sha256:" + "ef" * 32
    acc.net = StubNet(net_helper.NetState(state="running", name="dictate-pc.hs.example",
                                          node_key="nodekey:" + "ab" * 32, tls_fingerprint=fp, tls_port=8443))
    _, token = acc.pending_phone()
    info = net_helper.parse_join(acc.code_for(token))
    assert (info.server, info.tls, info.pin) == ("https://dictate-pc.hs.example:8443", fp, "nodekey:" + "ab" * 32)
    assert (info.control, info.key, info.token, info.name) == ("https://hs.example.com", "hskey-phone", token, "PC")
    # No fingerprint (an older helper): exactly the code of before.
    acc.net = StubNet(net_helper.NetState(state="running", name="dictate-pc.hs.example",
                                          node_key="nodekey:" + "ab" * 32))
    info = net_helper.parse_join(acc.code_for(token))
    assert (info.server, info.tls) == ("http://dictate-pc.hs.example:8000", "")
    # Not running yet (no address): no https address is made up.
    acc.url = ""
    acc.net = StubNet(net_helper.NetState(state="starting", tls_fingerprint=fp, tls_port=8443))
    assert net_helper.parse_join(acc.code_for(token)).tls == ""
