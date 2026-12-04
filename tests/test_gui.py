"""Esc cancel, the last dictation and the history window, offscreen."""
import sys
import threading
import time
import types

import numpy as np
import pytest

pytest.importorskip("PyQt6")
from PyQt6.QtWidgets import QApplication  # noqa: E402

import core  # noqa: E402
import gui  # noqa: E402
import history  # noqa: E402
import wm  # noqa: E402
from pynput import keyboard  # noqa: E402

# The tests run on pynput's dummy backend, where every Key compares equal.
# Plain strings stand in for the configured keys; gui.ESC is the real one.
DISTINCT_KEYS = keyboard.Key.up != keyboard.Key.shift
F9 = {"f9"}


# --- which key does what ---------------------------------------------------------

def test_route_key():
    route = gui.route_key
    assert route("f9", F9, recording=False) == "hotkey"
    assert route(gui.ESC, F9, recording=True) == "cancel"
    assert route("f9", F9, recording=True) == "hotkey"
    paste, copy = {"f10"}, {"pause"}
    assert route("f10", F9, False, paste_keys=paste, copy_keys=copy) == "paste_last"
    assert route("pause", F9, False, paste_keys=paste, copy_keys=copy) == "copy_last"
    assert route("f10", F9, True, paste_keys=paste) == "other"       # not while recording
    assert route("a", F9, recording=True) == "other"
    if DISTINCT_KEYS:
        assert route(gui.ESC, F9, recording=False) == "other"        # Esc is just Esc then
        assert route(keyboard.Key.shift, F9, recording=True) == "tolerated"
        assert route(keyboard.Key.up, F9, recording=True, pie_active=True) == "arrow"
    # While the circle is open the left button changes the window and the middle one
    # brings one more window to the question; otherwise a click cancels as before.
    assert route(("mouse", "left"), F9, recording=True, pie_active=True) == "click"
    assert route(("mouse", "left"), F9, recording=True, pie_active=False) == "other"
    assert route(("mouse", "middle"), F9, recording=True, pie_active=True) == "add_window"
    assert route(("mouse", "middle"), F9, recording=True, pie_active=False) == "other"
    assert route(("mouse", "middle"), F9, recording=False, pie_active=True) == "other"
    assert route(("mouse", "right"), F9, recording=True, pie_active=True) == "other"

    class EvdevKey:
        code = gui.BTN_LEFT
    assert route(EvdevKey(), F9, recording=True, pie_active=True) == "click"

    class EvdevMiddle:
        code = gui.BTN_MIDDLE
    assert route(EvdevMiddle(), F9, recording=True, pie_active=True) == "add_window"


def test_windows_hook_swallows_esc_only_while_recording():
    pressed, released, suppressed = [], [], []
    recording = [True]
    listener = gui.PynputListener(pressed.append, released.append, swallow_esc=lambda: recording[0])
    listener._suppress = lambda: suppressed.append(True)
    esc = types.SimpleNamespace(vkCode=gui.VK_ESCAPE, flags=0)
    other = types.SimpleNamespace(vkCode=0x41, flags=0)
    f = listener._win32_filter
    assert f(gui.WM_KEYDOWN, other) is True and not suppressed
    assert f(gui.WM_KEYDOWN, esc) is False                 # cancels: ours alone
    recording[0] = False                                    # the cancel stopped the recording
    assert f(gui.WM_KEYDOWN, esc) is False                 # its auto-repeat stays with us too
    assert f(0x0101, esc) is False                          # and its release
    assert pressed == [gui.ESC] and released == [gui.ESC] and len(suppressed) == 3
    assert f(gui.WM_KEYDOWN, esc) is True                   # no recording: Esc goes to the program
    assert f(gui.WM_KEYDOWN, types.SimpleNamespace(vkCode=gui.VK_ESCAPE, flags=gui.LLKHF_INJECTED)) is True


# --- the main window, offscreen ----------------------------------------------------

class FakeStream:
    def stop(self):
        pass

    def close(self):
        pass


class FakeRecorder(core.Recorder):
    def start(self):
        with self.lock:
            if self._take is None:
                speech = (np.sin(np.linspace(0, 400 * np.pi, 16000)) * 8000).astype(np.int16).reshape(-1, 1)
                self._take = (FakeStream(), [speech])


class FakeListener:
    track_motion = False

    def stop(self):
        pass


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, monkeypatch, tmp_path):
    monkeypatch.setattr(history, "HISTORY_PATH", tmp_path / "history.jsonl")
    monkeypatch.setattr(gui.conversations, "PATH", tmp_path / "conversations.json")
    monkeypatch.setattr(gui.star_ask, "PATH", tmp_path / "star_ask.json")
    cfg = dict(core.DEFAULT_CONFIG, mode="toggle", threshold=0.0, provider="groq", api_key="gsk_x")
    monkeypatch.setattr(core, "load_config", lambda: dict(cfg))
    monkeypatch.setattr(core, "save_config", lambda c: None)
    monkeypatch.setattr(gui, "_make_listener", lambda *a, **kw: FakeListener())
    # The tests move the pointer by mouse counts; the real pointer is a test of its own.
    monkeypatch.setattr(gui.pie, "follows_pointer", lambda: False)
    monkeypatch.setattr(gui.polish, "active_window", lambda: ("notepad", "Untitled"))
    typed = []
    monkeypatch.setattr(core, "type_text", lambda text, app="", method="paste": typed.append(text))
    transcribed = []

    def fake_transcribe(audio, c):
        transcribed.append(len(audio))
        return "Hallo Welt, das ist ein Test."
    monkeypatch.setattr(core, "transcribe", fake_transcribe)
    win = gui.MainWindow()
    win.recorder = FakeRecorder()
    win.typed, win.transcribed = typed, transcribed
    yield win
    win.hide()


def wait_for(cond, app, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_esc_cancels_a_toggle_recording(window, app):
    window.on_press()                 # tap: recording starts
    window.on_release()
    assert window.recorder.recording and window.recording_active
    window._target_keys = F9
    assert gui.route_key(gui.ESC, window._target_keys, window.recorder.recording) == "cancel"
    window.bridge.cancel.emit()
    app.processEvents()
    assert not window.recorder.recording and not window.recording_active
    assert window.status_label.text() == "Cancelled (Esc)"
    time.sleep(0.4)
    app.processEvents()
    assert window.transcribed == [] and window.typed == []
    assert not history.HISTORY_PATH.exists()
    # Esc again does nothing; the next tap starts a fresh recording
    window.cancel_recording()
    window.on_press()
    window.on_release()
    assert window.recorder.recording


def test_dictation_lands_in_history_and_can_be_inserted_again(window, app):
    window.on_press()
    window.on_release()
    window.on_press()                 # second tap: stop and transcribe
    window.on_release()
    assert wait_for(lambda: window.typed and history.HISTORY_PATH.exists(), app)
    assert window.typed == ["Hallo Welt, das ist ein Test."]
    (e,) = history.load(window.cfg)
    assert (e["text"], e["raw"], e["app"], e["title"], e["provider"], e["words"]) == \
        ("Hallo Welt, das ist ein Test.", "Hallo Welt, das ist ein Test.", "notepad", "Untitled", "groq", 6)
    assert abs(e["seconds"] - 1.0) < 0.01
    window.paste_last()
    assert wait_for(lambda: len(window.typed) == 2, app)
    window.copy_last()
    assert QApplication.clipboard().text() == "Hallo Welt, das ist ein Test."


def test_standard_types_as_spoken_on_one_line_and_modes_polish(window, app, monkeypatch):
    window.cfg["polish_enabled"] = True
    polished = []

    def fake_polish(cfg, raw, *ctx, mode=""):
        polished.append(mode)
        return "Erstens Brot.\n\nZweitens Milch."
    monkeypatch.setattr(gui.polish, "polish", fake_polish)
    monkeypatch.setattr(core, "transcribe", lambda audio, c: "Erstens Brot,\nzweitens Milch.")
    take = lambda: (FakeStream(), [np.full((16000, 1), 8000, np.int16)])  # noqa: E731
    # Standard (no mode): no language model, no line break (an Enter in a console).
    window._stop_and_transcribe_worker(take(), ("WindowsTerminal.exe", "Terminal"), None)
    assert wait_for(lambda: window.typed, app)
    assert window.typed == ["Erstens Brot, zweitens Milch."] and polished == []
    # A mode from the pie menu still writes.
    window._stop_and_transcribe_worker(take(), ("notepad", "x"), {"name": "Formatiert", "instructions": "Struktur."})
    assert wait_for(lambda: len(window.typed) == 2, app)
    assert window.typed[1] == "Erstens Brot.\n\nZweitens Milch." and polished == ["Struktur."]


def test_history_window_lists_searches_and_counts(window, app):
    for text, raw, app_name in (("Erster Text.", "äh erster text", "word"),
                                ("Zweiter Text hier.", "zweiter text hier", "firefox")):
        history.add(window.cfg, history.make_entry(text, raw, 3.0, app=app_name))
    window.open_history()
    hw = window._history_win
    assert hw.table.rowCount() == 2 and hw.table.item(0, 4).text() == "Zweiter Text hier."
    hw.search.setText("ÄH")
    assert hw.table.rowCount() == 1 and hw.spoken.toPlainText() == "äh erster text"
    hw.copy_raw_btn.click()
    assert QApplication.clipboard().text() == "äh erster text"
    assert hw.stat_labels["words"].text() == "5" and hw.stat_labels["dictations"].text() == "2"
    assert hw.stat_labels["wpm"].text() == "50"          # 5 words in 6 s
    hw.close()


def test_history_window_marks_and_filters_where_a_dictation_came_from(window, app):
    from i18n import tr
    history.add(window.cfg, history.make_entry("Am PC.", "am pc", 2.0, app="word"))
    history.add(window.cfg, history.make_entry("Vom Handy.", "vom handy", 4.0, app="com.whatsapp",
                                               source="phone", device="Anna"))
    history.add(window.cfg, history.make_entry("Vom Laptop.", "vom laptop", 3.0, app="notepad",
                                               source="pc", device="Ben"))
    window.open_history()
    hw = window._history_win
    rows = {hw.table.item(r, 4).text(): hw.table.item(r, 1).text() for r in range(hw.table.rowCount())}
    assert rows == {"Am PC.": tr("This PC"), "Vom Handy.": "Anna", "Vom Laptop.": "Ben"}
    assert not hw.table.item(0, 1).icon().isNull()
    for which, texts in ((history.FILTER_HERE, ["Am PC."]), (history.FILTER_PHONES, ["Vom Handy."]),
                         (history.FILTER_COMPUTERS, ["Vom Laptop."]),
                         (history.FILTER_ALL, ["Vom Laptop.", "Vom Handy.", "Am PC."])):
        hw.origin.setCurrentIndex(hw.origin.findData(which))
        assert [hw.table.item(r, 4).text() for r in range(hw.table.rowCount())] == texts
    by_device = hw.stat_labels["by_device"].text()
    assert "Anna" in by_device and "Ben" in by_device and tr("This PC") in by_device
    computers, phones = hw.stat_labels["by_source"].text().splitlines()
    assert ": 4 " in computers and ": 2 " in phones          # words: "Am PC." + "Vom Laptop." / "Vom Handy."
    hw.close()


def test_settings_offer_history_and_last_dictation_keys(app):
    dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG, key="f9", paste_last_key="f10", history_days=7))
    v = dlg.values()
    assert (v["paste_last_key"], v["copy_last_key"], v["history_days"]) == ("f10", "", 7)
    keys = [dlg.paste_key_box.itemData(i) for i in range(dlg.paste_key_box.count())]
    assert keys[0] == "" and "f10" in keys and "ctrl" not in keys and "shift" not in keys
    dlg.paste_key_box.setCurrentIndex(dlg.paste_key_box.findData("f9"))     # same as the hotkey
    dlg.history_box.setCurrentIndex(dlg.history_box.findData(0))
    v = dlg.values()
    assert v["paste_last_key"] == "" and v["history_days"] == 0


def test_setting_up_a_model_source_switches_written_text_on(app, monkeypatch):
    # A new server URL, saved without a test: written text comes on.
    dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG))
    assert not dlg.pl_enabled.isChecked()
    dlg.pl_backend_box.setCurrentIndex(dlg.pl_backend_box.findData("external"))
    dlg.pl_ext_url.setText("http://127.0.0.1:8080/v1")
    assert dlg.values()["polish_enabled"] is True

    # A successful connection test switches it on, a failed one does not.
    monkeypatch.setattr(gui.QMessageBox, "information", lambda *a: None)
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda *a: None)
    cfg = dict(core.DEFAULT_CONFIG, polish_backend="external", polish_external_url="http://127.0.0.1:8080/v1")
    dlg = gui.SettingsDialog(cfg)
    saved = []
    dlg.polish_source_ready.connect(saved.append)
    monkeypatch.setattr(gui.polish, "test_external", lambda *a: (False, "down"))
    dlg.on_test_external()
    assert not dlg.pl_enabled.isChecked() and saved == []
    monkeypatch.setattr(gui.polish, "test_external", lambda *a: (True, "up"))
    dlg.on_test_external()
    assert dlg.pl_enabled.isChecked()
    # ... and is saved at once, without pressing Save.
    assert saved == [{"polish_enabled": True, "polish_backend": "external",
                      "polish_external_url": "http://127.0.0.1:8080/v1", "polish_external_model": "",
                      "polish_external_key": "", "polish_model": core.DEFAULT_CONFIG["polish_model"],
                      "polish_device": core.DEFAULT_CONFIG["polish_device"]}]

    # Turned off by hand in this dialog: it stays off.
    dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG, polish_enabled=True))
    dlg.pl_enabled.setChecked(False)
    dlg.pl_backend_box.setCurrentIndex(dlg.pl_backend_box.findData("external"))
    dlg.pl_ext_url.setText("http://127.0.0.1:8080/v1")
    dlg.on_test_external()
    assert dlg.values()["polish_enabled"] is False


def test_main_window_saves_a_ready_model_source_at_once(window, monkeypatch):
    saved = []
    monkeypatch.setattr(core, "save_config", lambda c: saved.append(dict(c)))
    monkeypatch.setattr(window, "_start_polish_if_needed", lambda: None)
    window._on_polish_source_ready({"polish_enabled": True, "polish_backend": "external",
                                    "polish_external_url": "http://127.0.0.1:8080/v1"})
    assert window.cfg["polish_enabled"] is True
    assert saved and saved[-1]["polish_external_url"] == "http://127.0.0.1:8080/v1"
    if hasattr(window, "a_polish"):
        assert window.a_polish.isChecked()


def test_every_ui_string_has_a_german_translation():
    import ast
    import i18n
    from pathlib import Path
    root = Path(gui.__file__).parent
    missing = []
    for name in ("gui.py", "core.py", "polish.py", "history.py", "pie.py", "bot.py", "answer.py", "updater.py",
                 "claude_code.py", "person_bot.py", "store_consent.py", "phone_dialog.py", "welcome.py"):
        for n in ast.walk(ast.parse((root / name).read_text(encoding="utf-8"))):
            if (isinstance(n, ast.Call) and getattr(n.func, "id", "") == "tr" and n.args
                    and isinstance(n.args[0], ast.Constant) and n.args[0].value not in i18n.DE):
                missing.append(f"{name}:{n.lineno}")
    assert missing == []


# --- the circle: what sits where -------------------------------------------------

def test_pie_ring_defaults_follow_the_modes_and_slots_win():
    import pie
    cfg = {"polish_modes": [{"name": "A", "instructions": "a"}, {"name": "B", "instructions": "b"}]}
    # written text sits at the bottom, the modes around it
    assert [m and m["id"] for m in pie.ring(cfg)] == ["mode:A", "mode:B", pie.CLEAN_ID, None]
    assert pie.default_slots({"polish_modes": []}) == ["", "", pie.CLEAN_ID, ""]
    three = [{"name": n, "instructions": n} for n in "ABC"]
    assert pie.default_slots({"polish_modes": three}) == ["mode:A", "mode:B", pie.CLEAN_ID, "mode:C"]
    four = [{"name": n, "instructions": n} for n in "ABCD"]
    assert pie.default_slots({"polish_modes": four}) == ["mode:A", "mode:B", pie.CLEAN_ID, "mode:D"]
    # saved places win; an id that no longer exists (a removed mode, the old
    # "as spoken" entry) leaves the place empty
    cfg["pie_slots"] = ["builtin:raw", "mode:B", "builtin:lang:es", "mode:Gone"]
    ring = pie.ring(cfg)
    assert ring[0] is None and ring[1]["instructions"] == "b" and ring[3] is None
    assert ring[2]["instructions"] == "Translate the text into natural Spanish."


def test_pie_drop_swaps_and_empties():
    import pie
    start = ["mode:A", "mode:B", pie.CLEAN_ID, ""]
    assert pie.drop(start, pie.CLEAN_ID, 0) == [pie.CLEAN_ID, "mode:B", "mode:A", ""]
    assert pie.drop(start, "builtin:lang:fr", 3)[3] == "builtin:lang:fr"
    assert pie.drop(start, "", 1) == ["mode:A", "", pie.CLEAN_ID, ""]
    assert pie.drop(start, pie.CLEAN_ID, 9) == start


class FakeBackend:
    def __init__(self, title):
        self.title = title
        self.calls = 0

    def get_info(self, deep=True):
        self.calls += 1
        return wm.WMInfo("thunderbird", self.title, 10, 20, "markiert")


def test_hotkey_press_reads_the_window_context(window, app, monkeypatch):
    backend = FakeBackend("Angebot Müller - Mozilla Thunderbird")
    monkeypatch.setattr(wm, "get_backend", lambda: backend)
    window.on_press()                 # tap: recording starts, context is read
    window._context_thread.join(2)
    window.on_release()
    assert window.context == wm.WMInfo("thunderbird", "Angebot Müller - Mozilla Thunderbird", 10, 20, "markiert")
    backend.title = "Other window"
    window.on_press()                 # second tap only stops: the context stays
    window.on_release()
    assert backend.calls == 1 and window.context.window_title.startswith("Angebot")
    assert wait_for(lambda: window.typed, app)


def test_settings_keep_the_bot_and_save_it_after_a_passed_test(app, monkeypatch):
    dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG))
    assert dlg.values()["bot_url"] == ""              # no bot unless one is set up
    dlg.bot_url.setText(" http://127.0.0.1:8642/v1 ")
    dlg.bot_key.setText("geheim")
    v = dlg.values()
    assert (v["bot_url"], v["bot_key"], v["bot_model"]) == ("http://127.0.0.1:8642/v1", "geheim", "")
    saved = []
    dlg.bot_ready.connect(saved.append)
    monkeypatch.setattr(gui.QMessageBox, "information", lambda *a: None)
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda *a: None)
    monkeypatch.setattr(gui.bot, "test_connection", lambda *a: (False, "down"))
    dlg.on_test_bot()
    assert saved == []
    monkeypatch.setattr(gui.bot, "test_connection", lambda *a: (True, "up"))
    dlg.on_test_bot()
    assert saved == [{"bot_url": "http://127.0.0.1:8642/v1", "bot_key": "geheim", "bot_model": "",
                      "bot_send_context": True, "bot_send_screenshot": False, "bot_reasoning": "none",
                      "claude_code_enabled": False, "claude_code_own_setup": False,
                      "pi_enabled": False, "pi_own_setup": False, "pi_model": "",
                      "claude_code_effort": "", "pi_thinking": ""}]


def test_tools_allowed_on_a_card_count_for_the_conversation_or_for_good(window, monkeypatch):
    import claude_code
    monkeypatch.setattr(claude_code, "program", lambda: "/usr/bin/claude")
    saved = []
    monkeypatch.setattr(core, "save_config", lambda c: saved.append(dict(c)))
    once, always = types.SimpleNamespace(), types.SimpleNamespace()
    window._allow_claude_tools(once, ["mcp__claude_ai_Gmail__create_draft", "Bash"], False)
    assert once.allow_once == ["mcp__claude_ai_Gmail__create_draft"] and saved == []
    window._allow_claude_tools(always, ["mcp__claude_ai_Gmail__search"], True)
    assert window.cfg["claude_code_allowed_tools"] == ["mcp__claude_ai_Gmail__search"] and len(saved) == 1

    # The settings switch it on and can forget what was allowed for good.
    dlg = gui.SettingsDialog(dict(window.cfg))
    assert not dlg.values()["claude_code_own_setup"] and "claude_code_allowed_tools" not in dlg.values()
    dlg.claude_own.setChecked(True)
    dlg.claude_forget_btn.click()
    assert dlg.values()["claude_code_own_setup"] and dlg.values()["claude_code_allowed_tools"] == []


def test_ask_your_bot_streams_the_answer_with_the_window_context(window, app, monkeypatch):
    sent = []

    class FakeClient:
        def __init__(self, url, key, model, reasoning=""):
            sent.append((url, key, model))

        response_id = ""

        def stream(self, messages, previous=""):
            sent.append(messages)
            yield "Der Kunde wollte "
            yield "1.200 € zahlen."
    monkeypatch.setattr(gui.bot, "BotClient", FakeClient)
    window.cfg.update(bot_url="http://127.0.0.1:8642/v1", bot_key="k", bot_send_context=True)
    window.context = wm.WMInfo("thunderbird", "Angebot Müller - Mozilla Thunderbird")
    window.on_ask_bot("Was wollte der Kunde zahlen?")
    window._ask_thread.join(2)
    assert wait_for(lambda: window._answers[-1].text() == "Der Kunde wollte 1.200 € zahlen.", app)
    assert sent[0] == ("http://127.0.0.1:8642/v1", "k", "")
    assert "Angebot Müller" in sent[1][0]["content"] and sent[1][1]["content"] == "Was wollte der Kunde zahlen?"
    # Insert pastes the answer into the window that was active before.
    pasted = []
    monkeypatch.setattr(window, "paste_last", lambda refocus=False, text=None: pasted.append((refocus, text)))
    window._answers[-1].insert_btn.click()
    assert pasted == [(True, "Der Kunde wollte 1.200 € zahlen.")]
    # Context switched off: only the question goes out.
    window.cfg["bot_send_context"] = False
    window.on_ask_bot("Noch eine Frage")
    window._ask_thread.join(2)
    assert "Angebot" not in sent[-1][0]["content"]
    for w in list(window._answers):
        w.close()


def test_an_unreachable_bot_shows_a_sentence(window, app, monkeypatch):
    import requests

    class DeadClient:
        def __init__(self, *a):
            pass

        response_id = ""

        def stream(self, messages, previous=""):
            raise requests.ConnectionError("refused")
            yield
    monkeypatch.setattr(gui.bot, "BotClient", DeadClient)
    window.cfg.update(bot_url="http://127.0.0.1:9/v1")
    window.on_ask_bot("Hallo?")
    window._ask_thread.join(2)
    assert wait_for(lambda: "127.0.0.1:9" in window._answers[-1].status.text(), app)
    for w in list(window._answers):
        w.close()


def test_the_ask_entry_turns_a_dictation_into_a_question(window, app, monkeypatch):
    asked = []
    window.bridge.ask_bot.disconnect()
    window.bridge.ask_bot.connect(lambda q, r: asked.append(q if not r else (q, r)))
    window.on_press()                 # tap: recording starts
    window.on_release()
    window.stop_and_transcribe({"id": gui.pie.ASK_ID, "name": "Ask your bot"})
    window.recording_active = False
    assert wait_for(lambda: asked, app)
    assert asked == ["Hallo Welt, das ist ein Test."] and not window.typed


def test_without_written_text_the_circle_offers_only_the_bot(window, app):
    window.cfg.update(polish_enabled=False, bot_url="http://127.0.0.1:8642/v1", pie_slots=None)
    window._pie_start()
    assert [m["id"] if m else None for m in window._pie_modes] == [None, None, None, gui.pie.ASK_ID]
    window._pie_stop()
    window.cfg.update(bot_url="")
    window._pie_modes = []
    window._pie_start()
    assert window._pie_modes == []          # no bot, no written text: no circle


def test_an_update_shows_in_the_tray_and_installs_with_one_click(window, app, monkeypatch):
    import updater
    u = updater.Update("0.9.4", "", "dictate_0.9.4_amd64.deb", "file:///feed/")
    notes = []
    monkeypatch.setattr(window, "_tell", lambda msg, urgency="normal", timeout_ms=0: notes.append(msg))
    window._on_update_checked(u, "", False)
    assert window.a_update.isVisible() and "0.9.4" in window.a_update.text() and len(notes) == 1
    assert not window.update_btn.isHidden() and "0.9.4" in window.update_btn.text()
    window._on_update_checked(u, "", False)          # the next daily check: no second notification
    assert len(notes) == 1
    steps, started, quit_called = [], [], []
    monkeypatch.setattr(gui.updater, "check", lambda cfg: u)
    monkeypatch.setattr(gui.updater, "download", lambda upd: steps.append("download") or "/tmp/folder")
    monkeypatch.setattr(gui.updater, "install", lambda folder, upd: steps.append(("install", folder)) or ["/usr/bin/dictate"])
    monkeypatch.setattr(gui.subprocess, "Popen", lambda cmd, **kw: started.append(cmd))
    monkeypatch.setattr(gui.QApplication, "quit", lambda: quit_called.append(True))
    window.install_update()
    assert wait_for(lambda: quit_called, app)
    assert steps == ["download", ("install", "/tmp/folder")]
    assert started and started[0][-1] == "/usr/bin/dictate"


def test_a_failed_update_says_why_and_keeps_running(window, app, monkeypatch):
    import updater
    window._update = updater.Update("0.9.4", "", "x.deb", "file:///feed/")
    notes, quit_called = [], []
    monkeypatch.setattr(window, "_tell", lambda msg, urgency="normal", timeout_ms=0: notes.append(msg))
    monkeypatch.setattr(gui.QApplication, "quit", lambda: quit_called.append(True))

    def bad(upd):
        raise updater.UpdateError("Der Download passt nicht zur Signatur.")
    monkeypatch.setattr(gui.updater, "check", lambda cfg: None)
    monkeypatch.setattr(gui.updater, "download", bad)
    window.install_update()
    assert wait_for(lambda: notes, app)
    assert "Signatur" in notes[0] and not quit_called and not window._updating


def test_an_update_replaced_in_the_feed_since_the_check_installs_the_newer_one(window, app, monkeypatch):
    import updater
    window._update = updater.Update("0.9.4+dev51", "", "dictate_0.9.4+dev51_amd64.deb", "file:///feed/")
    newer = updater.Update("0.9.4+dev52", "", "dictate_0.9.4+dev52_amd64.deb", "file:///feed/")
    got, quit_called = [], []
    monkeypatch.setattr(gui.updater, "check", lambda cfg: newer)
    monkeypatch.setattr(gui.updater, "download", lambda upd: got.append(upd.file) or "/tmp/folder")
    monkeypatch.setattr(gui.updater, "install", lambda folder, upd: ["/usr/bin/dictate"])
    monkeypatch.setattr(gui.subprocess, "Popen", lambda cmd, **kw: None)
    monkeypatch.setattr(gui.QApplication, "quit", lambda: quit_called.append(True))
    window.install_update()
    assert wait_for(lambda: quit_called, app)
    assert got == ["dictate_0.9.4+dev52_amd64.deb"]


def test_checking_by_hand_asks_before_installing(window, app, monkeypatch):
    import updater
    u = updater.Update("0.9.4", "", "x.deb", "file:///feed/")
    installs, infos, notes = [], [], []
    monkeypatch.setattr(window, "install_update", lambda: installs.append(True))
    monkeypatch.setattr(window, "_tell", lambda *a, **kw: notes.append(a))
    monkeypatch.setattr(gui.QMessageBox, "information", lambda *a: infos.append(a[2]))
    monkeypatch.setattr(window, "_ask_update", lambda upd: False)         # Cancel
    window._on_update_checked(u, "", True)
    assert installs == [] and notes == [] and window.a_update.isVisible()   # still offered in the menu
    monkeypatch.setattr(window, "_ask_update", lambda upd: True)          # Install
    window._on_update_checked(u, "", True)
    assert installs == [True]
    window._on_update_checked(None, "", True)                              # nothing new
    assert infos == [gui.tr("Brepper Dictate is up to date ({version}).", version=updater.current_version())]


def test_the_window_picture_is_taken_only_when_the_bot_may_get_it(window, app, monkeypatch):
    from PyQt6.QtGui import QImage
    grabbed = []

    class Backend:
        can_grab = True

        def active_window_id(self):
            return 4242

        def get_info(self, deep=True):
            return wm.WMInfo()

    class Screen:
        def grabWindow(self, wid):
            grabbed.append(wid)
            img = QImage(3000, 1500, QImage.Format.Format_RGB32)
            img.fill(0x336699)
            from PyQt6.QtGui import QPixmap
            return QPixmap.fromImage(img)
    monkeypatch.setattr(wm, "get_backend", lambda: Backend())
    monkeypatch.setattr(gui.QGuiApplication, "primaryScreen", lambda: Screen())
    window.cfg.update(bot_url="http://127.0.0.1:8642/v1", bot_send_screenshot=False)
    window._grab_window()
    assert grabbed == [] and window.context_image is None          # switched off: no picture at all
    window.cfg.update(bot_send_screenshot=True)
    window._grab_window()
    assert grabbed == [4242] and window.context_image.width() == 3000
    jpeg = gui.jpeg_of(window.context_image)
    from PyQt6.QtGui import QImage as Q
    small = Q.fromData(jpeg, "JPEG")
    assert jpeg[:2] == b"\xff\xd8" and (small.width(), small.height()) == (1600, 800)
    window.cfg.update(bot_url="")
    window._grab_window()
    assert window.context_image is None                               # no bot: nothing taken


def test_the_picture_and_the_thinking_level_go_to_the_bot(window, app, monkeypatch):
    from PyQt6.QtGui import QImage
    seen = []

    class FakeClient:
        def __init__(self, url, key, model, reasoning=""):
            seen.append(reasoning)

        response_id = ""

        def stream(self, messages, previous=""):
            seen.append(messages)
            yield "ok"
    monkeypatch.setattr(gui.bot, "BotClient", FakeClient)
    img = QImage(100, 50, QImage.Format.Format_RGB32)
    img.fill(0xffffff)
    window.context_image = img
    window.cfg.update(bot_url="http://x/v1", bot_send_screenshot=True, bot_reasoning="none")
    window.on_ask_bot("Was steht da?")
    window._ask_thread.join(2)
    assert seen[0] == "none"
    user = seen[1][1]["content"]
    assert user[0] == {"type": "text", "text": "Was steht da?"}
    assert user[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    for w in list(window._answers):
        w.close()


def test_the_bot_place_has_a_half_with_and_one_without_the_picture(window, app, monkeypatch):
    window.cfg.update(polish_enabled=False, bot_url="http://127.0.0.1:8642/v1", pie_slots=None,
                      bot_send_screenshot=True, bot_reasoning="none")
    left = gui.pie.LEFT

    def pick(*moves):
        window._pie_start()
        for dx, dy in moves:
            window.tracker.rel_move(dx, dy)
        return window._pie_stop()
    # The left place: the upper half sends the picture, the lower one not.
    assert gui.pie.upper_half(left, 4) == 1
    assert pick((-100, -30))["picture"] is True
    assert pick((-100, 30))["picture"] is False
    # Out on the arc the half stays the one the pointer left through, even
    # when the arc's piece lies in the other half.
    lower_then_up = pick((-100, 30), (-60, -150))         # ends on the arc above the upper half
    assert lower_then_up["picture"] is False and lower_then_up.get("choice")
    upper_then_down = pick((-100, -30), (-60, 150))
    assert upper_then_down["picture"] is True and upper_then_down.get("choice")
    # Back inside the circle the half follows the pointer again.
    assert pick((-100, -30), (-100, 0), (100, 60))["picture"] is False
    # An arrow key: the picture, as before.
    window._pie_start()
    window.tracker.set_segment(left)
    assert window._pie_stop()["picture"] is True
    # Without the picture setting the place is not split.
    window.cfg["bot_send_screenshot"] = False
    assert "picture" not in pick((-100, 30))

    # "Without picture" keeps the picture taken at the hotkey press out of the question.
    from PyQt6.QtGui import QImage
    seen = []

    class FakeClient:
        def __init__(self, url, key, model, reasoning=""):
            pass

        response_id = ""

        def stream(self, messages, previous=""):
            seen.append(messages)
            yield "ok"
    monkeypatch.setattr(gui.bot, "BotClient", FakeClient)
    window.cfg["bot_send_screenshot"] = True
    img = QImage(100, 50, QImage.Format.Format_RGB32)
    img.fill(0xffffff)
    window.context_image = img
    window.on_ask_bot("Setz Milch auf die Liste", "", False)
    window._ask_thread.join(2)
    assert isinstance(seen[0][-1]["content"], str)          # text only, no picture
    for w in list(window._answers):
        w.close()


def test_the_outer_arc_picks_how_long_the_bot_thinks(window, app, monkeypatch):
    window.cfg.update(polish_enabled=False, bot_url="http://127.0.0.1:8642/v1", pie_slots=None, bot_reasoning="none")
    window._pie_start()
    ask = window._pie_modes.index(next(m for m in window._pie_modes if m))     # the place on the left
    assert ask == gui.pie.LEFT
    window.tracker.rel_move(-100, 0)                       # into "Ask your bot", inside the circle
    assert window.tracker.segment == ask and window.tracker.sub is None
    window.tracker.rel_move(-150, -60)                     # further out, upper part of the left side
    assert window.tracker.sub is not None
    chosen = window._pie_stop()
    levels = [c[0] for c in gui.bot.REASONING_CHOICES]
    assert chosen["id"] == gui.pie.ASK_ID and chosen["choice"] in levels
    # The level from the arc goes to the bot instead of the setting.
    seen = []

    class FakeClient:
        def __init__(self, url, key, model, reasoning=""):
            seen.append(reasoning)

        response_id = ""

        def stream(self, messages, previous=""):
            yield "ok"
    monkeypatch.setattr(gui.bot, "BotClient", FakeClient)
    window.on_ask_bot("Frage", "medium")
    window._ask_thread.join(2)
    window.on_ask_bot("Frage")
    window._ask_thread.join(2)
    assert seen == ["medium", "none"]
    for w in list(window._answers):
        w.close()


def test_settings_have_five_pages_with_the_rare_knobs_under_advanced(app):
    dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG))
    assert [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())] == [
        gui.tr("General"), gui.tr("Circle"), gui.tr("Written text"), gui.tr("Bot"), gui.tr("Advanced")]
    advanced = dlg.tabs.widget(dlg.TAB_ADVANCED).widget()
    for w in (dlg.threshold_box, dlg.paste_key_box, dlg.local_threads_box, dlg.pl_timeout_box,
              dlg.pl_profiles_edit, dlg.update_feed_edit):
        assert advanced.isAncestorOf(w)
    general = dlg.tabs.widget(dlg.TAB_GENERAL).widget()
    for w in (dlg.key_box, dlg.provider_box, dlg.vocab_edit, dlg.history_box):
        assert general.isAncestorOf(w)
    assert dlg.tabs.widget(dlg.TAB_CIRCLE).widget().isAncestorOf(dlg.pl_ring)


def test_example_modes_show_in_the_interface_language_but_reach_the_model_as_tested(app, monkeypatch):
    import i18n
    import pie
    monkeypatch.setattr(i18n, "_lang", "de")
    dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG))
    dlg._show_entry(pie.mode_id("Englisch"))                 # a click on the entry
    assert dlg.entry_instr.toPlainText() == "Übersetze den Text in natürliches Englisch."
    assert dlg.values()["polish_modes"] is None              # untouched: keeps following the examples
    dlg._new_mode()
    dlg.entry_name.setText("Pirat")
    dlg._entry_renamed()
    dlg.entry_instr.setPlainText("Schreib wie ein Pirat.")
    modes = dlg.values()["polish_modes"]
    assert modes[0] == {"name": "Englisch", "instructions": pie.DEFAULT_MODES[0]["instructions"]}
    assert modes[-1] == {"name": "Pirat", "instructions": "Schreib wie ein Pirat."}
    assert pie.mode_id("Pirat") in dlg.values()["pie_slots"]  # placed on the first empty place


def test_an_own_entry_goes_to_an_agent_and_can_be_removed(app, monkeypatch):
    import pie
    cfg = dict(core.DEFAULT_CONFIG, bot_url="http://127.0.0.1:8642/v1")
    dlg = gui.SettingsDialog(cfg)
    dlg._new_mode()
    dlg.entry_name.setText("To-do")
    dlg._entry_renamed()
    dlg.entry_instr.setPlainText("Put this on my to-do list.")
    assert dlg.entry_output.isHidden() or not dlg.entry_form.isRowVisible(dlg.entry_output)
    dlg.entry_target.setCurrentIndex(dlg.entry_target.findData("bot"))
    assert dlg.entry_form.isRowVisible(dlg.entry_output)
    dlg.entry_output.setCurrentIndex(dlg.entry_output.findData(pie.OUT_TYPE))
    todo = dlg.values()["polish_modes"][-1]
    assert todo == {"name": "To-do", "instructions": "Put this on my to-do list.", "target": "bot",
                    "output": pie.OUT_TYPE}
    entry = next(e for e in pie.catalog({**cfg, "polish_modes": [todo]}) if e["name"] == "To-do")
    assert entry["backend"] == "bot" and pie.is_agent_mode(entry) and not entry.get("setup")
    # Claude not set up: the entry waits, its place stays empty while dictating.
    waiting = next(e for e in pie.catalog({**cfg, "polish_modes": [dict(todo, target="claude")]}) if e["name"] == "To-do")
    assert waiting.get("setup")
    dlg._delete_mode()
    assert all(m["name"] != "To-do" for m in dlg.values()["polish_modes"] or [])
    assert pie.mode_id("To-do") not in (dlg.values()["pie_slots"] or [])


def test_builtin_entries_say_what_they_do(app):
    import pie
    dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG))
    dlg._show_entry(pie.CLEAN_ID)
    assert dlg.entry_info.text() and not dlg.entry_form.isRowVisible(dlg.entry_instr)
    dlg._show_entry("builtin:lang:fr")
    assert "French" in dlg.entry_info.text() or "Französisch" in dlg.entry_info.text()


def test_a_mode_for_an_agent_opens_the_answer_window_with_its_instructions(window, app, monkeypatch):
    import pie
    sent = []

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        response_id = ""

        def stream(self, messages, previous=""):
            sent.append(messages)
            yield "Erledigt."
    monkeypatch.setattr(gui.bot, "BotClient", FakeClient)
    monkeypatch.setattr(gui, "QCursor", types.SimpleNamespace(pos=lambda: gui.QPoint(300, 300)))
    window.cfg.update(bot_url="http://x/v1")
    window.on_ask_bot("Milch kaufen", backend="bot", task="Put this on my to-do list.")
    win = window._answers[-1]
    try:
        assert wait_for(lambda: win.text() == "Erledigt.", app)
        user = [m for m in sent[0] if m["role"] == "user"][0]
        text = user["content"] if isinstance(user["content"], str) else user["content"][0]["text"]
        assert text.startswith("Put this on my to-do list.") and "Milch kaufen" in text
    finally:
        win.close()


def test_a_mode_for_an_agent_can_type_its_answer_in(window, app, monkeypatch):
    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def stream(self, messages, previous=""):
            yield gui.bot.Progress("searching")
            yield "Sehr geehrte Damen und Herren"
    monkeypatch.setattr(gui.bot, "BotClient", FakeClient)
    window.cfg.update(bot_url="http://x/v1")
    assert window._agent_text("bot", "", "", "Formal.", "hallo") == "Sehr geehrte Damen und Herren"
    assert gui.task_question("", "hallo") == "hallo"


def test_first_start_walks_through_the_pages(app):
    dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG))
    dlg.start_guided()
    assert dlg.tabs.tabBar().isHidden() and dlg.tabs.currentIndex() == dlg.TAB_GENERAL
    assert not dlg.back_btn.isEnabled()
    dlg.next_btn.click()
    assert dlg.tabs.currentIndex() == dlg.TAB_POLISH and dlg.next_btn.text() == gui.tr("Next")
    dlg.next_btn.click()
    assert dlg.tabs.currentIndex() == dlg.TAB_BOT
    dlg.bot_url.setText("http://127.0.0.1:8642/v1")
    dlg.next_btn.click()
    assert dlg.tabs.currentIndex() == dlg.TAB_CIRCLE and dlg.next_btn.text() == gui.tr("Finish")
    import pie
    assert pie.ASK_ID in dlg.pl_ring.slots                  # the bot from the step before is on the circle
    dlg.back_btn.click()
    assert dlg.tabs.currentIndex() == dlg.TAB_BOT
    dlg._go(3)
    dlg.next_btn.click()
    assert dlg.result() == gui.QDialog.DialogCode.Accepted
    assert dlg.values()["bot_url"] == "http://127.0.0.1:8642/v1"


def test_main_window_welcomes_when_nothing_can_recognise_speech(window, monkeypatch):
    """First start: the three steps of welcome.py; "Set it up myself"
    leads to the whole set-up as before."""
    import welcome
    calls = []
    monkeypatch.setattr(window, "open_settings", lambda **kw: calls.append(kw))

    def chose(way):
        def run(dlg):
            dlg.choice = way
            return gui.QDialog.DialogCode.Accepted
        return run
    monkeypatch.setattr(welcome.WelcomeDialog, "exec", chose(welcome.USE_LOCAL))
    window.first_run()
    assert calls == []
    monkeypatch.setattr(welcome.WelcomeDialog, "exec", chose(welcome.USE_ADVANCED))
    window.first_run()
    assert calls == [{"guided": True}]


def test_every_question_gets_its_own_window_headed_with_where_it_was_asked(window, app, monkeypatch):
    release = threading.Event()

    class SlowClient:
        def __init__(self, *a, **kw):
            pass

        response_id = ""

        def stream(self, messages, previous=""):
            yield "Erste "
            release.wait(2)
            yield "Antwort"
    monkeypatch.setattr(gui.bot, "BotClient", SlowClient)
    monkeypatch.setattr(gui, "QCursor", types.SimpleNamespace(pos=lambda: gui.QPoint(300, 300)))
    window.cfg.update(bot_url="http://x/v1")
    window.context = wm.WMInfo("brave", "Paid YouTube Collaboration | Proton Mail - Brave")
    try:
        window.on_ask_bot("Was antworte ich?")
        first = window._answers[-1]
        window.context = wm.WMInfo("thunderbird", "Angebot Müller - Mozilla Thunderbird")
        window.on_ask_bot("Und hier?")
        second = window._answers[-1]
        assert first is not second and len(window._answers) == 2
        assert (first.head_app.text(), first.head_title.full_text()) == (
            "Brave", "Paid YouTube Collaboration — Proton Mail")
        assert second.head_app.text() == "Thunderbird"
        assert second.anchor() != first.anchor()               # not stacked exactly on top of the first
        release.set()
        assert wait_for(lambda: first.text() == "Erste Antwort" and second.text() == "Erste Antwort", app)
        first.close()
        assert window._answers == [second]
    finally:
        release.set()
        for w in list(window._answers):
            w.close()


def test_a_follow_up_sends_the_whole_conversation(window, app, monkeypatch):
    sent = []
    previous_ids = []

    class FakeClient:
        def __init__(self, url, key, model, reasoning=""):
            sent.append(reasoning)

        response_id = ""

        def stream(self, messages, previous=""):
            sent.append(messages)
            previous_ids.append(previous)
            self.response_id = f"resp_{len(sent) // 2}"
            yield f"Antwort {len(sent) // 2}"
    monkeypatch.setattr(gui.bot, "BotClient", FakeClient)
    window.cfg.update(bot_url="http://x/v1", bot_send_context=True)
    window.context = wm.WMInfo("thunderbird", "Angebot Müller - Mozilla Thunderbird")
    window.on_ask_bot("Schreib eine Antwort", "low")
    win = window._answers[-1]
    try:
        assert wait_for(lambda: win.text() == "Antwort 1" and not win.busy(), app)
        win.input.setPlainText("Kürzer bitte")
        win._submit()
        assert wait_for(lambda: win.text() == "Antwort 2" and not win.busy(), app)
        second = sent[3]
        assert sent[2] == "low"                                  # the thinking level stays for the conversation
        assert "Angebot Müller" in second[0]["content"]           # the window context is still there
        assert [m["role"] for m in second[1:]] == ["user", "assistant", "user"]
        assert second[2]["content"] == "Antwort 1" and second[3]["content"] == "Kürzer bitte"
        # Dictated while this window had the focus: into its field, nothing typed elsewhere.
        window._answer_target = win
        window.on_transcribed("und freundlicher")
        assert win.input.toPlainText() == "und freundlicher" and not window.typed
        # "Ask your bot" while it had the focus: sent there as the next turn.
        window._answer_target = win
        window.on_ask_bot("Noch eine Frage")
        assert len(window._answers) == 1
        assert wait_for(lambda: win.text() == "Antwort 3", app)
        assert sent[5][-1] == {"role": "user", "content": "Noch eine Frage"}
        # Each follow-up names the answer before it, so the service carries on with what its tools found.
        assert previous_ids == ["", "resp_1", "resp_2"]
    finally:
        for w in list(window._answers):
            w.close()


def test_a_workstation_code_pasted_as_key_or_address_opens_the_link(app):
    code = "dictate://setup?server=http%3A%2F%2Fws.example.ts.net%3A8001&token=dk_abc&name=Workstation"
    for field in ("api_key_edit", "server_url_edit"):
        dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG, provider="dictate_server"))
        getattr(dlg, field).setText(code)
        assert wait_for(lambda: dlg.result() == gui.QDialog.DialogCode.Accepted, app)
        assert dlg.want_link and dlg.link_code == code
        v = dlg.values()
        assert "dictate://" not in v["server_token"] and "dictate://" not in v["server_url"]
    # The section sits at the top of General, before the speech recognition.
    dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG))
    page = dlg.tabs.widget(dlg.TAB_GENERAL).widget()
    assert dlg.link_btn.mapTo(page, gui.QPoint(0, 0)).y() < dlg.provider_box.mapTo(page, gui.QPoint(0, 0)).y()


def test_in_toggle_mode_the_circle_stays_until_the_second_press(window, app, monkeypatch):
    window.cfg.update(polish_enabled=True, pie_slots=None, polish_modes=[{"name": "E-Mail", "instructions": "mail"}])
    chosen = []
    monkeypatch.setattr(window, "stop_and_transcribe", lambda mode=None: chosen.append(mode))
    window.on_press()                 # first tap: recording and circle
    window.on_release()
    assert window.recording_active and window.tracker.active          # still open after letting go
    window.tracker.set_segment(0)     # the pointer went to the first place
    window.on_press()                 # second tap: written with that place
    window.on_release()
    assert not window.tracker.active and not window.recording_active
    assert chosen and chosen[0] and chosen[0]["name"] == "E-Mail"


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="PrintWindow is Windows")
def test_windows_photographs_another_programs_window_as_it_is_drawn(app, caplog):
    # A real window in another process (the tests themselves run Qt offscreen,
    # whose windows have no Windows handle), as with the window you dictate into.
    import logging
    import os
    import subprocess
    caplog.set_level(logging.DEBUG, logger=core.log.name)
    script = (
        "import time\n"
        "from PyQt6.QtGui import QColor, QPalette\n"
        "from PyQt6.QtWidgets import QApplication, QWidget\n"
        "a = QApplication([])\n"
        "w = QWidget()\n"
        "p = w.palette(); p.setColor(QPalette.ColorRole.Window, QColor(200, 30, 30)); w.setPalette(p)\n"
        "w.setAutoFillBackground(True)\n"
        "w.resize(240, 160); w.show()\n"
        "for _ in range(20): a.processEvents(); time.sleep(0.05)\n"
        "print(int(w.winId()), flush=True)\n"
        "for _ in range(200): a.processEvents(); time.sleep(0.05)\n")
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True,
                            env={**os.environ, "QT_QPA_PLATFORM": "windows"})
    try:
        hwnd = int(proc.stdout.readline())
        image = gui.grab_hwnd(hwnd)
    finally:
        proc.kill()
    assert image is not None and image.width() >= 200, caplog.text
    c = image.pixelColor(image.width() // 2, image.height() // 2)
    assert c.red() > 150 and c.green() < 90           # the window's own colour, not black


def test_ask_claude_in_the_circle_asks_claude_code_and_keeps_to_it(window, app, monkeypatch):
    """"Ask Claude" opens an answer window that asks the user's Claude Code,
    its follow-ups too; "Ask your bot" stays with the bot service."""
    import claude_code
    used, models = [], []

    class FakeClaude:
        def __init__(self, cfg, reasoning="", model="", allow_once=()):
            used.append("claude")
            models.append((model, reasoning))

        response_id = ""

        def stream(self, messages, previous=""):
            self.response_id = "sess-1"
            yield "Von Claude."

    class FakeBot:
        def __init__(self, url, key, model, reasoning=""):
            used.append("bot")

        response_id = ""

        def stream(self, messages, previous=""):
            yield "Vom Bot."
    monkeypatch.setattr(claude_code, "ClaudeCodeClient", FakeClaude)
    monkeypatch.setattr(gui.bot, "BotClient", FakeBot)
    window.cfg.update(bot_url="http://x/v1")
    window.on_ask_bot("Frage", "max", True, "claude", "opus")
    win = window._answers[-1]
    try:
        assert wait_for(lambda: win.text() == "Von Claude." and not win.busy(), app)
        win.input.setPlainText("Und weiter?")
        win._submit()
        assert wait_for(lambda: len(used) == 2 and not win.busy(), app)
        window.on_ask_bot("Andere Frage")
        assert wait_for(lambda: window._answers[-1].text() == "Vom Bot.", app)
        assert used == ["claude", "claude", "bot"]
        assert models == [("opus", "max"), ("opus", "max")]              # the circle's model and level, follow-up too
    finally:
        for w in list(window._answers):
            w.close()


def test_claude_and_pi_think_as_long_as_their_setting_unless_the_circle_says(window, app, monkeypatch):
    import claude_code
    import pi_agent
    levels = []

    class Fake:
        def __init__(self, cfg, reasoning="", model="", allow_once=()):
            levels.append(reasoning)

        response_id = ""

        def stream(self, messages, previous=""):
            yield "ok"
    monkeypatch.setattr(claude_code, "ClaudeCodeClient", Fake)
    monkeypatch.setattr(pi_agent, "PiClient", Fake)
    window.cfg.update(bot_url="http://x/v1", claude_code_effort="low", pi_thinking="medium")
    try:
        for args in (("claude",), ("pi",), ("claude", "high")):
            window.on_ask_bot("Frage", args[1] if len(args) > 1 else "", True, args[0])
            assert wait_for(lambda: not window._answers[-1].busy(), app)
        assert levels == ["low", "medium", "high"]                       # the setting, the setting, the circle
        window.cfg.update(claude_code_effort="")
        window.on_ask_bot("Frage", "", True, "claude")
        assert wait_for(lambda: len(levels) == 4 and not window._answers[-1].busy(), app)
        assert levels[3] == ""                                           # Claude Code's own
    finally:
        for w in list(window._answers):
            w.close()


def test_a_conversation_goes_on_in_a_terminal_here_or_as_a_command_to_copy(window, app, monkeypatch):
    """Claude Code's session opens in a terminal on this PC; Hermes' too when
    it runs here, else its command is copied for the computer it runs on."""
    import claude_code
    import terminal
    opened = []
    monkeypatch.setattr(terminal, "open_terminal", lambda argv, cwd: opened.append((argv, cwd)) or True)
    monkeypatch.setattr(terminal, "hermes_program", lambda: "/home/u/.local/bin/hermes")
    monkeypatch.setattr(claude_code, "program", lambda: "/usr/bin/claude")

    class FakeClaude:
        response_id = ""

        def __init__(self, *a, **kw):
            pass

        def stream(self, messages, previous=""):
            self.response_id = "c-1"
            yield "Von Claude."

    class FakeBot:
        response_id = session_id = session_profile = ""

        def __init__(self, url, *a, **kw):
            pass

        def stream(self, messages, previous=""):
            self.session_id, self.session_profile = "h-1", "ben"
            yield "Vom Bot."
    monkeypatch.setattr(claude_code, "ClaudeCodeClient", FakeClaude)
    monkeypatch.setattr(gui.bot, "BotClient", FakeBot)
    try:
        window.on_ask_bot("Frage", "", True, "claude", "")
        win = window._answers[-1]
        assert wait_for(lambda: win.text() == "Von Claude." and not win.busy(), app)
        assert win.terminal_btn.isVisibleTo(win)
        win.terminal_btn.click()
        assert opened[-1] == (["/usr/bin/claude", "--resume", "c-1"], str(claude_code.WORK_DIR))

        window.cfg.update(bot_url="http://127.0.0.1:8642/p/ben/v1")          # Hermes on this computer
        window.on_ask_bot("Frage")
        win = window._answers[-1]
        assert wait_for(lambda: win.text() == "Vom Bot." and not win.busy(), app)
        win.terminal_btn.click()
        assert opened[-1][0] == ["/home/u/.local/bin/hermes", "-p", "ben", "--resume", "h-1"]

        window.cfg.update(bot_url="http://100.64.0.2:8765/v1")                 # the workstation answers
        window.on_ask_bot("Frage")
        win = window._answers[-1]
        assert wait_for(lambda: win.text() == "Vom Bot." and not win.busy(), app)
        n = len(opened)
        win.terminal_btn.click()
        assert len(opened) == n and QApplication.clipboard().text() == "hermes -p ben --resume h-1"
        assert "hermes -p ben --resume h-1" in win.status.text()
    finally:
        for w in list(window._answers):
            w.close()


def test_the_circle_sits_on_the_real_pointer(window, app, monkeypatch):
    """The dot is the pointer: its real position is read on each tick, the
    mouse counts (evdev, without the pointer's acceleration) do not count,
    and near the edge of the screen the pointer goes to the circle's centre."""
    from PyQt6.QtCore import QPoint
    monkeypatch.setattr(gui.pie, "follows_pointer", lambda: True)
    monkeypatch.setattr(gui.pie, "use_overlay", lambda: True)
    monkeypatch.setattr(gui.sys, "platform", "linux")
    where = {"pos": QPoint(5, 5)}                           # the top left corner: the circle must move in
    moved_to = []
    monkeypatch.setattr(gui.QCursor, "pos", staticmethod(lambda: QPoint(where["pos"])))
    monkeypatch.setattr(gui.QCursor, "setPos", staticmethod(lambda p: moved_to.append(QPoint(p)) or where.update(pos=QPoint(p))))
    window.cfg.update(polish_enabled=False, bot_url="http://127.0.0.1:8642/v1", pie_slots=None)
    window._pie_start()
    try:
        centre = window._pie.geometry().center()
        assert moved_to and abs(moved_to[0].x() - centre.x()) <= 1 and abs(moved_to[0].y() - centre.y()) <= 1
        window.tracker.rel_move(400, 0)                     # mouse counts: ignored
        window._pie_tick()
        assert window.tracker.segment is None
        where["pos"] = QPoint(moved_to[0].x() - 120, moved_to[0].y())     # the real pointer, 120 px to the left
        window._pie_tick()
        assert window.tracker.segment == gui.pie.LEFT and window.tracker.vector() == (-120.0, 0.0)
    finally:
        window._pie_stop()


def _real_pointer(monkeypatch, start):
    """The circle on the real pointer (X11, Windows), the pointer at start."""
    from PyQt6.QtCore import QPoint
    monkeypatch.setattr(gui.pie, "follows_pointer", lambda: True)
    monkeypatch.setattr(gui.pie, "use_overlay", lambda: True)
    monkeypatch.setattr(gui.sys, "platform", "linux")
    where = {"pos": QPoint(*start)}
    monkeypatch.setattr(gui.QCursor, "pos", staticmethod(lambda: QPoint(where["pos"])))
    monkeypatch.setattr(gui.QCursor, "setPos", staticmethod(lambda p: where.update(pos=QPoint(p))))
    return where


def test_a_click_on_a_place_picks_it_and_the_release_takes_it_after_switching_windows(window, app, monkeypatch):
    """Hold, click "Ask your bot" on the circle: the circle folds into the
    pill and the click does not reach the window under the circle. Clicks
    into other windows keep the mode; the release takes it."""
    from PyQt6.QtCore import QPoint
    where = _real_pointer(monkeypatch, (400, 300))
    done = []
    monkeypatch.setattr(window, "stop_and_transcribe", lambda mode=None: done.append(mode))
    monkeypatch.setattr(window, "_active_wid", lambda: "w")
    window.cfg.update(mode="ptt", polish_enabled=False, bot_url="http://127.0.0.1:8642/v1", pie_slots=None)
    window.on_press()
    assert window._pie.isVisible() and not window._pie._catching     # the centre lets a Ctrl+click through
    c = QPoint(window._pie.centre)
    where["pos"] = QPoint(c.x() - 120, c.y())                        # onto the place at 9 o'clock
    window._pie_tick()
    assert window.tracker.segment == gui.pie.LEFT and window._pie._catching
    window.on_click()
    assert not window._pie.isVisible() and window._pill.isVisible()
    assert window._clicks == 0                                       # a pick, not a Ctrl+click on a window
    ask = window._pie_modes[gui.pie.LEFT]
    assert window._pill.label.startswith(ask["name"])
    where["pos"] = QPoint(c.x() + 300, c.y() + 150)                  # into another window
    window.on_click()
    assert window._pill.isVisible() and window._pill.anchor == where["pos"] and not window._pie.isVisible()
    assert window._pill.label.startswith(ask["name"])                # the mode stays
    window._pie_tick()
    window.press_time -= 2                                           # a real hold
    window.on_release()
    assert done and done[0]["id"] == ask["id"]
    assert not window._pill.isVisible()


def test_in_toggle_mode_the_pick_and_the_pill_work_the_same(window, app, monkeypatch):
    """Press once, click a place, click into another window, press again:
    the same as holding the key."""
    from PyQt6.QtCore import QPoint
    where = _real_pointer(monkeypatch, (400, 300))
    done = []
    monkeypatch.setattr(window, "stop_and_transcribe", lambda mode=None: done.append(mode))
    monkeypatch.setattr(window, "_active_wid", lambda: "w")
    window.cfg.update(mode="toggle", polish_enabled=False, bot_url="http://127.0.0.1:8642/v1", pie_slots=None)
    window.on_press()
    window.on_release()                                              # the key is let go: still recording
    assert window.recording_active and window._pie.isVisible()
    c = QPoint(window._pie.centre)
    where["pos"] = QPoint(c.x() - 120, c.y())
    window._pie_tick()
    window.on_click()
    assert window._pill.isVisible() and not window._pie.isVisible()
    where["pos"] = QPoint(c.x() + 300, c.y() + 150)
    window.on_click()
    window.on_press()                                                # the second press ends it
    assert done and done[0]["id"] == window._pie_modes[gui.pie.LEFT]["id"]
    assert not window._pill.isVisible() and not window.recording_active


def test_a_window_added_while_folded_flashes_the_strip_beside_the_pill(window, app, monkeypatch):
    """A double click into a window with the circle folded: the strip with
    its picture shows beside the pill for a moment, then fades away."""
    from PyQt6.QtCore import QPoint
    from PyQt6.QtGui import QImage
    where = _real_pointer(monkeypatch, (400, 300))
    wids = iter(["w-press"])
    monkeypatch.setattr(window, "_active_wid", lambda: next(wids, "w-click"))
    monkeypatch.setattr(window, "_window_picture", lambda **kw: QImage(4, 4, QImage.Format.Format_RGB32))

    class Backend:
        def get_info(self, deep=True):
            return gui.wm.WMInfo(app_name="thunderbird", window_title="Rechnung")
    monkeypatch.setattr(gui.wm, "get_backend", lambda: Backend())
    window.cfg.update(mode="ptt", polish_enabled=False, bot_url="http://127.0.0.1:8642/v1", pie_slots=None,
                      bot_send_screenshot=True)
    window.on_press()
    try:
        c = QPoint(window._pie.centre)
        where["pos"] = QPoint(c.x() + 300, c.y())
        window.on_add_window()
        assert wait_for(lambda: len(window.sources) == 1, app)
        assert window._pill.isVisible() and window._strip.isVisible() and window._strip.flashing
        assert len(window._strip.tiles) == 1 and window._strip.tiles[0][0] is not None
        window._strip._start_fade()                                  # the moment is over
        assert wait_for(lambda: not window._strip.isVisible(), app)
        assert window._pill.isVisible()
    finally:
        window._pie_stop()


def test_windows_gathered_in_a_terminal_go_in_as_picture_paths_after_the_text(window, app, monkeypatch, tmp_path):
    """Hotkey in a terminal (Claude Code there), a double click into the
    browser: no bot. The release types the dictation and, on the same line,
    the path of the browser's picture, saved as a PNG."""
    from PyQt6.QtCore import QPoint
    from PyQt6.QtGui import QImage
    where = _real_pointer(monkeypatch, (400, 300))
    monkeypatch.setattr(gui.core, "SHOTS_DIR", tmp_path / "shots")
    wids = iter(["w-term"])
    monkeypatch.setattr(window, "_active_wid", lambda: next(wids, "w-browser"))
    forced = []

    def picture(force=False):
        forced.append(force)
        image = QImage(8, 6, QImage.Format.Format_RGB32)
        image.fill(0x3366cc)
        return image
    monkeypatch.setattr(window, "_window_picture", picture)
    apps = iter(["gnome-terminal-server"])

    class Backend:
        def get_info(self, deep=True):
            return gui.wm.WMInfo(app_name=next(apps, "brave-browser"), window_title="claude")
    monkeypatch.setattr(gui.wm, "get_backend", lambda: Backend())
    monkeypatch.setattr(gui.polish, "active_window", lambda: ("gnome-terminal-server", "claude"))
    window.cfg.update(mode="ptt", polish_enabled=False, bot_url="http://127.0.0.1:8642/v1", pie_slots=None,
                      bot_send_screenshot=False)
    window.on_press()
    assert window._press_in_terminal()
    c = QPoint(window._pie.centre)
    where["pos"] = QPoint(c.x() + 300, c.y())
    window.on_click()
    window.on_click()                                                # double click into the browser
    assert wait_for(lambda: len(window.sources) == 1, app)
    assert forced[-1] is True                                        # its picture, though the bot gets none
    assert window._pie_lock is None and window._pill.label == gui.tr("Verbatim")     # no bot here
    pasted = []
    monkeypatch.setattr(gui.core, "paste_alone", lambda text, app="": pasted.append(text))
    window.press_time -= 2
    window.on_release()
    assert wait_for(lambda: pasted, app)
    shots = sorted((tmp_path / "shots").glob("window-*.png"))
    assert len(shots) == 1 and QImage(str(shots[0])).width() == 8
    # The text, a space, then the path pasted alone: Claude Code takes it as a dragged-in picture.
    assert window.typed == ["Hallo Welt, das ist ein Test.", " "] and pasted == [str(shots[0])]


def test_resting_on_the_pill_opens_the_circle_and_leaving_folds_it(window, app, monkeypatch):
    """A click into a window without a pick: the pill says Verbatim. The
    pointer resting on the pill opens the circle there; moving far away
    folds it again, and the release types as spoken."""
    from PyQt6.QtCore import QPoint
    where = _real_pointer(monkeypatch, (400, 300))
    done = []
    monkeypatch.setattr(window, "stop_and_transcribe", lambda mode=None: done.append(mode))
    monkeypatch.setattr(window, "_active_wid", lambda: "w")
    window.cfg.update(mode="ptt", polish_enabled=False, bot_url="http://127.0.0.1:8642/v1", pie_slots=None)
    window.on_press()
    c = QPoint(window._pie.centre)
    where["pos"] = QPoint(c.x() + 260, c.y())                        # beside the circle: a window
    window._pie_tick()
    assert not window._pie._catching
    window.on_click()
    assert window._pill.isVisible() and window._pill.label == gui.tr("Verbatim")
    where["pos"] = window._pill.geometry().center()
    window._pie_tick()                                               # resting starts
    assert not window._pie.isVisible()
    window._pill_hover_since -= 1                                    # ... and lasts
    window._pie_tick()
    assert window._pie.isVisible() and window._pie_reopened and not window._pill.isVisible()
    p = QPoint(window._pie.centre)
    where["pos"] = QPoint(p.x(), p.y() + 600)                        # far away
    window._pie_tick()
    assert not window._pie.isVisible() and window._pill.isVisible()
    where["pos"] = window._pill.geometry().center()                  # once more onto the pill, with a pick
    window._pie_lock = (gui.pie.LEFT, [], None)
    window._pill_hover_since = 0.0
    window._pie_tick()
    window._pill_hover_since -= 1
    window._pie_tick()
    assert window._pie.isVisible()
    where["pos"] = QPoint(window._pie.centre)                        # the centre now catches the click
    window._pie_tick()
    assert window._pie._catching
    window.on_click()                                                # and picks Verbatim
    assert window._pie_lock is None and window._pill.label == gui.tr("Verbatim")
    window.press_time -= 2
    window.on_release()
    assert done == [None]


def test_a_double_click_while_the_circle_is_open_brings_the_window_too(window, app, monkeypatch):
    """Two left clicks in quick succession do what the middle button does;
    one left click, or two slow ones, only switch the window."""
    from PyQt6.QtGui import QImage
    wids = iter(["w-press"])
    monkeypatch.setattr(window, "_active_wid", lambda: next(wids, "w-click"))
    monkeypatch.setattr(window, "_window_picture", lambda **kw: QImage(4, 4, QImage.Format.Format_RGB32))

    class Backend:
        def get_info(self, deep=True):
            return gui.wm.WMInfo(app_name="thunderbird", window_title="Rechnung")
    monkeypatch.setattr(gui.wm, "get_backend", lambda: Backend())
    window.cfg.update(mode="ptt", bot_url="http://x/v1", threshold=0.0, pie_slots=None)
    window.on_press()
    assert window.recording_active and window.tracker.active
    slow = QApplication.styleHints().mouseDoubleClickInterval() / 1000 + 0.1
    window.on_click()
    time.sleep(slow)
    window.on_click()                                                # too slow: no double click
    time.sleep(0.4)
    app.processEvents()
    assert window.recording_active and window.sources == []
    time.sleep(slow)
    window.on_click()
    window.on_click()                                                # double click: the window comes along
    assert wait_for(lambda: len(window.sources) == 1, app)
    assert window.recording_active
    assert window._pie_lock is None                                  # no mode is picked for the user


def test_a_middle_click_while_the_circle_is_open_brings_one_more_window(window, app, monkeypatch):
    """Key held, a left click on another window: no cancel, nothing sent along;
    a middle click: that window's title and picture go with the question,
    the window at the press stays out."""
    from PyQt6.QtGui import QImage
    seen = []

    class FakeClient:
        def __init__(self, url, key, model, reasoning=""):
            pass

        response_id = ""

        def stream(self, messages, previous=""):
            seen.append(messages)
            yield "ok"
    monkeypatch.setattr(gui.bot, "BotClient", FakeClient)
    wids = iter(["w-press", "w-click", "w-click"])
    monkeypatch.setattr(window, "_active_wid", lambda: next(wids, "w-click"))
    pic = QImage(40, 20, QImage.Format.Format_RGB32)
    pic.fill(0x00ff00)
    monkeypatch.setattr(window, "_window_picture", lambda **kw: QImage(pic))

    class Backend:
        def get_info(self, deep=True):
            return gui.wm.WMInfo(app_name="thunderbird", window_title="Rechnung März")
    monkeypatch.setattr(gui.wm, "get_backend", lambda: Backend())
    window.cfg.update(mode="ptt", bot_url="http://x/v1", bot_send_screenshot=True, polish_enabled=True,
                      threshold=0.0, pie_slots=None)
    window.on_press()
    assert window.recording_active and window.tracker.active
    window.bridge.click.emit()                                       # left: another window, nothing more
    app.processEvents()
    time.sleep(0.3)
    app.processEvents()
    assert window.recording_active and window.sources == []          # not cancelled, not sent along
    window.bridge.add_window.emit()                                  # middle: this window comes along
    app.processEvents()
    assert window.recording_active                                   # not cancelled
    assert wait_for(lambda: len(window.sources) == 1, app)
    window.bridge.add_window.emit()                                  # the same window again: once
    app.processEvents()
    time.sleep(0.3)
    app.processEvents()
    assert len(window.sources) == 1 and window._pie.badge == 1
    assert not window._pie.isVisible() and window._pill.isVisible()  # folded into the pill beside the click
    assert window._pill.windows == 1 and "1 window" in window._pill.text()
    window._pie_reopen(window._pill.anchor)                          # the pointer rests on the pill: the circle again
    window._show_strip()                                             # the strip above the circle shows it
    assert window._strip.isVisible() and len(window._strip.tiles) == 1 and window._strip.tiles[0][1] == "Thunderbird"
    assert window._strip.tiles[0][0] is not None                     # with its picture
    window.press_time -= 2                                           # a real hold, not a Ctrl+click
    window.context = gui.wm.WMInfo(app_name="firefox", window_title="Shop")
    window.on_ask_bot("Passt die Rechnung zur Bestellung?")
    window._ask_thread.join(3)
    system, user = seen[0][0]["content"], seen[0][1]["content"]
    assert "1 window" in system and "thunderbird" in system and "firefox" not in system
    assert [p["type"] for p in user] == ["text", "image_url"]
    assert window.sources == []                                      # the next question starts afresh
    import sources
    answer_win = window._answers[-1]
    thumbs = answer_win.sources_box.findChildren(sources._Thumb)
    assert answer_win.sources_box.isVisibleTo(answer_win) and [t.number for t in thumbs] == [1]
    big = sources.show_picture(thumbs[0].tile, 1)                    # a click opens it large
    assert big is not None and "Thunderbird" in big.windowTitle()
    big.close()
    window._pie_stop()
    assert not window._strip.isVisible()
    for w in list(window._answers):
        w.close()
    window.cancel_recording()


def test_a_quick_ctrl_click_is_the_program_s_shortcut_not_a_dictation(window, app, monkeypatch):
    monkeypatch.setattr(window, "_active_wid", lambda: None)
    window.cfg.update(mode="ptt", threshold=0.0, pie_slots=None, polish_enabled=True)
    window.on_press()
    window.bridge.click.emit()
    app.processEvents()
    window.on_release()
    time.sleep(0.4)
    app.processEvents()
    assert not window.recording_active and window.transcribed == [] and window.typed == []


def test_a_click_goes_through_the_circle_to_the_window_below(app):
    o = gui.pie.PieOverlay()
    assert o.windowFlags() & gui.Qt.WindowType.WindowTransparentForInput


# --- closing hides into the tray, starting again shows the window ---------------------

class _Close:
    """A QCloseEvent as the window manager sends it (spontaneous) or as Quit,
    an update or the session end send it."""
    def __init__(self, spontaneous):
        self._spontaneous, self.ignored = spontaneous, False

    def spontaneous(self):
        return self._spontaneous

    def ignore(self):
        self.ignored = True


class _Tray:
    def __init__(self, visible=True):
        self.visible = visible

    def isVisible(self):
        return self.visible


def test_closing_by_hand_hides_into_the_tray_and_says_so_once(window, monkeypatch):
    quits, notes, saved = [], [], []
    monkeypatch.setattr(gui.QApplication, "quit", lambda: quits.append(True))
    monkeypatch.setattr(core, "notify", lambda msg, urgency="normal", timeout_ms=1500: notes.append(msg))
    monkeypatch.setattr(core, "save_config", lambda c: saved.append(dict(c)))
    window.tray = _Tray()
    window.show()
    first = _Close(spontaneous=True)
    window.closeEvent(first)
    assert first.ignored and not window.isVisible() and not quits
    assert len(notes) == 1 and "background" in notes[0]
    assert saved[-1]["tray_hint_shown"] is True
    window.show()
    window.closeEvent(_Close(spontaneous=True))
    assert len(notes) == 1 and not quits                      # the notice comes once


def test_quit_from_the_menu_or_without_a_tray_quits(window, monkeypatch):
    quits = []
    monkeypatch.setattr(gui.QApplication, "quit", lambda: quits.append(True))
    monkeypatch.setattr(core, "notify", lambda *a, **kw: None)
    window.tray = _Tray()
    asked = _Close(spontaneous=False)                         # Quit, an update, the session end
    window.closeEvent(asked)
    assert not asked.ignored and quits == [True]
    window.tray = None                                        # no tray: nothing would bring it back
    window.closeEvent(_Close(spontaneous=True))
    assert quits == [True, True]
    window.tray = _Tray(visible=False)
    window.closeEvent(_Close(spontaneous=True))
    assert quits == [True, True, True]


def test_starting_again_shows_the_running_window(window, app, monkeypatch):
    monkeypatch.setattr(gui, "SHOW_SERVER", f"brepper-test-{time.monotonic_ns()}")
    shown = []
    monkeypatch.setattr(window, "show_window", lambda: shown.append(True))
    assert gui.ask_running_to_show() is False                 # nobody listens yet
    server = gui.listen_for_show(window)
    assert server.isListening()
    assert gui.ask_running_to_show() is True
    assert wait_for(lambda: shown, app)
    server.close()


# --- the workstation asks to keep this PC's dictations (store_consent.py) --------------------

def test_the_workstation_asks_to_keep_dictations_and_stops(window, app, monkeypatch):
    import store_consent
    window.cfg.update(provider="dictate_server", server_url="http://ws:8000", server_token="dk_a",
                      link={"name": "Office PC", "token": "dk_a"})
    reports, notes, questions = [], [], []
    monkeypatch.setattr(store_consent, "report", lambda cfg, yes: reports.append(yes))
    monkeypatch.setattr(window, "on_notify", lambda msg, urgency, ms: notes.append(msg))

    def ask(parent, name, answered):
        questions.append(name)
        answered(True)
    monkeypatch.setattr(store_consent, "ask", ask)
    window._on_store_request(store_consent.ASKED, window.cfg, {"store_dictations": "ask"})
    assert questions == ["Office PC"] and store_consent.wants_store(window.cfg)
    assert wait_for(lambda: reports == [True], app)
    # The workstation stops asking: a short note, and no store=1 any more.
    window._on_store_request(store_consent.STOPPED, window.cfg, {"store_dictations": "off"})
    assert not store_consent.wants_store(window.cfg) and store_consent.known(window.cfg) == {"store": "off"}
    assert len(notes) == 1 and "Office PC" in notes[0]
    # A stale "ask" that /api/privacy no longer confirms asks nothing.
    window._on_store_request(store_consent.ASKED, window.cfg, {"store_dictations": "off"})
    assert questions == ["Office PC"] and len(notes) == 1


def test_the_keep_question_counts_closing_as_no(app):
    import store_consent
    from i18n import tr
    got = []
    box = store_consent.ask(None, "Office PC", got.append)
    assert "Office PC" in box.text()
    box.reject()                      # closed without a choice
    assert got == [False]
    box = store_consent.ask(None, "Office PC", got.append)
    next(b for b in box.buttons() if b.text() == tr("Allow")).click()
    assert got == [False, True]


def test_tabs_of_one_browser_window_come_along_one_by_one(window, monkeypatch):
    front = {"wid": 7, "title": "Docs - Brave"}
    monkeypatch.setattr(window, "_active_wid", lambda: front["wid"])
    monkeypatch.setattr(window, "_active_title", lambda: front["title"])
    monkeypatch.setattr(window, "_window_picture", lambda force=False: None)
    monkeypatch.setattr(gui.wm, "get_backend", lambda: gui.wm.Backend())
    window.recording_active = True
    window.sources, window._pie_lock = [], (0, [], None)
    window._press_wid, window._press_title = 7, "Docs - Brave"
    front["title"] = "Mail - Brave"
    window._add_clicked_source()
    front["title"] = "Wiki - Brave"
    window._add_clicked_source()
    window._add_clicked_source()                           # the same tab again
    assert [s["title"] for s in window.sources] == ["Mail - Brave", "Wiki - Brave"]


def test_windows_clicked_while_dictating_a_follow_up_go_with_it(window, app, monkeypatch):
    """Dictated into an answer window's field with another window clicked
    meanwhile, then sent with Enter: that window's context and picture go
    with the follow-up. The answer window itself is no picture of its own."""
    from PyQt6.QtGui import QImage
    sent = []

    class FakeClient:
        def __init__(self, url, key, model, reasoning=""):
            pass

        response_id = ""

        def stream(self, messages, previous=""):
            sent.append(messages)
            yield "ok"
    monkeypatch.setattr(gui.bot, "BotClient", FakeClient)
    window.cfg.update(bot_url="http://x/v1", bot_send_screenshot=True, bot_send_context=True)
    window.context = wm.WMInfo("brave", "Festplatte A - Brave")
    window.on_ask_bot("Ist das eine gute Festplatte?")
    win = window._answers[-1]
    try:
        assert wait_for(lambda: win.text() == "ok" and not win.busy(), app)
        # The key goes down in the answer window: no picture of Brepper's own window.
        monkeypatch.setattr(window, "_focused_answer", lambda: win)
        monkeypatch.setattr(window, "_window_picture", lambda force=False: pytest.fail("no picture of the answer window"))
        window._answer_target = window._focused_answer()
        window._grab_window()
        assert window.context_image is None and window._source_tiles() == []
        img = QImage(100, 50, QImage.Format.Format_RGB32)
        img.fill(0xffffff)
        window.sources = [{"info": wm.WMInfo("brave", "Festplatte B - Brave"), "image": img}]
        window.on_transcribed("Und wie ist diese hier?")
        assert window.sources == [] and len(win.pending_sources) == 1
        # Named above the field while the question is still being written.
        assert win.pending.isVisibleTo(win) and "1 picture" in win.pending.text()
        assert "Festplatte B" in win.pending.text()
        win._submit()
        assert wait_for(lambda: len(sent) == 2 and not win.busy(), app)
        # Under the question in the conversation: the picture and "1 picture attached".
        assert not win.pending.isVisibleTo(win) and "thumb/asked0" in win.view.images
        assert "1 picture attached" in win.view.toPlainText()
        assert "brepper:picture/0" in win.view.toHtml()       # the picture shows, a click opens it large
        last = sent[1][-1]["content"]
        assert last[0]["text"].startswith("Und wie ist diese hier?") and "Festplatte B" in last[0]["text"]
        assert last[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
        assert win.pending_sources == []
    finally:
        for w in list(window._answers):
            w.close()


def test_the_window_at_the_press_comes_along_only_when_double_clicked(window, monkeypatch):
    """Double-clicked windows are what the question is about: the one at the
    press is one of them only when double-clicked too; an answer window of
    Brepper's never."""
    front = {"wid": 7, "title": "Shop - Brave"}
    monkeypatch.setattr(window, "_active_wid", lambda: front["wid"])
    monkeypatch.setattr(window, "_active_title", lambda: front["title"])
    monkeypatch.setattr(window, "_window_picture", lambda force=False: None)
    monkeypatch.setattr(gui.wm, "get_backend", lambda: gui.wm.Backend())
    window.recording_active = True
    window.sources, window._answer_target = [], None
    window._press_wid, window._press_title = 7, "Shop - Brave"
    window._add_clicked_source()
    assert [s["title"] for s in window.sources] == ["Shop - Brave"]
    window.sources, window._answer_target = [], object()            # pressed in an answer window
    window._add_clicked_source()
    assert window.sources == []


def test_the_circle_stays_open_while_the_pointer_goes_to_the_strip(window, app, monkeypatch):
    """Opened again from the pill, the circle folds once the pointer leaves
    it, but not on the way to the strip of windows nor on it: a tile far
    out to the side can still be clicked away."""
    import math
    from PyQt6.QtCore import QPoint
    from PyQt6.QtGui import QImage
    where = _real_pointer(monkeypatch, (700, 500))
    monkeypatch.setattr(gui.wm, "get_backend", lambda: gui.wm.Backend())
    window.cfg.update(mode="ptt", polish_enabled=False, bot_url="http://127.0.0.1:8642/v1", pie_slots=None,
                      bot_send_screenshot=True)
    window.on_press()
    try:
        pic = QImage(4, 4, QImage.Format.Format_RGB32)
        window.sources = [{"wid": n, "title": f"W{n} - Brave", "info": gui.wm.WMInfo(app_name="brave", window_title=f"W{n}"),
                           "image": pic, "thread": None} for n in range(1, 6)]
        window._pie_fold(QPoint(700, 500))
        window._pie_reopen(QPoint(700, 500))
        window._sources_changed()
        strip, c = window._strip, window._pie.geometry().center()
        assert strip.isVisible() and window._pie_reopened
        outer = strip.mapToGlobal(strip._tile_rect(4).center().toPoint())
        far = gui.pie.ring_outer(window._pie.modes, window.tracker.segment, window.tracker.path) + gui.pie.DEAD_ZONE
        assert math.hypot(outer.x() - c.x(), outer.y() - c.y()) > far     # the tile lies beyond the fold line
        segment = window.tracker.segment
        for step in (0.5, 0.8, 1.0):                 # on the way there, then on the tile
            where["pos"] = QPoint(round(c.x() + (outer.x() - c.x()) * step), round(c.y() + (outer.y() - c.y()) * step))
            window._pie_tick()
            assert window._pie.isVisible() and window._pie_open
        assert window.tracker.segment == segment     # the place picked stays
        window.on_click()
        assert [s["wid"] for s in window.sources] == [1, 2, 3, 4]
        where["pos"] = QPoint(c.x(), c.y() + 600)    # away from both: it folds as before
        window._pie_tick()
        assert not window._pie_open
    finally:
        window._pie_stop()


def test_a_click_on_a_tile_of_the_strip_takes_that_window_out(window, app, monkeypatch):
    """The pointer on a tile shows the X; a click there takes the window out
    of the question, and does not fold the circle."""
    from PyQt6.QtGui import QImage
    import sources
    where = _real_pointer(monkeypatch, (400, 300))
    monkeypatch.setattr(gui.wm, "get_backend", lambda: gui.wm.Backend())
    window.cfg.update(mode="ptt", polish_enabled=False, bot_url="http://127.0.0.1:8642/v1", pie_slots=None,
                      bot_send_screenshot=True)
    window.on_press()
    try:
        pic = QImage(4, 4, QImage.Format.Format_RGB32)
        window.sources = [{"wid": n, "title": t, "info": gui.wm.WMInfo(app_name="brave", window_title=t),
                           "image": pic, "thread": None} for n, t in ((1, "A - Brave"), (2, "B - Brave"))]
        window._sources_changed()
        strip = window._strip
        assert strip.isVisible() and len(strip.tiles) == 2
        second = strip.mapToGlobal(strip._tile_rect(1).center().toPoint())
        assert strip.tile_at(second) == 1
        where["pos"] = second
        window.on_click()
        assert [s["title"] for s in window.sources] == ["A - Brave"]
        assert window._pie.isVisible() and window._pie.badge == 1    # the circle stays open
        assert len(window._strip.tiles) == 1
        where["pos"] = strip.mapToGlobal(strip._tile_rect(0).center().toPoint())
        window.on_click()
        assert window.sources == [] and not window._strip.isVisible()
    finally:
        window._pie_stop()


def test_a_long_status_or_an_update_does_not_widen_the_main_window(window, app):
    """A mode with its pieces, an error or an update: the window keeps its
    width (it grew to fit the text and stayed that wide)."""
    window.show()
    app.processEvents()
    width = window.minimumSizeHint().width()
    for msg in ("Recording... (Ask your bot · Claude · Opus · think long)",
                "Error: the service at 127.0.0.1:8642 refused the connection after three tries"):
        window.set_status("error", msg)
        app.processEvents()
        assert window.minimumSizeHint().width() <= width
        assert window.status_label.text() == msg and window.status_label.toolTip() in ("", msg)   # smaller, or shortened
    window.update_btn.setText("Update 0.9.10+dev99")
    window.update_btn.setVisible(True)
    app.processEvents()
    assert window.minimumSizeHint().width() <= width


def test_a_conversation_is_kept_and_opens_again_where_it_was_left(window, app, monkeypatch):
    """Each answer keeps the conversation; from the history's Conversations
    tab it opens in an answer window as it was, and a follow-up carries it
    on with the same bot, from its last answer."""
    sent = []

    class FakeClient:
        def __init__(self, url, key, model, reasoning=""):
            self.response_id = ""
            self.session_id = "20261201_abc"
            self.session_profile = "default"

        def stream(self, messages, previous=""):
            sent.append((list(messages), previous))
            self.response_id = f"resp_{len(sent)}"
            yield f"Answer {len(sent)}: see [the shop](https://shop.example/a)."
    monkeypatch.setattr(gui.bot, "BotClient", FakeClient)
    window.cfg.update(bot_url="http://127.0.0.1:8642/v1", bot_send_context=True)
    window.context = wm.WMInfo("brave", "Disk A - Brave")
    window.on_ask_bot("Is this a good disk?")
    win = window._answers[-1]
    try:
        assert wait_for(lambda: not win.busy() and gui.conversations.PATH.exists(), app)
        win.input.setPlainText("And the price?")
        win._submit()
        assert wait_for(lambda: len(sent) == 2 and not win.busy(), app)
        assert wait_for(lambda: (gui.conversations.load(window.cfg) or [{}])[0].get("turns") == 2, app)
        kept = gui.conversations.load(window.cfg)
        assert len(kept) == 1
        e = kept[0]
        assert e["question"] == "Is this a good disk?" and e["app"] == "brave" and e["response_id"] == "resp_2"
        assert "Answer 1" in e["prefix"] and "And the price?" in e["prefix"] and e["text"].startswith("Answer 2")
        assert e["resume"]["kind"] == "hermes" and e["resume"]["session"] == "20261201_abc"
        win.close()
        app.processEvents()

        # The history window lists it and opens it again.
        window.open_history("conversations")
        h = window._history_win
        assert h.tabs.currentIndex() == 1 and h.talk_table.rowCount() == 1
        assert h.talk_term_btn.isEnabled() and "Answer 2" in h.talk_view.toPlainText()
        h._open_talk()
        again = window._answers[-1]
        assert again is not win and again.question.text() == "Is this a good disk?"
        assert "Answer 1" in again.view.toPlainText() and "Answer 2" in again.view.toPlainText()
        assert not again.busy() and again.text().startswith("Answer 2") and again.terminal_btn.isVisibleTo(again)
        again.input.setPlainText("Any cheaper one?")
        again._submit()
        assert wait_for(lambda: len(sent) == 3 and not again.busy(), app)
        messages, previous = sent[2]
        assert previous == "resp_2"                       # carried on from its last answer
        assert [m["role"] for m in messages][-3:] == ["user", "assistant", "user"]
        assert messages[-1]["content"] == "Any cheaper one?" and messages[-2]["content"].startswith("Answer 2")
        assert wait_for(lambda: gui.conversations.load(window.cfg)[0].get("turns") == 3, app)
        assert len(gui.conversations.load(window.cfg)) == 1           # the same conversation, not a new one
        h.close()
    finally:
        for w in list(window._answers):
            w.close()


def test_no_conversation_is_kept_with_the_history_off(window, app, monkeypatch):
    class FakeClient:
        def __init__(self, *a, **kw):
            self.response_id = ""

        def stream(self, messages, previous=""):
            yield "ok"
    monkeypatch.setattr(gui.bot, "BotClient", FakeClient)
    window.cfg.update(bot_url="http://127.0.0.1:8642/v1", history_days=0)
    window.on_ask_bot("Anything?")
    win = window._answers[-1]
    try:
        assert wait_for(lambda: not win.busy() and win.text() == "ok", app)
        app.processEvents()
        assert not gui.conversations.PATH.exists()
    finally:
        win.close()


def test_the_picture_of_the_window_asked_in_shows_at_once(window, app, monkeypatch):
    """Ask a bot with the picture of the window at the press: it shows in
    the answer window right away, before any answer."""
    from PyQt6.QtGui import QImage

    class SlowClient:
        def __init__(self, *a, **kw):
            self.response_id = ""

        def stream(self, messages, previous=""):
            time.sleep(0.3)
            yield "ok"
    monkeypatch.setattr(gui.bot, "BotClient", SlowClient)
    window.cfg.update(bot_url="http://x/v1", bot_send_screenshot=True)
    window.context = wm.WMInfo("brave", "Disk A - Brave")
    window.context_image = QImage(100, 50, QImage.Format.Format_RGB32)
    window.on_ask_bot("Is this a good disk?")
    win = window._answers[-1]
    try:
        assert win.busy() and win.sources_box.isVisibleTo(win)
        assert wait_for(lambda: not win.busy(), app)
    finally:
        win.close()


def test_remove_keeps_the_windows_from_the_next_question(window, app, monkeypatch):
    sent = []

    class FakeClient:
        def __init__(self, *a, **kw):
            self.response_id = ""

        def stream(self, messages, previous=""):
            sent.append(messages)
            yield "ok"
    monkeypatch.setattr(gui.bot, "BotClient", FakeClient)
    window.cfg.update(bot_url="http://x/v1", bot_send_screenshot=True)
    window.on_ask_bot("First?")
    win = window._answers[-1]
    try:
        assert wait_for(lambda: not win.busy(), app)
        from PyQt6.QtGui import QImage
        window.sources = [{"info": wm.WMInfo("brave", "B - Brave"), "image": QImage(10, 10, QImage.Format.Format_RGB32)}]
        window._keep_sources_for(win)
        assert win.pending.isVisibleTo(win)
        win.pending.linkActivated.emit("drop")
        assert win.pending_sources == [] and not win.pending.isVisibleTo(win)
        win.input.setPlainText("Second?")
        win._submit()
        assert wait_for(lambda: len(sent) == 2 and not win.busy(), app)
        assert sent[1][-1]["content"] == "Second?"           # no picture went along
    finally:
        win.close()


def test_a_question_sent_while_the_answer_comes_goes_right_after(window, app, monkeypatch):
    """Enter while the bot still answers: the field empties, the question is
    named above it and goes as soon as the answer is in. Two of them go as one."""
    sent = []
    gate = threading.Event()

    class SlowClient:
        def __init__(self, *a, **kw):
            self.response_id = ""

        def stream(self, messages, previous=""):
            sent.append(messages)
            if len(sent) == 1:
                gate.wait(5)
            yield f"Answer {len(sent)}"
    monkeypatch.setattr(gui.bot, "BotClient", SlowClient)
    window.cfg.update(bot_url="http://x/v1")
    window.on_ask_bot("First part?")
    win = window._answers[-1]
    try:
        assert win.busy()
        win.input.setPlainText("Second part")
        win._submit()
        win.input.setPlainText("Third part")
        win._submit()
        assert win.input.toPlainText() == "" and win.queued.isVisibleTo(win)
        assert "Second part" in win.queued.text() and len(sent) == 1
        gate.set()
        assert wait_for(lambda: len(sent) == 2 and not win.busy(), app)
        assert sent[1][-1]["content"] == "Second part\n\nThird part"
        assert not win.queued.isVisibleTo(win) and win.text() == "Answer 2"
    finally:
        gate.set()
        win.close()


def test_a_kept_question_goes_back_into_the_field_on_an_error_or_when_asked(window, app, monkeypatch):
    gate = threading.Event()

    class FailingClient:
        def __init__(self, *a, **kw):
            self.response_id = ""

        def stream(self, messages, previous=""):
            gate.wait(5)
            raise RuntimeError("service down")
            yield ""
    monkeypatch.setattr(gui.bot, "BotClient", FailingClient)
    window.cfg.update(bot_url="http://x/v1")
    window.on_ask_bot("First?")
    win = window._answers[-1]
    try:
        win.input.setPlainText("Then this")
        win._submit()
        win.queued.linkActivated.emit("back")                 # "Back into the field"
        assert win.input.toPlainText() == "Then this" and not win.queued.isVisibleTo(win)
        win._submit()
        gate.set()
        assert wait_for(lambda: win._state == "error", app)
        assert win.input.toPlainText() == "Then this"           # not lost
    finally:
        gate.set()
        win.close()


# --- a star on GitHub, asked once (star_ask.py) ---------------------------------------------
def _almost_due(path):
    """999 words on an earlier day: the next dictation today brings the line."""
    path.write_text('{"words": 999, "days": ["2000-01-01"], "state": ""}')


def test_star_line_hidden_on_a_fresh_install(window, app):
    assert not window.star_box.isVisibleTo(window)
    window.on_transcribed("eins zwei drei")
    app.processEvents()
    assert not window.star_box.isVisibleTo(window)
    assert gui.star_ask.load()["words"] == 3


def test_star_line_comes_up_once_and_the_dictation_still_goes_out(window, app, monkeypatch):
    _almost_due(gui.star_ask.PATH)
    notes = []
    monkeypatch.setattr(window, "on_notify", lambda *a: notes.append(a))
    width = window.minimumSizeHint().width()
    window.on_transcribed("Das ist ein Test")
    assert wait_for(lambda: window.typed == ["Das ist ein Test"], app)
    assert wait_for(lambda: window.star_box.isVisibleTo(window), app)
    assert len(notes) == 1
    assert window.star_later_btn.isVisibleTo(window)
    assert "1" in window.star_label.text() and "000" in window.star_label.text()
    assert window.minimumSizeHint().width() <= width          # the line wraps, the window keeps its width
    for b in (window.star_yes_btn, window.star_later_btn, window.star_no_btn):
        assert b.focusPolicy() == gui.Qt.FocusPolicy.NoFocus  # never takes the focus from the dictation
    # More dictations: no second notification.
    for _ in range(5):
        window.on_transcribed("noch ein paar Worte")
        app.processEvents()
    assert len(notes) == 1


def test_star_button_opens_github_and_ends_it(window, app, monkeypatch):
    _almost_due(gui.star_ask.PATH)
    opened = []
    monkeypatch.setattr(gui.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    monkeypatch.setattr(window, "on_notify", lambda *a: None)
    window.on_transcribed("eins")
    assert wait_for(lambda: window.star_box.isVisibleTo(window), app)
    window.star_yes_btn.click()
    assert opened == ["https://github.com/winidi/brepper-dictate"]
    assert not window.star_box.isVisibleTo(window)
    assert gui.star_ask.load()["state"] == gui.star_ask.DONE


@pytest.mark.parametrize("button,state", [("star_no_btn", "done"), ("star_later_btn", "later")])
def test_star_no_and_later(window, app, monkeypatch, button, state):
    _almost_due(gui.star_ask.PATH)
    opened = []
    monkeypatch.setattr(gui.QDesktopServices, "openUrl", lambda url: opened.append(url))
    monkeypatch.setattr(window, "on_notify", lambda *a: None)
    window.on_transcribed("eins")
    assert wait_for(lambda: window.star_box.isVisibleTo(window), app)
    getattr(window, button).click()
    assert not window.star_box.isVisibleTo(window) and opened == []
    assert gui.star_ask.load()["state"] == state


def test_star_line_back_after_a_restart_without_a_notification(app, monkeypatch, tmp_path):
    path = tmp_path / "star_ask.json"
    path.write_text('{"words": 1200, "days": ["2000-01-01", "2000-01-02"], "state": "shown"}')
    monkeypatch.setattr(gui.star_ask, "PATH", path)
    monkeypatch.setattr(history, "HISTORY_PATH", tmp_path / "history.jsonl")
    monkeypatch.setattr(gui.conversations, "PATH", tmp_path / "conversations.json")
    cfg = dict(core.DEFAULT_CONFIG, mode="toggle", threshold=0.0, provider="groq", api_key="gsk_x")
    monkeypatch.setattr(core, "load_config", lambda: dict(cfg))
    monkeypatch.setattr(core, "save_config", lambda c: None)
    monkeypatch.setattr(gui, "_make_listener", lambda *a, **kw: FakeListener())
    notes = []
    monkeypatch.setattr(gui.MainWindow, "on_notify", lambda self, *a: notes.append(a))
    win = gui.MainWindow()
    try:
        assert win.star_box.isVisibleTo(win) and win.star_later_btn.isVisibleTo(win)
        assert notes == []
    finally:
        win.hide()


def test_star_second_time_has_no_later(window, app, monkeypatch):
    gui.star_ask.PATH.write_text('{"words": 4990, "days": ["2000-01-01", "2000-01-02"], "state": "later"}')
    monkeypatch.setattr(window, "on_notify", lambda *a: None)
    window.on_transcribed("eins zwei drei vier fünf sechs sieben acht neun zehn")
    assert wait_for(lambda: window.star_box.isVisibleTo(window), app)
    assert not window.star_later_btn.isVisibleTo(window)


def test_star_failure_never_touches_the_dictation(window, app, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("broken")
    monkeypatch.setattr(gui.star_ask, "count", boom)
    window.on_transcribed("Das kommt trotzdem an")
    assert wait_for(lambda: window.typed == ["Das kommt trotzdem an"], app)
    for _ in range(3):
        app.processEvents()
    assert not window.star_box.isVisibleTo(window)
    assert window.status_label.text() == gui.tr("Ready")


def test_closing_an_answer_window_that_waits_stops_the_turn(window, app, monkeypatch):
    """No network: the bot never answers. Closing the window takes effect at
    once and ends the turn, instead of holding it until the timeout."""
    stopped = threading.Event()
    asked = threading.Event()

    class HangingClient:
        def __init__(self, *a, **kw):
            pass

        response_id = ""

        def stream(self, messages, previous=""):
            asked.set()
            stopped.wait(10)            # like a request that gets no answer
            raise RuntimeError("Stopped.")
            yield ""

        def cancel(self):
            stopped.set()
    monkeypatch.setattr(gui.bot, "BotClient", HangingClient)
    monkeypatch.setattr(gui, "QCursor", types.SimpleNamespace(pos=lambda: gui.QPoint(300, 300)))
    window.cfg.update(bot_url="http://x/v1")
    window.on_ask_bot("Geht das ohne Netz?")
    win = window._answers[-1]
    assert asked.wait(2)
    started = time.monotonic()
    win.close()
    assert time.monotonic() - started < 0.5
    assert not win.isVisible() and window._answers == []
    assert stopped.wait(2)                  # the turn was told to stop
    assert wait_for(lambda: not win.streaming, app)


def test_bot_client_cancel_closes_the_request(monkeypatch):
    import bot

    class Resp:
        closed = False

        def close(self):
            Resp.closed = True
    c = bot.BotClient("http://x/v1")
    c._response = Resp()
    c.cancel()
    assert Resp.closed
    with pytest.raises(RuntimeError):
        c._post("/responses", {}, (1, 1))


def test_claude_without_internet_says_so_at_once(window, app, monkeypatch):
    import claude_code
    started = []

    class Never:
        def __init__(self, *a, **kw):
            started.append(1)
    monkeypatch.setattr(claude_code, "reachable", lambda timeout=3.0: False)
    monkeypatch.setattr(claude_code, "ClaudeCodeClient", Never)
    monkeypatch.setattr(gui, "QCursor", types.SimpleNamespace(pos=lambda: gui.QPoint(300, 300)))
    window.on_ask_bot("Hallo?", backend="claude")
    win = window._answers[-1]
    try:
        assert wait_for(lambda: win._state == "error", app)
        assert "internet" in win.status.text().lower() or "internet" in win.text().lower()
        assert not started                    # Claude Code was never started
    finally:
        win.close()


def test_the_circle_shows_its_centre_even_with_nothing_to_pick(window, app, monkeypatch):
    """Only speech recognition, no written text, no agent: the key still shows
    the circle (its centre), so the user sees it is recording."""
    monkeypatch.setattr(gui.pie, "use_overlay", lambda: True)
    monkeypatch.setattr(gui, "QCursor", types.SimpleNamespace(pos=lambda: gui.QPoint(400, 400),
                                                              setPos=lambda *a: None))
    window.cfg.update(polish_enabled=False, bot_url="", claude_code_enabled=False, pi_enabled=False,
                      circle_hint_shown=True)
    window._pie_start()
    try:
        assert window._pie is not None and window._pie.isVisible()
        assert window._pie.modes == [] and window._pie_modes == []
        assert gui.pie.ring_outer([], None) == gui.pie.DEAD_ZONE
        window._pie.grab()                     # paints without places
    finally:
        assert window._pie_stop() is None      # as spoken


def test_settings_say_when_ask_your_bot_waits_for_an_agent(app, monkeypatch):
    cfg = dict(core.DEFAULT_CONFIG, pie_slots=["", "", "builtin:clean", "builtin:ask"])
    dlg = gui.SettingsDialog(cfg)
    try:
        dlg.show()
        assert not dlg.ask_wait_row.isHidden()
        dlg.bot_url.setText("http://127.0.0.1:8642/v1")
        dlg.tabs.setCurrentIndex(dlg.TAB_BOT)
        dlg.tabs.setCurrentIndex(dlg.TAB_CIRCLE)
        assert dlg.ask_wait_row.isHidden()
    finally:
        dlg.close()


def test_the_bot_page_offers_what_runs_here(app, monkeypatch):
    import agent_finder
    monkeypatch.setattr(agent_finder, "scan", lambda timeout=1.0, home=None: {
        "claude": "", "pi": "",
        "servers": [{"name": "Hermes", "url": "http://127.0.0.1:8642/v1", "key": "hk", "model": "hermes-agent",
                     "ok": True}]})
    dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG))
    try:
        assert wait_for(lambda: dlg.finder_box.count() == 1, app)
        assert not dlg.claude_install_row.isHidden()            # Claude Code missing: its install command
        use = [b for b in dlg.finder_box.itemAt(0).widget().findChildren(gui.QPushButton)][0]
        use.click()
        assert (dlg.bot_url.text(), dlg.bot_key.text(), dlg.bot_model.text()) == (
            "http://127.0.0.1:8642/v1", "hk", "hermes-agent")
    finally:
        dlg.close()


def test_agent_and_circle_steps_after_the_first_dictation(app):
    dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG))
    try:
        dlg.start_guided(extras=True)
        assert dlg.guided_steps == [dlg.TAB_BOT, dlg.TAB_POLISH, dlg.TAB_CIRCLE]
        assert dlg.tabs.currentIndex() == dlg.TAB_BOT and dlg.next_btn.text() == gui.tr("Next")
        dlg.claude_enabled.setEnabled(True)
        dlg.claude_enabled.setChecked(True)
        dlg._go(0)
        assert dlg.next_btn.text() == gui.tr("Next")           # always Next, never "Skip"
        assert dlg.buttons.button(gui.QDialogButtonBox.StandardButton.Cancel).text() == gui.tr("Set up later")
    finally:
        dlg.close()


def test_a_new_bot_also_writes_the_text_of_the_circle(app):
    dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG))
    try:
        assert dlg.bot_for_polish.isHidden()                    # no bot: nothing to offer
        dlg.bot_url.setText("http://127.0.0.1:1234/v1")
        dlg.bot_model.setText("qwen")
        assert not dlg.bot_for_polish.isHidden() and dlg.bot_for_polish.isChecked()
        pc = dlg._polish_cfg()
        assert dlg.pl_enabled.isChecked() and pc["polish_backend"] == "external"
        assert pc["polish_external_url"] == "http://127.0.0.1:1234/v1" and pc["polish_external_model"] == "qwen"
        dlg.bot_for_polish.click()                              # only "Ask your bot" then
        assert not dlg.bot_for_polish.isChecked() and not dlg.pl_enabled.isChecked()
        dlg.bot_url.setText("http://127.0.0.1:11434/v1")         # the user's no stays
        assert not dlg.bot_for_polish.isChecked() and not dlg.pl_enabled.isChecked()
    finally:
        dlg.close()


def test_hermes_is_offered_for_written_text_but_not_ticked(app):
    dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG))
    try:
        dlg.bot_url.setText("http://127.0.0.1:8642/v1")
        assert not dlg.bot_for_polish.isHidden() and not dlg.bot_for_polish.isChecked()
        assert not dlg.pl_enabled.isChecked()
    finally:
        dlg.close()


def test_written_text_with_its_own_model_hides_the_offer(app):
    cfg = dict(core.DEFAULT_CONFIG, polish_enabled=True, polish_backend="builtin", bot_url="http://127.0.0.1:1234/v1")
    dlg = gui.SettingsDialog(cfg)
    try:
        assert dlg.bot_for_polish.isHidden() and dlg._polish_cfg()["polish_backend"] == "builtin"
    finally:
        dlg.close()


def test_saved_bot_without_written_text_is_asked_not_switched(app):
    cfg = dict(core.DEFAULT_CONFIG, bot_url="http://127.0.0.1:1234/v1")
    dlg = gui.SettingsDialog(cfg)
    try:
        assert not dlg.bot_for_polish.isHidden() and not dlg.bot_for_polish.isChecked()
        assert not dlg.pl_enabled.isChecked()
        dlg.bot_for_polish.click()
        assert dlg.pl_enabled.isChecked() and dlg._polish_cfg()["polish_external_url"] == "http://127.0.0.1:1234/v1"
        dlg.bot_url.setText("")                                 # bot gone: its written text too
        assert dlg.bot_for_polish.isHidden() and not dlg.pl_enabled.isChecked()
    finally:
        dlg.close()


def test_qt_warnings_and_thread_errors_reach_the_log(app, monkeypatch):
    lines = []
    monkeypatch.setattr(gui.core.log, "warning", lambda fmt, *a: lines.append(fmt % a))
    monkeypatch.setattr(gui, "_QT_SEEN", {})
    from PyQt6.QtCore import QtMsgType
    for _ in range(8):
        gui._log_qt_message(QtMsgType.QtWarningMsg, None, "UpdateLayeredWindowIndirect failed")
    gui._log_qt_message(QtMsgType.QtDebugMsg, None, "chatter")
    assert len(lines) == 5 and "not logged" in lines[-1] and all("chatter" not in x for x in lines)
    errors = []
    monkeypatch.setattr(gui.core.log, "error", lambda fmt, *a, **k: errors.append(fmt % a))
    monkeypatch.setattr(gui.threading, "excepthook", lambda args: None)
    monkeypatch.setattr(gui.sys, "excepthook", lambda *a: None)
    from PyQt6.QtCore import qInstallMessageHandler
    try:
        gui.log_problems()
        t = gui.threading.Thread(target=lambda: 1 / 0, name="ask-bot")
        t.start()
        t.join()
        assert errors == ["error in thread ask-bot"]
    finally:
        qInstallMessageHandler(None)
