import pytest
from PyQt6.QtWidgets import QApplication

import core
import welcome


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


CODE = "dictate://join?control=https%3A%2F%2Fnet.brepper.com&key=k&pin=p&tls=t&server=http%3A%2F%2Fws%3A8000&token=yk_x&name=Workstation"


def test_a_code_is_found_inside_the_invitation_message():
    msg = f"Du kannst Brepper Dictate mit meinem PC nutzen:\n\n1. Installieren …\n\n{CODE}\n"
    assert welcome.find_code(msg) == CODE
    assert welcome.find_code("(dictate://setup?server=http://pc:8000&token=t).") == "dictate://setup?server=http://pc:8000&token=t"
    assert welcome.find_code("nothing here") == ""


def make(app, monkeypatch, clipboard="", link_ok=True, installed=True):
    app.clipboard().setText(clipboard)
    import local_stt
    monkeypatch.setattr(local_stt, "model_installed", lambda model="": installed)
    linked, saved = [], []
    dlg = welcome.WelcomeDialog(dict(core.DEFAULT_CONFIG), lambda code: linked.append(code) or link_ok,
                                saved.append)
    return dlg, linked, saved


def test_a_code_on_the_clipboard_is_offered_and_connected(app, monkeypatch):
    dlg, linked, saved = make(app, monkeypatch, clipboard="Hier: " + CODE)
    assert dlg.r_code.isChecked() and dlg.code_edit.text() == CODE
    dlg.next_btn.click()
    assert linked == [CODE] and dlg.choice == welcome.USE_CODE and dlg.pages.currentIndex() == 1
    dlg.key_box.setCurrentIndex(dlg.key_box.findData("f8"))
    dlg.r_tap.setChecked(True)
    dlg.next_btn.click()
    assert saved == [{"mode": "toggle", "key": "f8"}] and dlg.pages.currentIndex() == 2
    dlg.next_btn.click()
    assert dlg.pages.currentIndex() == 3 and dlg.r_more.isChecked()     # then: agent and circle
    dlg.next_btn.click()
    assert dlg.result() == welcome.QDialog.DialogCode.Accepted and dlg.more


def test_the_last_step_can_leave_agent_and_circle_for_later(app, monkeypatch):
    dlg, linked, saved = make(app, monkeypatch, clipboard="Hier: " + CODE)
    for _ in range(3):
        dlg.next_btn.click()
    dlg.r_done.setChecked(True)
    dlg.next_btn.click()
    assert dlg.result() == welcome.QDialog.DialogCode.Accepted and not dlg.more


def test_a_failed_connection_stays_on_the_first_step(app, monkeypatch):
    dlg, linked, _ = make(app, monkeypatch, clipboard=CODE, link_ok=False)
    dlg.next_btn.click()
    assert linked == [CODE] and dlg.pages.currentIndex() == 0
    dlg.code_edit.setText("hello")
    dlg.next_btn.click()
    assert linked == [CODE] and "dictate://" in dlg.code_note.text()


def test_offline_chooses_the_local_recognizer(app, monkeypatch):
    dlg, linked, saved = make(app, monkeypatch, clipboard="")
    assert dlg.r_local.isChecked()
    dlg.next_btn.click()
    # In English the offline model is Parakeet v3 (English, Polish …); in German the German one.
    assert saved == [{"provider": "parakeet_local", "model": "parakeet-tdt-0.6b-v3-int8"}]
    import i18n
    try:
        i18n.set_language("de")
        assert welcome.local_model() == core.PROVIDERS["parakeet_local"]["default_model"]
    finally:
        i18n.set_language("en")
    assert linked == [] and dlg.pages.currentIndex() == 1


def test_set_it_up_myself_closes_at_once(app, monkeypatch):
    dlg, linked, saved = make(app, monkeypatch)
    dlg.r_advanced.setChecked(True)
    dlg.next_btn.click()
    assert dlg.choice == welcome.USE_ADVANCED and dlg.result() == welcome.QDialog.DialogCode.Accepted
    assert linked == saved == []
