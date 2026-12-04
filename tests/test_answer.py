"""The answer window, offscreen: streaming from a worker thread, buttons, Esc, placement."""
import threading

import pytest

pytest.importorskip("PyQt6")
from PyQt6.QtCore import QEvent, QPoint, Qt  # noqa: E402
from PyQt6.QtGui import QGuiApplication, QTextCursor  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

import answer  # noqa: E402
import theme  # noqa: E402


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app):
    w = answer.AnswerWindow()
    yield w
    w.close()
    w.deleteLater()


def screen_rect():
    return QGuiApplication.primaryScreen().availableGeometry()


def test_waiting_state_shows_question_and_disables_buttons(win):
    win.show_at(screen_rect().center(), "What did the customer want to pay?")
    assert win.isVisible()
    assert win.question.text() == "What did the customer want to pay?"
    assert not win.status.isHidden() and win.status.text()
    assert win.view.isHidden()
    assert win.text() == ""
    assert not win.copy_btn.isEnabled() and not win.insert_btn.isEnabled()


def test_streaming_from_a_worker_thread(app, win):
    win.show_at(screen_rect().center(), "q")
    words = ["**Fifty** ", "euros ", "per ", "month."]

    def worker():
        for w in words:
            win.append_text(w)
        win.finish()

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    app.processEvents()
    assert win.text() == "**Fifty** euros per month."
    assert not win.view.isHidden() and win.status.isHidden()
    assert win.view.toPlainText() == "Fifty euros per month."   # rendered as Markdown
    assert win.copy_btn.isEnabled() and win.insert_btn.isEnabled()
    assert win._state == "done"


def test_finish_without_text_says_so(app, win):
    win.show_at(screen_rect().center(), "q")
    win.finish()
    app.processEvents()
    assert not win.status.isHidden() and win.status.text()
    assert not win.copy_btn.isEnabled()


def test_error_replaces_the_content(app, win):
    win.show_at(screen_rect().center(), "q")
    win.append_text("Half an ")
    threading.Thread(target=win.show_error, args=("The bot is not reachable.",)).start()
    QTest.qWait(50)
    app.processEvents()
    assert win.status.text() == "The bot is not reachable."
    assert theme.ERROR in win.status.styleSheet()
    assert win.view.isHidden() and win.text() == ""
    assert not win.copy_btn.isEnabled() and not win.insert_btn.isEnabled()
    win.append_text("answer")            # a late chunk changes nothing
    assert win.text() == "" and win.view.isHidden()


def test_copy_puts_the_text_on_the_clipboard(win):
    win.show_at(screen_rect().center(), "q")
    win.append_text("Reply text")
    QGuiApplication.clipboard().setText("before")
    win.copy_btn.click()
    assert QGuiApplication.clipboard().text() == "Reply text"
    assert win.isVisible()


def test_insert_emits_the_text_and_closes(win):
    inserted, closed = [], []
    win.insert_requested.connect(inserted.append)
    win.closed.connect(lambda: closed.append(True))
    win.show_at(screen_rect().center(), "q")
    win.append_text("Dear Mr Miller,\n\nthank you.")
    win.insert_btn.click()
    assert inserted == ["Dear Mr Miller,\n\nthank you."]
    assert not win.isVisible() and closed == [True]


def test_esc_closes_and_emits_closed(win):
    closed = []
    win.closed.connect(lambda: closed.append(True))
    win.show_at(screen_rect().center(), "q")
    win.append_text("some answer")
    QTest.keyClick(win.view, Qt.Key.Key_Escape)   # from the focused view up to the window
    assert not win.isVisible() and closed == [True]


def test_losing_activation_keeps_the_window_open(app, win, monkeypatch):
    # GNOME hands the focus straight back to the previous window (focus-stealing
    # prevention); closing on deactivation closed the answer after 0.3 s.
    win.show_at(screen_rect().center(), "q")
    monkeypatch.setattr(win, "isActiveWindow", lambda: True)
    app.sendEvent(win, QEvent(QEvent.Type.ActivationChange))
    monkeypatch.setattr(win, "isActiveWindow", lambda: False)
    app.sendEvent(win, QEvent(QEvent.Type.ActivationChange))
    QTest.qWait(20)
    assert win.isVisible()


def test_close_button_closes(win):
    closed = []
    win.closed.connect(lambda: closed.append(True))
    win.show_at(screen_rect().center(), "q")
    assert win.close_btn.isEnabled()                # also while waiting or after an error
    win.close_btn.click()
    assert not win.isVisible() and closed == [True]


def test_size_grows_with_the_answer_up_to_the_limit(win):
    win.show_at(screen_rect().center(), "q")
    win.append_text("Short.")
    small = win.height()
    assert win.width() == answer.WIDTH and small < answer.MAX_HEIGHT
    win.append_text("\n\n" + "\n\n".join(f"Paragraph {i} with a few words." for i in range(60)))
    assert small < win.height() <= answer.MAX_HEIGHT
    bar = win.view.verticalScrollBar()
    assert bar.maximum() > 0 and bar.value() == bar.maximum()   # stays at the bottom


@pytest.mark.parametrize("corner", ["bottomRight", "topLeft", "topRight", "bottomLeft"])
def test_placement_stays_on_the_screen(win, corner):
    g = screen_rect()
    win.show_at(getattr(g, corner)(), "q")
    win.append_text("\n\n".join(f"Line {i}" for i in range(80)))   # grown to full height
    assert g.contains(win.geometry())


def test_placement_beside_the_pointer(win):
    g = screen_rect()
    p = g.topLeft() + QPoint(40, 40)
    win.show_at(p, "q")
    assert win.x() == p.x() + answer.GAP and win.y() == p.y() + answer.GAP
    p = g.bottomRight() - QPoint(40, 40)    # near the far corner: flips to the other side
    win.show_at(p, "q")
    assert win.geometry().right() == p.x() - answer.GAP - 1
    assert win.geometry().bottom() == p.y() - answer.GAP - 1


def test_a_long_question_wraps_and_the_window_grows_with_it(win):
    win.show_at(screen_rect().center(), "q")
    short = win.height()
    win.show_at(screen_rect().center(), "What did the customer want to pay? " * 6)
    assert win.height() > short and win.width() == answer.WIDTH


# --- drafts: fenced blocks with their own Copy and Insert -------------------------

EMAIL = "Dear Mr Miller,\n\nthe offer follows on Friday.\n\nKind regards"
WITH_DRAFT = f"Here is a draft:\n\n```text\n{EMAIL}\n```\n\nShall I make it shorter?"


def link_hrefs(win):
    """The hrefs of all links in the view, in order."""
    hrefs, block = [], win.view.document().begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            f = it.fragment().charFormat()
            if f.isAnchor() and f.anchorHref() not in hrefs:
                hrefs.append(f.anchorHref())
            it += 1
        block = block.next()
    return hrefs


def click_link(win, href):
    """A real mouse click on the middle of the link with that href."""
    doc = win.view.document()
    block = doc.begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.charFormat().anchorHref() == href:
                cur = QTextCursor(doc)
                cur.setPosition(frag.position() + frag.length() // 2)
                win.view.setTextCursor(cur)
                win.view.ensureCursorVisible()
                pos = win.view.cursorRect(cur).center()
                QTest.mouseClick(win.view.viewport(), Qt.MouseButton.LeftButton, pos=pos)
                return
            it += 1
        block = block.next()
    raise AssertionError(f"no link {href}")


def test_split_blocks_finds_fences_with_and_without_language():
    assert answer.split_blocks("Just prose.") == [("prose", "Just prose.", "")]
    assert answer.split_blocks(WITH_DRAFT) == [
        ("prose", "Here is a draft:\n", ""), ("block", EMAIL, "text"),
        ("prose", "\nShall I make it shorter?", "")]
    two = "A:\n```\none\n```\nB:\n~~~python\nprint(2)\n~~~"
    assert [s for s in answer.split_blocks(two) if s[0] == "block"] == [
        ("block", "one", ""), ("block", "print(2)", "python")]
    # inline code on one line is no fence; a fence inside a list item loses its indent
    assert answer.split_blocks("Run ```ls``` now.") == [("prose", "Run ```ls``` now.", "")]
    assert answer.split_blocks("1. Mail:\n   ```text\n   Hi Anna,\n     indented\n   ```") == [
        ("prose", "1. Mail:", ""), ("block", "Hi Anna,\n  indented", "text")]


def test_split_blocks_while_streaming():
    # a block that is not closed yet runs to the end; a half fence is still prose
    assert answer.split_blocks("Draft:\n\n``") == [("prose", "Draft:\n\n``", "")]
    assert answer.split_blocks("Draft:\n\n```te") == [("prose", "Draft:\n", ""), ("block", "", "te")]
    assert answer.split_blocks("Draft:\n\n```text\nDear Mr Mil") == [
        ("prose", "Draft:\n", ""), ("block", "Dear Mr Mil", "text")]
    # a closing fence needs at least as many backticks as the opening one
    assert answer.split_blocks("````\na\n```\nb\n````") == [("block", "a\n```\nb", "")]


def test_blocks_appear_while_the_answer_streams(win):
    win.show_at(screen_rect().center(), "q")
    chunks = ["Here is a draft:\n\n``", "`text\nDear Mr ", "Miller,\n\nthe offer", " follows.\n```\n\nMore?"]
    seen = []
    for c in chunks:
        win.append_text(c)
        seen.append(win.blocks())
    assert seen == [[], ["Dear Mr "], ["Dear Mr Miller,\n\nthe offer"],
                    ["Dear Mr Miller,\n\nthe offer follows."]]
    assert link_hrefs(win) == ["brepper:copy/0", "brepper:insert/0"]
    plain = win.view.toPlainText()
    assert "```" not in plain and "Dear Mr Miller," in plain and "More?" in plain
    assert win.view.document().rootFrame().childFrames()      # the block is a framed table


def test_block_copy_puts_only_the_block_on_the_clipboard(win):
    win.show_at(screen_rect().center(), "q")
    win.append_text(WITH_DRAFT)
    QGuiApplication.clipboard().setText("before")
    click_link(win, "brepper:copy/0")
    assert QGuiApplication.clipboard().text() == EMAIL
    assert win.isVisible()
    assert "Copied" in win.view.toPlainText()                 # the link says so for a moment
    QTest.qWait(1300)
    assert "Copied" not in win.view.toPlainText()


def test_block_insert_emits_only_the_block_and_closes(win):
    inserted, closed = [], []
    win.insert_requested.connect(inserted.append)
    win.closed.connect(lambda: closed.append(True))
    win.show_at(screen_rect().center(), "q")
    win.append_text("Short:\n```text\nLate today.\n```\nLong:\n```text\n" + EMAIL + "\n```")
    assert link_hrefs(win) == ["brepper:copy/0", "brepper:insert/0", "brepper:copy/1", "brepper:insert/1"]
    click_link(win, "brepper:insert/1")
    assert inserted == [EMAIL]
    assert not win.isVisible() and closed == [True]


def test_one_block_makes_the_main_insert_insert_the_draft(win):
    inserted = []
    win.insert_requested.connect(inserted.append)
    win.show_at(screen_rect().center(), "q")
    win.append_text(WITH_DRAFT)
    assert "draft" in win.insert_btn.toolTip()
    QGuiApplication.clipboard().setText("before")
    win.copy_btn.click()                                       # Copy still takes the whole answer
    assert QGuiApplication.clipboard().text() == WITH_DRAFT
    win.insert_btn.click()
    assert inserted == [EMAIL]


def test_zero_or_two_blocks_keep_inserting_the_whole_answer(win):
    inserted = []
    win.insert_requested.connect(inserted.append)
    win.show_at(screen_rect().center(), "q")
    win.append_text("No draft here.")
    assert "answer" in win.insert_btn.toolTip() and link_hrefs(win) == []
    win.insert_btn.click()
    two = "A:\n```text\none\n```\nB:\n```text\ntwo\n```"
    win.show_at(screen_rect().center(), "q")
    win.append_text(two)
    assert win.blocks() == ["one", "two"] and "answer" in win.insert_btn.toolTip()
    win.insert_btn.click()
    assert inserted == ["No draft here.", two]


def test_other_links_still_open_in_the_browser(win, monkeypatch):
    opened = []
    monkeypatch.setattr(answer.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    win.show_at(screen_rect().center(), "q")
    win.append_text("See [the docs](https://example.org/docs).\n\n```text\nHi\n```")
    click_link(win, "https://example.org/docs")
    assert opened == ["https://example.org/docs"] and win.isVisible()


def test_a_long_draft_is_capped_and_scrolls(win):
    win.show_at(screen_rect().center(), "q")
    win.append_text("Draft:\n\n```text\nHi,\n")
    small = win.height()
    assert win.width() == answer.WIDTH and small < answer.MAX_HEIGHT
    win.append_text("\n\n".join(f"Paragraph {i} with a few words." for i in range(60)))
    assert small < win.height() <= answer.MAX_HEIGHT
    bar = win.view.verticalScrollBar()
    assert bar.maximum() > 0 and bar.value() == bar.maximum()   # follows the stream


def test_the_reader_keeps_their_place_while_the_answer_grows(win, app):
    win.show_at(screen_rect().center(), "q")
    win.append_text("\n\n".join(f"Paragraph {i} with a few words." for i in range(60)))
    app.processEvents()
    bar = win.view.verticalScrollBar()
    assert bar.value() == bar.maximum() > 0          # on the newest line
    bar.setValue(bar.maximum() // 3)                 # the reader scrolls up
    place = bar.value()
    for i in range(5):                               # more answer, rendered anew each time
        win.append_text(f"\n\nMore {i}.")
        app.processEvents()
    assert bar.value() == place and bar.maximum() > place
    win.append_text("\n\n```text\nA block\n```")    # cards and blocks, the same
    app.processEvents()
    assert bar.value() == place
    bar.setValue(bar.maximum())                      # back at the bottom: follows again
    win.append_text("\n\nAnd the end.")
    app.processEvents()
    assert bar.value() == bar.maximum()
    bar.setValue(0)
    win.finish()
    win.start_follow_up("Und weiter?")               # a new question: down to it
    app.processEvents()
    assert bar.value() == bar.maximum()


@pytest.mark.parametrize("app_name, title, url, heading", [
    ("brave", "Paid YouTube Collaboration | Proton Mail - Brave", "", ("Brave", "Paid YouTube Collaboration — Proton Mail")),
    ("firefox", "lexoffice – Rechnungen — Mozilla Firefox", "", ("Firefox", "lexoffice — Rechnungen")),
    ("brave.exe", "Brave", "https://www.lexoffice.de/app/", ("Brave", "lexoffice.de")),
    ("soffice.bin", "Angebot.odt - LibreOffice Writer", "", ("LibreOffice", "Angebot.odt")),
    ("code", "gui.py - brepper - Visual Studio Code", "", ("VS Code", "gui.py — brepper")),
    ("myapp", "Report", "", ("Myapp", "Report")),
    ("", "", "", ("", "")),
])
def test_the_head_names_the_program_and_the_window(app_name, title, url, heading):
    import wm
    assert answer.window_heading(wm.WMInfo(app_name, title, url=url)) == heading


def test_the_head_shows_where_the_question_was_asked(win):
    import wm
    win.show_at(screen_rect().center(), "q", wm.WMInfo("brave", "Ein sehr langer Betreff " * 8 + "- Brave",
                                                        url="https://mail.proton.me/u/0/inbox"))
    assert win.head.isVisibleTo(win) and win.head_app.text() == "Brave"
    QApplication.processEvents()
    assert win.head_title.text().endswith("…")             # cut to one line
    assert win.head_title.full_text().startswith("Ein sehr langer Betreff")
    assert "mail.proton.me" in win.head.toolTip()
    win.show_at(screen_rect().center(), "q")
    assert not win.head.isVisibleTo(win)


def test_a_dragged_window_stays_where_it_was_put(win):
    win.show_at(screen_rect().center(), "q")
    QTest.mousePress(win.head, Qt.MouseButton.LeftButton)
    QTest.mouseRelease(win.head, Qt.MouseButton.LeftButton)
    win.move(screen_rect().left() + 10, screen_rect().top() + 10)
    where = win.pos()
    win.append_text("Antwort " * 40)
    QApplication.processEvents()
    assert win.pos() == where                              # growing does not pull it back to the pointer


def test_a_follow_up_keeps_the_conversation_and_takes_the_latest_draft(win):
    asked = []
    win.follow_up_requested.connect(asked.append)
    win.show_at(screen_rect().center(), "Schreib Lisa eine Mail")
    assert win.send_btn.isEnabled()                         # waiting: a question is kept for after the answer
    win.input.setPlainText("zu früh")
    win._submit()
    assert asked == [] and win._queued == "zu früh" and win.input.toPlainText() == ""
    win._unqueue()                                          # "Back into the field"
    assert win.input.toPlainText() == "zu früh" and not win._queued
    win.input.clear()
    win.append_text("Entwurf:\n\n```text\nHallo Lisa, ich kann ab August.\n```\n")
    win.finish()
    QApplication.processEvents()
    assert win.send_btn.isEnabled()
    win.input.setPlainText("Schreib *September* statt August")
    QTest.keyClick(win.input, Qt.Key.Key_Return)
    assert asked == ["Schreib *September* statt August"] and win.input.toPlainText() == ""
    win.start_follow_up(asked[0])
    assert win.busy() and win.send_btn.isEnabled()
    shown = win.view.toPlainText()
    assert "ab August" in shown and "Schreib *September* statt August" in shown   # earlier turn stays, question as typed
    win.append_text("```text\nHallo Lisa, ich kann ab September.\n```")
    win.finish()
    QApplication.processEvents()
    assert win.text().endswith("```") and "September" in win._draft()
    assert len(win.blocks()) == 2                            # both drafts keep their own links
    # A failed follow-up keeps what was there.
    win.start_follow_up("Noch kürzer")
    win.show_error("Der Bot antwortet nicht.")
    QApplication.processEvents()
    assert "ab September" in win.view.toPlainText() and win.status.text() == "Der Bot antwortet nicht."


def test_a_dictation_lands_in_the_follow_up_field(win):
    win.show_at(screen_rect().center(), "q")
    win.input.setPlainText("Bitte")
    win.input.moveCursor(QTextCursor.MoveOperation.End)
    win.add_to_input("ab September")
    assert win.input.toPlainText() == "Bitte ab September"


def test_the_bots_steps_show_until_the_answer_comes(win):
    win.show_at(screen_rect().center(), "Ist das legit?")
    win.show_progress("🔍 web_search: Fish Audio")
    win.show_progress("🌐 web_extract: fish.audio")
    QApplication.processEvents()
    assert win.status.isVisibleTo(win) and win.status.text() == gui_tr("Step {n} · {step}", n=2, step="🌐 web_extract: fish.audio")
    win.append_text("Sieht seriös aus.")
    win.finish()
    QApplication.processEvents()
    assert not win.status.isVisibleTo(win) and win.text() == "Sieht seriös aus."
    win.start_follow_up("Und die Mailadresse?")
    win.show_progress("🔍 web_search: kelly")
    QApplication.processEvents()
    assert win.status.text().startswith(gui_tr("Step {n} · {step}", n=1, step=""))     # counted per question


def gui_tr(text, **kw):
    from i18n import tr
    return tr(text, **kw)


def test_the_window_can_be_made_bigger_and_then_keeps_its_size(win):
    win.show_at(screen_rect().center(), "q")
    win.append_text("kurz")
    QApplication.processEvents()
    assert win.width() == answer.WIDTH and win.height() < answer.MAX_HEIGHT
    # A drag at the bottom right corner (by hand here: offscreen has no window system).
    corner = QPoint(win.width() - 2, win.height() - 2)
    assert win._edges_at(corner) == Qt.Edge.BottomEdge | Qt.Edge.RightEdge
    assert win._edges_at(QPoint(win.width() // 2, win.height() // 2)) == Qt.Edge(0)
    QTest.mousePress(win, Qt.MouseButton.LeftButton, pos=corner)
    QTest.mouseMove(win, QPoint(corner.x() + 200, corner.y() + 300))
    QTest.mouseRelease(win, Qt.MouseButton.LeftButton, pos=QPoint(corner.x() + 200, corner.y() + 300))
    size = win.size()
    assert win._sized and size.width() > answer.WIDTH
    # More answer does not shrink or grow it any more: the text scrolls inside.
    win.append_text(" lang" * 400)
    QApplication.processEvents()
    assert win.size() == size
    # And not below the smallest useful size.
    win.setGeometry(win.x(), win.y(), 10, 10)
    assert win.width() >= answer.MIN_WIDTH and win.height() >= answer.MIN_HEIGHT


def test_cards_from_the_bots_tools_show_under_the_answer_and_stay_in_the_conversation(win):
    win.show_at(screen_rect().center(), "Termine heute?")
    win.add_cards([{"type": "events_found", "events": [
        {"title": "Sprechstunde", "starts_at": "2026-11-19T09:00:00", "ends_at": "2026-11-19T10:00:00"}]}])
    QApplication.processEvents()
    assert "Sprechstunde" in win.view.toPlainText() and win.busy()
    win.append_text("Du hast heute einen Termin.")
    win.finish()
    QApplication.processEvents()
    shown = win.view.toPlainText()
    assert shown.index("einen Termin") < shown.index("Sprechstunde")       # the words first, the card below
    assert win.text() == "Du hast heute einen Termin."                     # copy/insert: the bot's words only
    win.start_follow_up("Und morgen?")
    QApplication.processEvents()
    assert "Sprechstunde" in win.view.toPlainText()                       # the earlier card stays
    win.append_text("Morgen ist frei.")
    win.finish()
    QApplication.processEvents()
    shown = win.view.toPlainText()
    assert "Sprechstunde" in shown and shown.index("Sprechstunde") < shown.index("Morgen ist frei")


def test_an_answer_of_cards_only_is_not_empty(win):
    win.show_at(screen_rect().center(), "Aufgaben?")
    win.add_cards([{"type": "tasks_found", "tasks": [{"title": "Briefe versenden"}]}])
    win.finish()
    QApplication.processEvents()
    assert "Briefe versenden" in win.view.toPlainText() and not win.status.isVisible()


def test_a_card_button_says_its_words_to_the_bot(win):
    from PyQt6.QtCore import QUrl
    asked = []
    win.follow_up_requested.connect(asked.append)
    win.show_at(screen_rect().center(), "Schreib Nina eine Mail")
    say = "Ja, sende die vorbereitete E-Mail an nina@example.com jetzt."
    win.add_cards([{"type": "email_ready", "to": "nina@example.com", "subject": "Danke", "preview": "Hallo",
                    "actions": [{"id": "send", "label": "Senden", "say": say}]}])
    QApplication.processEvents()
    assert "Senden" in win.view.toPlainText()
    win._on_link(QUrl("brepper:say/0"))
    assert asked == []                                  # the answer is still coming
    win.append_text("Die Mail ist vorbereitet.")
    win.finish()
    QApplication.processEvents()
    win._on_link(QUrl("brepper:say/0"))
    assert asked == [say]
    win._on_link(QUrl("brepper:say/7"))                 # no such button
    assert asked == [say]


def test_a_prepared_email_can_be_copied_and_changed_by_hand(win, monkeypatch):
    """The whole text is a block (Copy, Insert); "Edit" opens it, and the
    changed draft goes to the bot to prepare again, nothing is sent."""
    from PyQt6.QtCore import QUrl
    from PyQt6.QtWidgets import QDialog
    import email_edit
    asked = []
    win.follow_up_requested.connect(asked.append)
    win.show_at(screen_rect().center(), "Schreib Nina eine Mail")
    card = {"type": "email_ready", "to": "nina@example.com", "subject": "Danke", "preview": "Hallo Nina",
            "body": "Hallo Nina,\n\ndanke!", "from": "me@mail.example",
            "accounts": [{"id": 1, "email": "me@mail.example"}, {"id": 2, "email": "work@mail.example"}],
            "actions": [{"id": "send", "label": "Senden", "say": "Ja, sende sie jetzt."}]}
    win.add_cards([card])
    win.append_text("Fertig.")
    win.finish()
    QApplication.processEvents()
    shown = win.view.toPlainText()
    assert "Hallo Nina," in shown and "danke!" in shown and "Edit" in shown and "Senden" in shown
    assert win._blocks == ["Hallo Nina,\n\ndanke!"]          # Copy and Insert take just the text

    seen = {}

    def fake_exec(dlg):
        seen["senders"] = [dlg.sender.itemText(i) for i in range(dlg.sender.count())]
        dlg.sender.setCurrentText("work@mail.example")
        dlg.body.setPlainText("Hallo Nina,\n\nvielen Dank!")
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(email_edit.EmailEditDialog, "exec", fake_exec)
    win._on_link(QUrl("brepper:edit/0"))
    assert seen["senders"] == ["me@mail.example", "work@mail.example"]
    assert len(asked) == 1
    said = asked[0]
    assert "work@mail.example" in said and "nina@example.com" in said and "Danke" in said
    assert said.endswith("Hallo Nina,\n\nvielen Dank!") and "send" in said.lower()


def test_an_email_card_without_the_whole_text_has_no_edit(win):
    win.show_at(screen_rect().center(), "Mail")
    win.add_cards([{"type": "email_ready", "to": "a@example.com", "subject": "S", "preview": "kurz"}])
    win.append_text("Fertig.")
    win.finish()
    QApplication.processEvents()
    assert "Edit" not in win.view.toPlainText() and win._edits == []


def _mail_card(uid="u1"):
    return {"type": "email_ready", "uid": uid, "to": "nina@example.com", "subject": "Danke", "preview": "Hallo",
            "body": "Hallo Nina", "actions": [{"id": "send", "label": "Senden", "say": "Ja, sende sie jetzt."}]}


def test_an_email_sent_in_the_same_answer_shows_as_sent_without_buttons(win):
    win.show_at(screen_rect().center(), "Schick Nina eine Testmail")
    win.add_cards([_mail_card()])
    win.add_cards([{"type": "email_sent", "to": "nina@example.com", "subject": "Danke", "card_uid": "u1"}])
    win.append_text("Geschickt.")
    win.finish()
    QApplication.processEvents()
    shown = win.view.toPlainText()
    assert "Email sent" in shown and "not sent" not in shown
    assert "Senden" not in shown and "Edit" not in shown and shown.count("Email sent") == 1
    assert "Hallo Nina" in shown                                            # the text stays, to copy


def test_an_email_sent_after_the_send_button_marks_the_earlier_card(win):
    from PyQt6.QtCore import QUrl
    asked = []
    win.follow_up_requested.connect(asked.append)
    win.show_at(screen_rect().center(), "Schreib Nina eine Mail")
    win.add_cards([_mail_card()])
    win.append_text("Bereit.")
    win.finish()
    QApplication.processEvents()
    win._on_link(QUrl("brepper:say/0"))
    assert asked == ["Ja, sende sie jetzt."]
    win.start_follow_up(asked[0])
    win.add_cards([{"type": "email_sent", "to": "nina@example.com", "subject": "Danke", "card_uid": "u1"}])
    win.append_text("Geschickt.")
    win.finish()
    QApplication.processEvents()
    shown = win.view.toPlainText()
    assert "Email sent" in shown and "not sent" not in shown and "Senden" not in shown
    asked.clear()
    win._on_link(QUrl("brepper:edit/0"))                                    # nothing left to change
    assert asked == []


def test_an_email_sent_without_its_card_shows_on_its_own(win):
    win.show_at(screen_rect().center(), "Schick sie")
    win.add_cards([{"type": "email_sent", "to": "nina@example.com", "subject": "Danke", "card_uid": "other"}])
    win.append_text("Geschickt.")
    win.finish()
    QApplication.processEvents()
    assert "Email sent" in win.view.toPlainText() and "nina@example.com" in win.view.toPlainText()


def test_allowing_a_tool_on_its_card_says_so_and_carries_the_conversation_on(win):
    import claude_code
    from PyQt6.QtCore import QUrl
    asked, allowed = [], []
    win.follow_up_requested.connect(asked.append)
    win.tools_allowed.connect(lambda names, always: allowed.append((names, always)))
    win.show_at(screen_rect().center(), "Antworte auf die Mail")
    win.add_cards([claude_code.permission_card([{"tool_name": "mcp__claude_ai_Gmail__create_draft"}])])
    win.append_text("Darf ich Gmail nutzen?")
    win.finish()
    QApplication.processEvents()
    shown = win.view.toPlainText()
    assert "Gmail: create draft" in shown and "Always allow" in shown
    win._on_link(QUrl("brepper:say/1"))
    assert allowed == [(["mcp__claude_ai_Gmail__create_draft"], True)] and asked == ["Allowed, go on."]
    win._on_link(QUrl("brepper:say/0"))                  # the card is dealt with
    assert len(allowed) == 1 and len(asked) == 1


def test_a_confirm_card_asks_and_a_done_card_closes_it(win):
    """Any tool may ask for a yes or no (confirm) and later say it is dealt
    with (done): the card then says so and its buttons do nothing."""
    from PyQt6.QtCore import QUrl
    asked = []
    win.follow_up_requested.connect(asked.append)
    win.show_at(screen_rect().center(), "Lösch den Friseur")
    win.add_cards([{"type": "confirm", "uid": "p1", "title": "Termin löschen?", "text": "Friseur · Fr 27.11. 16:00",
                    "actions": [{"id": "confirm", "label": "Löschen", "say": "Ja, lösche ihn."},
                                {"id": "cancel", "label": "Behalten", "say": "Nein, behalte ihn."}]}])
    win.append_text("Soll ich?")
    win.finish()
    QApplication.processEvents()
    shown = win.view.toPlainText()
    assert "Termin löschen?" in shown and "Löschen" in shown and "Behalten" in shown
    win._on_link(QUrl("brepper:say/0"))
    assert asked == ["Ja, lösche ihn."]
    win.start_follow_up(asked[0])
    win.add_cards([{"type": "done", "card_uid": "p1", "text": "Gelöscht"}])
    win.append_text("Ist weg.")
    win.finish()
    QApplication.processEvents()
    shown = win.view.toPlainText()
    assert "Gelöscht" in shown and "Termin löschen?" not in shown and "Behalten" not in shown
    assert "Friseur" in shown                                               # what it was about stays
    win._on_link(QUrl("brepper:say/1"))                                     # an old link does nothing
    assert asked == ["Ja, lösche ihn."]


def test_a_click_on_a_contact_tells_the_bot_which_one_is_meant(win):
    """The bot asks which of several people is meant (Yorik: contact_picker):
    a click on a name answers, with how to reach them, so the bot knows
    the very one."""
    from PyQt6.QtCore import QUrl
    asked = []
    win.follow_up_requested.connect(asked.append)
    win.show_at(screen_rect().center(), "Schreib Ben")
    win.add_cards([{"type": "contact_picker", "query": "Ben", "contacts": [
        {"id": 1, "display_name": "Ben Muster", "email": "ben@example.com"},
        {"id": 2, "display_name": "Ben Beispiel", "phone": "+49 151 0000000"}]}])
    win.append_text("Welche Ben meinst du?")
    win.finish()
    QApplication.processEvents()
    shown = win.view.toPlainText()
    assert "Which one do you mean?" in shown and "Ben Muster" in shown and "Ben Beispiel" in shown
    win._on_link(QUrl("brepper:say/1"))
    assert asked == ["I mean Ben Beispiel (+49 151 0000000)."]


def test_a_card_file_opens_in_brepper(win, monkeypatch):
    """A View button and a found document's title open the file in
    Brepper's own window (viewer.py); other links still go to the browser."""
    from PyQt6.QtCore import QUrl
    import viewer
    shown, opened = [], []
    monkeypatch.setattr(viewer, "show", lambda url, title="": shown.append((url, title)))
    monkeypatch.setattr(answer.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    link = "https://home.example.ts.net/api/file-links/abc.def"
    doc = "https://home.example.ts.net/api/file-links/doc.xyz"
    win.show_at(screen_rect().center(), "Zeig mir die Supabase-Rechnung")
    win.add_cards([{"type": "document_filed", "filename": "Invoice.pdf", "visibility": "private",
                    "actions": [{"id": "v", "label": "Anzeigen: Invoice.pdf", "url": link},
                                {"id": "evil", "label": "Böse", "url": "file:///etc/passwd"}]},
                   {"type": "documents_found", "documents": [
                       {"doc_id": 421, "title": "Invoice-306DC97A-0001", "url": doc},
                       {"doc_id": 7, "title": "Lease", "url": "javascript:alert(1)"}]}])
    QApplication.processEvents()
    text = win.view.toPlainText()
    assert "Anzeigen" in text and "Böse" not in text        # only web links become buttons
    assert link_hrefs(win) == ["brepper:view/0", "brepper:view/1"]   # the lease is no link
    win._on_link(QUrl("brepper:view/0"))
    win._on_link(QUrl("brepper:view/1"))
    assert shown == [(link, "Invoice.pdf"), (doc, "Invoice-306DC97A-0001")]
    win._on_link(QUrl("brepper:view/9"))                     # none such: nothing
    win._on_link(QUrl("https://example.org/"))
    assert len(shown) == 2 and opened == ["https://example.org/"]


def test_photos_show_as_thumbnails_that_open_the_photo(win, monkeypatch):
    """Each photo of photos_found is a thumbnail, grey until its picture is
    loaded in the background; clicking it opens the photo in Brepper."""
    import threading
    from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QUrl
    from PyQt6.QtGui import QColor, QImage
    import viewer
    img = QImage(300, 200, QImage.Format.Format_RGB32)
    img.fill(QColor("red"))
    buf = QByteArray()
    dev = QBuffer(buf)
    dev.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(dev, "JPEG")
    gate = threading.Event()
    monkeypatch.setattr(viewer, "fetch", lambda url: gate.wait(5) and bytes(buf))
    shown = []
    monkeypatch.setattr(viewer, "show", lambda url, title="": shown.append(url))
    photo = "https://home.example.ts.net/api/file-links/p1.sig"
    win.show_at(screen_rect().center(), "Fotos vom Strand")
    win.add_cards([{"type": "photos_found", "photos": [
        {"id": "a1", "original_name": "IMG_1.jpg", "url": photo},
        {"id": "a2", "original_name": "IMG_2.jpg", "url": "javascript:alert(1)"}]}])
    QApplication.processEvents()
    # One photo cannot be opened: all of them become lines, the good one a link.
    assert "IMG_2.jpg" in win.view.toPlainText()
    assert link_hrefs(win) == ["brepper:view/0"]
    win.show_at(screen_rect().center(), "Fotos vom Strand")
    win.add_cards([{"type": "photos_found", "photos": [{"id": "a1", "original_name": "IMG_1.jpg", "url": photo}]}])
    QApplication.processEvents()
    assert "thumb/0" in win._display()
    gate.set()
    for _ in range(100):
        QApplication.processEvents()
        if "thumb/0.1" in win._display():
            break
        threading.Event().wait(0.02)
    assert win.view.images["thumb/0.1"].height() == int(answer.THUMB * win.view.devicePixelRatioF())
    assert link_hrefs(win) == ["brepper:view/0"]           # the thumbnail itself is the link
    win._on_link(QUrl("brepper:view/0"))
    assert shown == [photo]


def test_an_unknown_address_offers_the_known_ones_as_buttons(win):
    sent = []
    win.follow_up_requested.connect(sent.append)
    win.show_at(screen_rect().center(), "Schick Anna die Rechnung")
    win.add_cards([{"type": "email_recipient_check", "typed": "ana@exmple.org",
                    "suggestions": ["anna@example.org"],
                    "actions": [{"id": "pick-0", "label": "anna@example.org",
                                 "say": "Nimm anna@example.org als Empfänger und bereite die E-Mail neu vor."}]}])
    win.finish()
    QApplication.processEvents()
    assert "anna@example.org" in win.view.toPlainText()
    click_link(win, "brepper:say/0")
    assert sent == ["Nimm anna@example.org als Empfänger und bereite die E-Mail neu vor."]


LONG_QUESTION = ("Can you find me a good coach on a freelance site who is as cheap as possible, but I need daily "
                 "support, so I have to be able to talk to them every day from Monday to Friday, it does not have "
                 "to be long, but I need to see and talk to them, otherwise I have trouble working off my tasks. "
                 "I had a session with someone once, that worked well, I was much more focused, but they are a "
                 "bit expensive at 600 dollars a month and by now even more, so please look which ones would do.")


def test_a_long_question_shows_three_lines_and_a_click_shows_all_of_it(win, app):
    """Much spoken: the question takes three lines, the answer keeps its
    room; a click unfolds the question and the window grows for it."""
    win.show_at(screen_rect().center(), LONG_QUESTION)
    win.append_text("An answer of many lines.\n\n" * 30)
    app.processEvents()
    win._fit()
    q = win.question
    assert q.text() == LONG_QUESTION and q.cut and not q.open
    line = q.fontMetrics().lineSpacing()
    assert q.height() <= answer.QUESTION_LINES * line + 40 and "…" in QLabel_text(q)
    assert win.height() <= answer.MAX_HEIGHT
    view_folded = win.view.height()
    assert view_folded > 200                       # the answer is readable without dragging
    QTest.mouseClick(q, Qt.MouseButton.LeftButton)
    app.processEvents()
    assert q.open and QLabel_text(q) == LONG_QUESTION
    assert win.height() > answer.MAX_HEIGHT and win.view.height() >= view_folded - 4
    QTest.mouseClick(q, Qt.MouseButton.LeftButton)
    app.processEvents()
    assert not q.open and win.height() <= answer.MAX_HEIGHT


def QLabel_text(label):
    from PyQt6.QtWidgets import QLabel
    return QLabel.text(label)


def test_a_short_question_is_shown_whole_and_not_clickable(win, app):
    win.show_at(screen_rect().center(), "What did the customer want to pay?")
    app.processEvents()
    assert not win.question.cut and QLabel_text(win.question) == "What did the customer want to pay?"


def test_links_of_the_answer_look_like_links(win, app):
    """The sources of a search: green and underlined, not white like the text."""
    from PyQt6.QtGui import QColor
    win.show_at(screen_rect().center(), "Which coach?")
    win.append_text("Carrie fits best.\n\nSources:\n- [Carrie – Fiverr](https://www.fiverr.com/carrie)\n")
    app.processEvents()
    found = []
    block = win.view.document().begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            f = it.fragment().charFormat()
            found.append((it.fragment().text(), f.isAnchor(), f.foreground().color().name(), f.fontUnderline()))
            it += 1
        block = block.next()
    link = [x for x in found if x[1]]
    assert link == [("Carrie – Fiverr", True, QColor(theme.SIGNAL).name(), True)]
    assert all(not underline for text, anchor, _, underline in found if not anchor)


def test_a_notice_and_a_long_silence_are_said_in_the_window(win, app, monkeypatch):
    """Hermes says its model is not reachable: the window says so instead
    of "Asking...". Without any word for SLOW_S seconds it says that too."""
    win.show_at(screen_rect().center(), "q")
    win.show_notice("The language model behind the bot is not reachable. Trying again in 15 s (1 of 5).")
    QApplication.processEvents()
    assert "not reachable" in win.status.text() and win.busy()
    win._on_slow()                                   # Hermes' own words stay
    assert "Trying again" in win.status.text()
    win.show_at(screen_rect().center(), "q2")
    assert win._slow.isActive() and win.status.text() == "Asking..."
    win._slow.timeout.emit()
    assert "No answer after" in win.status.text() and win.busy()
    win.append_text("Da bin ich.")
    QApplication.processEvents()
    assert not win._slow.isActive() and win.text() == "Da bin ich."


def test_an_answer_that_does_not_fit_can_always_be_seen(win, app):
    # Windows measured a follow-up's answer short: the window stayed small,
    # without a scroll bar, and the answer was there but out of sight.
    import time
    win.show_at(screen_rect().center(), "Worum geht es?")
    win.append_text("Kurz.")
    win.finish()
    win.start_follow_up("Und genauer?")
    win.append_text("Ein längerer Absatz, der über mehrere Zeilen geht und weiter geht. " * 3)
    win.finish()
    t = time.time()
    while time.time() - t < 0.3:
        app.processEvents()
    assert win.view.verticalScrollBarPolicy() == answer.Qt.ScrollBarPolicy.ScrollBarAsNeeded
    win.view.setFixedHeight(30)                     # as if measured a few lines short
    app.processEvents()
    assert win.view.verticalScrollBar().maximum() > 0
    win._check_fit()
    app.processEvents()
    assert win.view.verticalScrollBar().maximum() == 0      # grown to show all of it
