"""The "Connect phone" window in the built-in network mode, offscreen, with
the real PhoneAccess, the fake dictate-net (tests/fake_dictate_net.py) and
a fake recognizer."""
import socket
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("qrcode")
from PyQt6.QtWidgets import QApplication  # noqa: E402

import net_helper  # noqa: E402
import phone_dialog  # noqa: E402
import phone_link  # noqa: E402
import tailscale_util as ts  # noqa: E402
from server.tokens import TokenStore  # noqa: E402
from test_phone_dialog import buttons, qapp, wait_for  # noqa: E402,F401

FAKE = [sys.executable, str(Path(__file__).with_name("fake_dictate_net.py"))]


class FakeRecognizer:
    num_threads = 2

    def is_ready(self):
        return True

    def transcribe(self, audio):
        return "hallo"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def access(tmp_path, monkeypatch):
    import local_stt
    monkeypatch.setattr(local_stt, "get_recognizer", lambda n=4: FakeRecognizer())
    monkeypatch.setattr(local_stt, "model_installed", lambda model="": True)
    monkeypatch.setattr(local_stt, "LocalRecognizer", lambda n: FakeRecognizer())
    monkeypatch.setattr(net_helper, "find_helper", lambda cfg=None: FAKE)
    monkeypatch.setattr(phone_link, "NET_WAIT_S", 15.0)
    monkeypatch.setattr(phone_dialog.core, "save_config", lambda cfg: None)
    # The system mode must never reach the real Tailscale here.
    monkeypatch.setattr(phone_dialog.ts, "status", lambda: ts.Status(installed=True, state="NeedsLogin"))
    monkeypatch.setattr(phone_link.ts, "serve_off", lambda port: None)
    acc = phone_link.PhoneAccess({"phone_port": free_port(), "phone_net": "builtin"},
                                 store=TokenStore(tmp_path / "t.json"))
    acc.net_state_dir = tmp_path / "net"
    yield acc
    acc.stop()


def code_of(acc, token):
    q = parse_qs(urlparse(acc.code_for(token).replace("dictate://", "http://", 1)).query)
    return {k: v[0] for k, v in q.items()}


def test_headscale_from_a_pasted_join_code(qapp, access):
    dlg = phone_dialog.PhoneDialog(access)
    try:
        assert not dlg.mode_system.isChecked() and dlg.net_tailscale.isChecked()
        assert dlg.net_form.isVisibleTo(dlg) and buttons(dlg.step1) == ["Connect"]
        dlg.net_headscale.setChecked(True)
        dlg.net_control.setText("dictate://join?control=https%3A%2F%2Fhs.example.com&key=hskey-pc-1")
        dlg.net_phone_key.setText("hskey-phone-1")
        dlg._net_connect()
        assert wait_for(lambda: dlg.step1.state == "ok" and dlg.step2.state == "ok" and dlg._token, 20)
        assert not dlg.net_form.isVisibleTo(dlg)
        assert "hs.example.com" in dlg.step1.text.text()
        assert buttons(dlg.step1) == ["Leave network"]
        q = code_of(access, dlg._token)
        assert q["control"] == "https://hs.example.com" and q["key"] == "hskey-phone-1"
        # The phone talks TLS to the helper and pins its certificate (port 8443 inside the network).
        assert q["server"].startswith("https://") and q["server"].endswith(":8443") and q["token"] == dlg._token
        assert q["tls"] == access.net_snapshot().tls_fingerprint and q["tls"].startswith("sha256:")
        # No Tailscale app on the phone: the one store code is the Brepper app's.
        assert dlg.play_row.isVisibleTo(dlg) and not dlg.app_row.isVisibleTo(dlg)
        assert dlg.play_qr.toolTip() == phone_link.DICTATE_APP_URL
        assert "Brepper Dictate" in dlg.play_hint.text()
        assert "play.google.com" in dlg.instr[0].text()
        assert "key in the code" in dlg.instr[2].text()
        assert dlg.net_pc_key.text() == ""                       # the PC key is not kept on screen
    finally:
        dlg.close()


def test_tailscale_sign_in_button_then_connected(qapp, access, monkeypatch, tmp_path):
    done = tmp_path / "login-done"
    monkeypatch.setenv("FAKE_NET_MODE", "login")
    monkeypatch.setenv("FAKE_NET_LOGIN_DONE", str(done))
    opened = []
    dlg = phone_dialog.PhoneDialog(access)
    monkeypatch.setattr(dlg, "_open_url", opened.append)
    try:
        dlg.net_tailscale.setChecked(True)
        dlg._net_connect()
        assert wait_for(lambda: "Sign in" in buttons(dlg.step1), 20)
        dlg.step1._buttons[0].click()
        assert opened == ["https://login.tailscale.com/a/abc123"]
        assert dlg._login_timer.isActive() and dlg.step2.state != "ok"
        done.write_text("x")                                     # the person signed in
        assert wait_for(lambda: dlg.step1.state == "ok" and dlg.step2.state == "ok" and dlg._token, 20)
        assert not dlg._login_timer.isActive()
        q = code_of(access, dlg._token)
        assert q["control"] == net_helper.TAILSCALE_CONTROL and "key" not in q
        assert "same account" in dlg.instr[2].text()
    finally:
        dlg.close()


def test_bad_key_shows_the_form_again(qapp, access, monkeypatch):
    monkeypatch.setenv("FAKE_NET_MODE", "badkey")
    dlg = phone_dialog.PhoneDialog(access)
    try:
        dlg.net_headscale.setChecked(True)
        dlg.net_control.setText("https://hs.example.com")
        dlg.net_pc_key.setText("wrong")
        dlg._net_connect()
        assert wait_for(lambda: dlg.step1.state == "error" and dlg.net_form.isVisibleTo(dlg), 20)
        assert "did not accept the key" in dlg.step1.text.text()
    finally:
        dlg.close()


def test_switch_back_to_the_tailscale_app_stops_the_node(qapp, access):
    access.net_setup("https://hs.example.com", pc_key="hskey-pc")
    dlg = phone_dialog.PhoneDialog(access)
    try:
        assert wait_for(lambda: dlg.step2.state == "ok", 20)
        helper = access.net
        assert helper is not None and helper.alive
        dlg.mode_system.setChecked(True)
        assert wait_for(lambda: access.mode == phone_link.MODE_SYSTEM and not helper.alive, 10)
        assert dlg.step1.title.text() == "Tailscale on this PC"
        assert wait_for(lambda: "not signed in" in dlg.step1.text.text(), 10)
        assert dlg.play_row.isVisibleTo(dlg) or not dlg.phone_part.isVisibleTo(dlg)
    finally:
        dlg.close()


def _registration(control="https://net.example.eu", account="d-1"):
    return net_helper.Registration(control=control, account=account, account_secret="secret-1",
                                   pc_key="hskey-pc-1", phone_key="hskey-phone-1",
                                   phone_key_expires="2099-01-01T00:00:00Z")


def test_dictate_network_needs_no_account(qapp, access, monkeypatch):
    access.cfg["net_dictate_url"] = "https://net.example.eu"     # never the real server in a test
    asked = []
    monkeypatch.setattr(net_helper, "register", lambda url, timeout=20.0: asked.append(url) or _registration())
    dlg = phone_dialog.PhoneDialog(access)
    try:
        assert not dlg.net_dictate.isChecked()               # offered, never preselected
        dlg.net_dictate.setChecked(True)
        assert not dlg.hs_box.isVisibleTo(dlg)
        dlg._net_connect()
        assert wait_for(lambda: dlg.step1.state == "ok" and dlg.step2.state == "ok" and dlg._token, 20)
        assert asked == ["https://net.example.eu"]
        assert access.cfg["net_account"] == "d-1" and access.cfg["net_register_url"] == "https://net.example.eu"
        q = code_of(access, dlg._token)
        assert q["control"] == "https://net.example.eu" and q["key"] == "hskey-phone-1"
        assert "net.example.eu" in dlg.step1.text.text()
    finally:
        dlg.close()
    # Opening the window again keeps the account and the choice.
    dlg = phone_dialog.PhoneDialog(access)
    try:
        assert dlg.net_dictate.isChecked()
        assert wait_for(lambda: dlg.step1.state == "ok", 20) and asked == ["https://net.example.eu"]
    finally:
        dlg.close()


def test_a_tailscale_account_is_the_default_and_the_test_network_can_be_hidden(qapp, access):
    dlg = phone_dialog.PhoneDialog(access)
    try:
        assert phone_link.DICTATE_NET_URL == "https://net.brepper.com"
        assert dlg.net_tailscale.isChecked() and not dlg.net_dictate.isChecked()
        assert not dlg.net_dictate.isHidden()
    finally:
        dlg.close()
    access.cfg["net_dictate_url"] = "-"
    dlg = phone_dialog.PhoneDialog(access)
    try:
        assert dlg.net_dictate.isHidden()
    finally:
        dlg.close()


def test_own_server_signs_up_by_its_address(qapp, access, monkeypatch):
    asked = []
    monkeypatch.setattr(net_helper, "register",
                        lambda url, timeout=20.0: asked.append(url) or _registration("https://own.example.de", "d-2"))
    dlg = phone_dialog.PhoneDialog(access)
    try:
        dlg.net_headscale.setChecked(True)
        assert dlg.hs_box.isVisibleTo(dlg)
        dlg.net_control.setText("https://own.example.de")
        dlg._net_connect()
        assert wait_for(lambda: dlg.step1.state == "ok" and dlg.step2.state == "ok", 20)
        assert asked == ["https://own.example.de"] and access.control_url == "https://own.example.de"
    finally:
        dlg.close()


def test_rate_limited_sign_up_shows_the_form_again(qapp, access, monkeypatch):
    access.cfg["net_dictate_url"] = "https://net.example.eu"

    def refuse(url, timeout=20.0):
        raise net_helper.RegistrationError(429, "rate limited")
    monkeypatch.setattr(net_helper, "register", refuse)
    dlg = phone_dialog.PhoneDialog(access)
    try:
        dlg.net_dictate.setChecked(True)
        dlg._net_connect()
        assert wait_for(lambda: dlg.step1.state == "error" and dlg.net_form.isVisibleTo(dlg), 20)
        assert "Too many sign-ups" in dlg.step1.text.text()
        assert not access.cfg.get("net_account")
    finally:
        dlg.close()


def test_all_ways_to_connect_are_at_the_top_and_switch_without_a_detour(qapp, access, monkeypatch):
    """The Tailscale app, a Tailscale account, an own server and the test
    service are one choice at the top; an own server needs no second step."""
    access.cfg["phone_net"] = phone_link.MODE_SYSTEM
    monkeypatch.setattr(phone_dialog.PhoneDialog, "check_tailscale", lambda self: None)
    dlg = phone_dialog.PhoneDialog(access)
    try:
        assert dlg.mode_system.isChecked() and dlg.hs_box.isHidden()
        group = dlg._mode_group.buttons()
        assert {dlg.mode_system, dlg.net_tailscale, dlg.net_headscale, dlg.net_dictate} <= set(group)
        dlg.net_headscale.setChecked(True)                 # straight from the Tailscale app
        assert wait_for(lambda: access.mode == phone_link.MODE_BUILTIN, 10)
        assert wait_for(lambda: dlg.net_form.isVisibleTo(dlg) and dlg.hs_box.isVisibleTo(dlg), 10)
        assert buttons(dlg.step1) == ["Connect"]
    finally:
        dlg.close()


def test_choosing_another_network_while_connected_asks_to_connect(qapp, access):
    access.net_setup("https://hs.example.com", pc_key="hskey-pc")
    dlg = phone_dialog.PhoneDialog(access)
    try:
        assert dlg.net_headscale.isChecked()
        assert wait_for(lambda: dlg.step2.state == "ok", 20)
        dlg.net_tailscale.setChecked(True)                 # another network: the form, nothing dropped yet
        assert dlg.net_form.isVisibleTo(dlg) and buttons(dlg.step1) == ["Connect"]
        assert access.control_url == "https://hs.example.com"
        dlg.net_headscale.setChecked(True)                 # back to the one in use: as it was
        assert wait_for(lambda: not dlg.net_form.isVisibleTo(dlg) and dlg.step1.state == "ok", 20)
    finally:
        dlg.close()
