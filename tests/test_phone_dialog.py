"""The "Connect devices" window, offscreen, with Tailscale and the server replaced."""
import time
import types

import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("qrcode")
from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

import phone_dialog  # noqa: E402
import phone_link  # noqa: E402
import tailscale_util as ts  # noqa: E402
from server.tokens import TokenStore  # noqa: E402

READY = ts.parse_status({"BackendState": "Running",
                         "Self": {"DNSName": "pc.example.ts.net.", "HostName": "PC", "UserID": 1},
                         "User": {"1": {"LoginName": "anna@example.com"}},
                         "CurrentTailnet": {"Name": "anna@example.com", "MagicDNSEnabled": True}})


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def buttons(step):
    return [b.text() for b in step._buttons if b.isVisibleTo(step)]


def ready_access(tmp_path):
    acc = phone_link.PhoneAccess({}, store=TokenStore(tmp_path / "t.json"))

    def ensure(progress=None):
        acc.server = types.SimpleNamespace(running=True, port=8000, stop=lambda: None)
        acc.url, acc.pc_name = "http://pc.example.ts.net:8000", "PC"
        return phone_link.Result(True, port=8000, status=READY)
    acc.ensure = ensure
    return acc


def test_all_green_then_phone_connects(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(phone_dialog.ts, "status", lambda: READY)
    acc = ready_access(tmp_path)
    switched = []
    dlg = phone_dialog.PhoneDialog(acc, on_access=switched.append)
    try:
        assert wait_for(lambda: dlg.step1.state == "ok" and dlg.step2.state == "ok" and dlg._token)
        assert "anna@example.com" in dlg.step1.text.text()
        assert switched == [8000]
        assert "anna@example.com" in dlg.instr[0].text()
        assert not dlg.qr.pixmap().isNull()
        assert dlg.name_edit.text() == "Phone"            # "Handy" in German
        assert dlg.step3.state == "busy" and not dlg.try_label.isVisibleTo(dlg)
        token = dlg._token
        # The person renames the phone; the code on screen stays valid.
        dlg.show()
        dlg.name_edit.setText("Annas Pixel")
        QTest.keyClick(dlg.name_edit, Qt.Key.Key_Return)     # Enter renames; it presses no button
        assert acc.store.lookup(token) == "Annas Pixel"
        assert dlg.isVisible() and dlg.step2.state == "ok"
        # The phone's first request arrives.
        acc.store.touch(token)
        assert wait_for(lambda: dlg.step3.state == "ok")
        assert "Annas Pixel" in dlg.wait_label.text()
        assert dlg.try_label.isVisibleTo(dlg) and dlg.another_btn.isVisibleTo(dlg)
        # "Connect another phone" makes a fresh code.
        dlg._another_phone()
        assert wait_for(lambda: dlg._token and dlg._token != token)
        assert dlg.step3.state == "busy"
    finally:
        dlg.close()


def test_not_installed_offers_install(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(phone_dialog.ts, "status", lambda: ts.Status(installed=False))
    monkeypatch.setattr(phone_dialog.core, "IS_WINDOWS", True)
    monkeypatch.setattr(phone_dialog.core, "IS_LINUX", False)
    dlg = phone_dialog.PhoneDialog(ready_access(tmp_path))
    try:
        assert wait_for(lambda: dlg.step1.state == "error")
        assert buttons(dlg.step1) == ["Install Tailscale"]
        assert dlg.step2.state == "idle" and dlg.step3.state == "idle"
        assert dlg._status_timer.isActive()          # notices the install by itself
    finally:
        dlg.close()


def test_linux_not_installed_shows_command(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(phone_dialog.ts, "status", lambda: ts.Status(installed=False))
    monkeypatch.setattr(phone_dialog.core, "IS_WINDOWS", False)
    monkeypatch.setattr(phone_dialog.core, "IS_LINUX", True)
    dlg = phone_dialog.PhoneDialog(ready_access(tmp_path))
    try:
        assert wait_for(lambda: dlg.step1.state == "error")
        assert dlg.step1.copy.edit.text() == ts.LINUX_INSTALL_CMD
        dlg.step1.copy._copy()
        assert QApplication.clipboard().text() == ts.LINUX_INSTALL_CMD
    finally:
        dlg.close()


def test_needs_login_and_magicdns(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(phone_dialog.ts, "status", lambda: ts.Status(installed=True, state="NeedsLogin"))
    dlg = phone_dialog.PhoneDialog(ready_access(tmp_path))
    try:
        assert wait_for(lambda: dlg.step1.state == "error")
        assert buttons(dlg.step1) == ["Sign in"]
    finally:
        dlg.close()
    no_dns = ts.Status(installed=True, state="Running", dns_name="pc.x.ts.net", magic_dns=False)
    monkeypatch.setattr(phone_dialog.ts, "status", lambda: no_dns)
    dlg = phone_dialog.PhoneDialog(ready_access(tmp_path))
    try:
        assert wait_for(lambda: dlg.step1.state == "error")
        assert buttons(dlg.step1) == ["Open DNS settings", "Check again"]
    finally:
        dlg.close()


@pytest.mark.parametrize("code, expected_buttons", [
    ("model", ["Download model"]),
    ("port", ["Check again"]),
    ("enable", ["Allow in browser", "Check again"]),
    ("operator", ["Check again"]),
    ("selfcheck", ["Check again"]),
])
def test_step2_errors_say_what_to_do(qapp, tmp_path, monkeypatch, code, expected_buttons):
    monkeypatch.setattr(phone_dialog.ts, "status", lambda: READY)
    acc = ready_access(tmp_path)
    acc.ensure = lambda progress=None: phone_link.Result(False, code, "8000: in use", url="https://login.tailscale.com/f/serve")
    dlg = phone_dialog.PhoneDialog(acc)
    try:
        assert wait_for(lambda: dlg.step2.state == "error")
        assert buttons(dlg.step2) == expected_buttons
        assert dlg.step3.state == "idle" and not dlg.phone_part.isVisibleTo(dlg)
        if code == "operator":
            assert dlg.step2.copy.edit.text() == ts.LINUX_OPERATOR_CMD
    finally:
        dlg.close()


def test_remove_phone(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(phone_dialog.ts, "status", lambda: READY)
    monkeypatch.setattr(phone_dialog.QMessageBox, "question",
                        staticmethod(lambda *a, **k: phone_dialog.QMessageBox.StandardButton.Yes))
    acc = ready_access(tmp_path)
    old = acc.store.add("Altes Handy", kind="phone")
    acc.store.touch(old)
    dlg = phone_dialog.PhoneDialog(acc)
    try:
        assert wait_for(lambda: dlg._token is not None)
        assert {p["name"] for p in acc.phones()} == {"Altes Handy", "Phone"}
        dlg._remove("Altes Handy")
        assert acc.store.lookup(old) is None
        shown = dlg._token
        dlg._remove("Phone")                       # the one on screen: a new code appears
        assert wait_for(lambda: dlg._token and dlg._token != shown)
    finally:
        dlg.close()


def test_qr_pixmap_is_square_and_sharp(qapp):
    pm = phone_dialog.qr_pixmap("dictate://setup?server=http%3A%2F%2Fpc%3A8000&token=dk_x&name=PC", 260)
    assert pm.width() == pm.height() and 150 <= pm.width() <= 300


def test_main_window_starts_phone_access_and_remembers_port(qapp, tmp_path, monkeypatch):
    import core
    import gui
    import history
    monkeypatch.setattr(history, "HISTORY_PATH", tmp_path / "history.jsonl")
    cfg = dict(core.DEFAULT_CONFIG, provider="groq", api_key="gsk_x", phone_access=True, phone_port=8000)
    saved = []
    monkeypatch.setattr(core, "load_config", lambda: dict(cfg))
    monkeypatch.setattr(core, "save_config", lambda c: saved.append(dict(c)))
    monkeypatch.setattr(gui, "_make_listener", lambda *a, **kw: types.SimpleNamespace(start=lambda: None, stop=lambda: None))
    calls = []

    def ensure(self, progress=None):
        calls.append(1)
        return phone_link.Result(True, port=8001)
    monkeypatch.setattr(phone_link.PhoneAccess, "ensure", ensure)
    win = gui.MainWindow()
    try:
        assert win.phone_btn.text() == "Connect devices"
        assert wait_for(lambda: saved and saved[-1].get("phone_port") == 8001)   # 8000 was busy: remembered
        assert calls == [1] and saved[-1]["phone_access"] is True
        win._on_phone_access(None)                    # switched off in the window
        assert saved[-1]["phone_access"] is False
    finally:
        win.hide()


def test_a_computer_gets_its_own_code_as_text(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(phone_dialog.ts, "status", lambda: READY)
    acc = ready_access(tmp_path)
    dlg = phone_dialog.PhoneDialog(acc)
    try:
        assert wait_for(lambda: dlg._token)
        phone_token = dlg._token
        dlg.kind_pc.setChecked(True)
        assert wait_for(lambda: dlg._token and dlg._token != phone_token and dlg.pc_code.toPlainText())
        assert dlg.pc_code.toPlainText().startswith("dictate://setup?") and not dlg.phone_row.isVisibleTo(dlg)
        kinds = {e["name"]: e.get("kind") for e in acc.store.entries()}
        assert phone_link.PC_KIND in kinds.values() and phone_link.PHONE_KIND in kinds.values()
        dlg._copy_pc_code()
        assert QApplication.clipboard().text() == dlg.pc_code.toPlainText()
        # The invitation: download link, what this way needs, and the code the
        # first start of the other PC finds in it by itself.
        dlg._copy_pc_invitation()
        import welcome
        msg = QApplication.clipboard().text()
        assert "https://brepper.com/download/" in msg and "Tailscale" in msg
        assert welcome.find_code(msg) == dlg.pc_code.toPlainText().strip()
    finally:
        dlg.close()


def test_a_new_device_reaches_no_bot_until_its_owner_is_chosen(qapp, tmp_path, monkeypatch):
    """Inviting someone must never hand them the owner's bot by a step left out."""
    import hermes_profiles
    from server.people import PeopleStore
    monkeypatch.setattr(phone_dialog.ts, "status", lambda: READY)
    monkeypatch.setattr(hermes_profiles, "profiles", lambda home=None: ["ben"])
    monkeypatch.setattr(hermes_profiles, "connection", lambda p, url="", home=None: {
        "bot": "own", "url": f"http://127.0.0.1:8642/p/{p}/v1", "key": p + "-key", "model": ""})
    acc = ready_access(tmp_path)
    dlg = phone_dialog.PhoneDialog(acc)
    dlg.people = PeopleStore(tmp_path / "people.json")
    try:
        dlg.kind_pc.setChecked(True)
        assert wait_for(lambda: dlg._token and dlg.pc_code.toPlainText())
        name = dlg._device_name()
        assert not dlg.owner_me.isChecked() and not dlg.owner_other.isChecked()
        assert dlg.people.bot_for(name, {"bot_url": "http://owner/v1"}) is None      # nothing chosen: no bot
        dlg.name_edit.setText("Ben PC")
        dlg._rename()
        dlg.owner_other.setChecked(True)                    # someone else: her profile is suggested
        assert dlg.other_bot.currentData() == "ben"
        assert dlg.people.bot_for("Ben PC", {"bot_url": "http://owner/v1"})["key"] == "ben-key"
        dlg.owner_me.setChecked(True)
        assert dlg.people.get("Ben PC") == {"bot": "workstation"}
        # The next device starts with nothing chosen again.
        dlg._another_phone()
        assert wait_for(lambda: dlg._device_name() not in ("", "Ben PC"))
        assert not dlg.owner_me.isChecked() and not dlg.people.has(dlg._device_name())
    finally:
        dlg.close()


def test_the_test_network_is_offered_but_never_preselected(qapp, tmp_path, monkeypatch):
    acc = phone_link.PhoneAccess({"phone_net": phone_link.MODE_BUILTIN}, store=TokenStore(tmp_path / "t.json"))
    monkeypatch.setattr(phone_dialog.PhoneDialog, "_start_mode", lambda self: None)
    dlg = phone_dialog.PhoneDialog(acc)
    try:
        assert not dlg.net_dictate.isHidden() and not dlg.net_dictate.isChecked()
        assert dlg.net_tailscale.isChecked() and dlg.test_notice.isHidden()
        dlg.net_dictate.setChecked(True)
        assert not dlg.test_notice.isHidden() and "net.brepper.com" in dlg.test_notice.text()
    finally:
        dlg.close()


def _labels(widget):
    from PyQt6.QtWidgets import QLabel
    return [w.text() for w in widget.findChildren(QLabel)]


def test_the_device_list_shows_numbers_and_asks_to_keep_dictations(qapp, tmp_path, monkeypatch):
    """Per device: dictations, minutes and words, never text; the choice to
    keep its dictations, with what its person answered."""
    from PyQt6.QtWidgets import QComboBox

    from server import usage as usage_mod
    from server.usage import Usage
    from i18n import tr
    monkeypatch.setattr(usage_mod, "USAGE_PATH", tmp_path / "usage.json")
    monkeypatch.setattr(phone_dialog.core, "save_config", lambda cfg: None)
    acc = phone_link.PhoneAccess({}, store=TokenStore(tmp_path / "t.json"))
    anna = acc.store.add("Anna", kind="phone")
    use = Usage()
    now = time.time()
    use.record("Anna", 90.0, 120, now=now)
    use.record("Anna", 30.0, 40, now=now - 10 * 86400)
    monkeypatch.setattr(phone_dialog.PhoneDialog, "_start_mode", lambda self: None)
    dlg = phone_dialog.PhoneDialog(acc)
    try:
        dlg.refresh_list()
        text = " ".join(_labels(dlg.list_box))
        assert tr("Last 7 days: {d7} dictations, {m7} min · last 30 days: {d30} dictations, {m30} min, "
                  "{w30} words", d7=1, m7=2, d30=2, m30=2, w30=160) in text
        box = dlg.list_box.findChildren(QComboBox)[0]
        assert box.currentData() == "off" and tr("Off") in _labels(dlg.list_box)
        box.setCurrentIndex(box.findData("ask"))
        assert acc.store.store_dictations(anna) == "ask"
        assert wait_for(lambda: tr("Asked") in _labels(dlg.list_box))
        acc.store.note_store(anna, consent=True)
        dlg.refresh_list()
        assert tr("Allowed") in _labels(dlg.list_box)
        acc.store.note_store(anna, consent=False)
        dlg.refresh_list()
        assert tr("Declined") in _labels(dlg.list_box)
        # Totals only: no numbers per person, and the names leave the usage file.
        dlg.per_person_box.setChecked(False)
        assert acc.cfg["usage_per_person"] is False
        assert "Anna" not in (tmp_path / "usage.json").read_text()
        text = " ".join(_labels(dlg.list_box))
        assert text.count(tr("Last 7 days: {d7} dictations, {m7} min · last 30 days: {d30} dictations, "
                             "{m30} min, {w30} words", d7=1, m7=2, d30=2, m30=2, w30=160)) == 1   # the total
    finally:
        dlg.close()
