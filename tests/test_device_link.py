"""device_link.py: codes, the presets behind the three switches, the check
against a workstation, and the client helper's command line."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import core
import device_link
import net_helper


SETUP = "dictate://setup?server=http%3A%2F%2Fworkstation.example.ts.net%3A8001&token=dk_abc&name=Workstation"
JOIN = ("dictate://join?control=https%3A%2F%2Fnet.example.com&key=hskey&pin=nodekey%3A" + "ab" * 32
        + "&tls=sha256%3A" + "cd" * 32 + "&server=https%3A%2F%2Fdictate-pc.example%3A8443&token=dk_xyz&name=PC")


def test_both_kinds_of_code_are_understood():
    c = device_link.parse_code(SETUP)
    assert (c.kind, c.server, c.token, c.name) == ("direct", "http://workstation.example.ts.net:8001", "dk_abc",
                                                   "Workstation")
    j = device_link.parse_code("  " + JOIN + "\n")
    assert (j.kind, j.control, j.key, j.token) == ("net", "https://net.example.com", "hskey", "dk_xyz")
    assert j.pin.startswith("nodekey:") and j.tls.startswith("sha256:")
    assert device_link.target_of(j.server) == "dictate-pc.example:8443"
    assert device_link.target_of("http://x.ts.net") == "x.ts.net:80"
    for bad in ("", "hallo", "dictate://setup?server=&token=", "dictate://join?server=http://x&token=t"):
        with pytest.raises(device_link.LinkError):
            device_link.parse_code(bad)


def test_the_switches_are_presets_and_off_goes_back_only_where_it_was_ours():
    base = "http://127.0.0.1:18765"
    on = device_link.presets(base, "dk_t", True, True, True)
    assert on["provider"] == "dictate_server" and on["server_url"] == base and on["server_token"] == "dk_t"
    assert on["polish_external_url"] == base + "/llm/v1" and on["polish_external_key"] == "dk_t"
    assert on["polish_enabled"] is True and on["polish_backend"] == "external"
    assert on["bot_url"] == base + "/v1" and on["bot_key"] == "dk_t"
    # Linked before: switching written text off restores the PC's own; the bot stays untouched
    # when it pointed somewhere else (an own Hermes on this PC).
    cfg = dict(core.DEFAULT_CONFIG, **on, link={"base": base})
    cfg["bot_url"] = "http://127.0.0.1:8642/v1"
    off = device_link.presets(base, "dk_t", True, False, False, cfg)
    assert off["polish_enabled"] is False and off["polish_external_url"] == core.DEFAULT_CONFIG["polish_external_url"]
    assert "bot_url" not in off
    gone = device_link.unlink(dict(cfg, bot_url=base + "/v1"))
    assert gone["link"] is None and gone["provider"] == core.FRESH_PROVIDER and gone["bot_url"] == ""


class Workstation(BaseHTTPRequestHandler):
    modes = {"polish": True, "bot": True, "modes": [{"name": "E-Mail", "instructions": "x"}]}

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer dk_ok":
            self.send_response(401)
            self.end_headers()
            return
        body = {"/api/tokens": {"tokens": [{"name": "Laptop"}]}, "/api/modes": Workstation.modes}[self.path]
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def workstation():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Workstation)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_the_check_says_who_this_pc_is_and_what_the_workstation_offers(workstation):
    offer = device_link.check(workstation, "dk_ok")
    assert (offer.who, offer.polish, offer.bot) == ("Laptop", True, True)
    with pytest.raises(device_link.LinkError) as e:
        device_link.check(workstation, "dk_wrong")
    assert e.value.code == "token"
    Workstation.modes = {"polish": False, "modes": []}           # an older workstation: no "bot" field
    try:
        with pytest.raises(device_link.LinkError) as e:
            device_link.check(workstation, "dk_ok")
        assert e.value.code == "old"
    finally:
        Workstation.modes = {"polish": True, "bot": True, "modes": []}
    with pytest.raises(device_link.LinkError) as e:
        device_link.check("http://127.0.0.1:9", "dk_ok", timeout=2)
    assert e.value.code == "unreachable"


def test_a_direct_code_needs_no_helper_and_is_remembered_without_its_key(tmp_path):
    link = device_link.Link({}, state_dir=tmp_path)
    assert link.start(device_link.parse_code(SETUP)) == "http://workstation.example.ts.net:8001"
    code = device_link.parse_code(JOIN)
    saved = device_link.remember(code, "http://127.0.0.1:18765", 18765, {"stt": True, "polish": False, "bot": True})
    again = device_link.saved_code({"link": saved})
    assert again.key == "" and again.pin == code.pin and again.tls == code.tls and again.token == "dk_xyz"
    assert saved["stt"] and not saved["polish"] and saved["bot"]


def test_the_client_helper_command_line_keeps_the_key_out(tmp_path):
    h = net_helper.ClientHelper(["dictate-net"], tmp_path, "dictate-client", "https://net.example.com",
                                "dictate-pc.example:8443", local_port=18765, pin="nodekey:" + "ab" * 32,
                                tls="sha256:" + "cd" * 32, auth_key="secret-key")
    args = h.args()
    assert args[:2] == ["dictate-net", "client"] and "secret-key" not in " ".join(args)
    assert args[args.index("--target") + 1] == "dictate-pc.example:8443"
    assert args[args.index("--local-port") + 1] == "18765"
    assert "--control-url" in args and "--pin" in args and "--tls" in args
    # The running event carries the local port; a pin refusal is told apart.
    h._apply({"event": "running", "name": "dictate-client.x", "local_port": 18765})
    h._apply({"event": "dial_error", "message": "not the paired PC", "pin": True})
    st = h.snapshot()
    assert st.state == "running" and st.local_port == 18765 and st.pin_refused
