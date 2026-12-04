"""Answer window: the bot's reply to a spoken question, next to the pointer.

Opens in a waiting state as soon as the question is known, so the user sees
that something happens, then the answer streams in word by word. The bot
runs in a worker thread; append_text, finish and show_error may be called
from there, a signal carries each call to the GUI thread.

Every question gets its own window, headed with the program and the title
of the window it was asked in, so several answers can stay open side by
side; a new one opens a little offset when another one sits at the pointer.
Drag a window by its head to move it, by an edge, a corner or the grip at
the bottom right to make it bigger or smaller; it then keeps that size.

Follow-ups: the field at the bottom takes another question, typed or
dictated (a dictation while this window has the focus lands there; "Ask
your bot" in the circle sends it at once). The bot gets the whole
conversation, so "write September instead" changes the draft it wrote.
Earlier turns stay visible above; Copy and Insert take the latest answer.

The window asks for focus (Esc and scrolling need it) and stays until Esc,
"Close" or "Insert". It does not close when another window becomes active:
GNOME hands the focus straight back to the previous window (focus-stealing
prevention), which closed the answer after 0.3 s. "Insert" only hands the
text to the caller, who pastes it into the window that was active before.

Drafts: the bot puts text meant to be sent or pasted (an email, a message)
in a fenced block (bot.SYSTEM_PROMPT asks for it). Each fenced block shows
as a card with its own "Copy" and "Insert" links, so the user can take just
the draft. With exactly one block the main "Insert" inserts that block.
"""
import math
import re
import threading

from PyQt6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, Qt, QTimer, QUrl, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import (QColor, QDesktopServices, QImage, QPainter, QPen, QFontDatabase, QGuiApplication, QTextBlockFormat,
                         QTextCharFormat, QTextCursor, QTextDocument, QTextDocumentFragment,
                         QTextFrameFormat, QTextLayout, QTextLength, QTextTableFormat)
from PyQt6.QtWidgets import (QDialog, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QLayout,
                             QPlainTextEdit, QPushButton, QSizeGrip, QTextBrowser, QVBoxLayout, QWidget)

import cards
import theme
from i18n import tr

WIDTH = 520       # the size a window opens with: this wide, as tall as the answer up to MAX_HEIGHT
MIN_WIDTH, MIN_HEIGHT = 360, 220
EDGE = 9          # px at the window's border where a drag resizes instead of moving
MAX_HEIGHT = 480
SLOW_S = 45          # no word from the bot this long after asking: the window says it may not be reachable
ASKED_THUMB = 56     # height of a follow-up's picture under its question
QUESTION_LINES = 3   # a long spoken question shows this many lines; a click shows all of it
INPUT_LINES = 4   # the follow-up field grows up to this many lines, then scrolls
GAP = 16          # distance between the pointer and the window
APPEAR_MS = 140   # the window fades in when a question opens it
CHIP_PAD = "\u00a0\u00a0"   # room inside a card's button
BREATHE_MS = 900  # "Asking ..." breathes, slowly, until the first words come
MARGIN = 6        # transparent edge around the card, room for the rounded corners
PADDING = 14      # inside the card

# An opening or closing code fence: three or more backticks or tildes, for an
# opening one followed by an optional language ("```text").
_FENCE = re.compile(r"^([ \t]*)(`{3,}|~{3,})(.*)$")
# Languages that mean prose: their blocks read like a letter, not like code.
PROSE_LANGS = {"", "text", "txt", "plain", "plaintext", "markdown", "md", "email", "mail", "message"}
LINK_SCHEME = "brepper"   # the hrefs of the links on a block: brepper:copy/0, brepper:insert/0


# How programs are called in the head of the window; others get their file
# name with a capital letter ("lexoffice" stays a browser tab: its title says it).
APP_NAMES = {
    "brave": "Brave", "brave-browser": "Brave", "chrome": "Chrome", "google-chrome": "Chrome",
    "chromium": "Chromium", "chromium-browser": "Chromium", "msedge": "Edge", "microsoft-edge": "Edge",
    "firefox": "Firefox", "firefox-bin": "Firefox", "vivaldi": "Vivaldi", "vivaldi-bin": "Vivaldi",
    "opera": "Opera", "thunderbird": "Thunderbird", "outlook": "Outlook", "olk": "Outlook",
    "winword": "Word", "excel": "Excel", "powerpnt": "PowerPoint", "soffice": "LibreOffice",
    "soffice.bin": "LibreOffice", "code": "VS Code", "obsidian": "Obsidian", "slack": "Slack",
    "teams": "Teams", "ms-teams": "Teams", "discord": "Discord", "telegram-desktop": "Telegram",
    "signal-desktop": "Signal", "whatsapp": "WhatsApp", "explorer": "Explorer", "nautilus": "Files",
    "gnome-terminal-server": "Terminal", "konsole": "Konsole", "notepad": "Notepad",
}
_TITLE_SPLIT = re.compile(r"\s+[-–—|·]\s+")


def app_label(app_name: str) -> str:
    name = (app_name or "").strip()
    if name.lower().endswith(".exe"):
        name = name[:-4]
    return APP_NAMES.get(name.lower(), name[:1].upper() + name[1:])


def window_heading(info):
    """(program, title) for the head of the answer window, from a wm.WMInfo:
    the window title without the program's own name at its end ("… - Brave",
    "… — Mozilla Firefox"); without a title the address's host. ("", "")
    when nothing is known."""
    if info is None:
        return "", ""
    app = app_label(getattr(info, "app_name", ""))
    parts = [p for p in _TITLE_SPLIT.split((getattr(info, "window_title", "") or "").strip()) if p]
    names = {x for x in ((getattr(info, "app_name", "") or "").lower().removesuffix(".exe"), app.lower()) if x}
    while len(parts) > 1 and any(n in parts[-1].lower() or parts[-1].lower() in n for n in names):
        parts.pop()
    title = " — ".join(parts)
    if title and names and title.lower() in names:
        title = ""                      # the title is only the program's name
    url = getattr(info, "url", "") or ""
    if not title and url:
        host = re.sub(r"^[a-z]+://", "", url).split("/", 1)[0]
        title = host.removeprefix("www.")
    return app, title


def split_blocks(markdown: str):
    """The answer as segments in order: ("prose", markdown, "") between the
    fenced blocks and ("block", text, language) for each block, its text
    without the fences. A block that is not closed yet (still streaming)
    runs to the end. Prose that is only white space is left out."""
    segments, prose = [], []
    lines = markdown.split("\n")
    i = 0
    while i < len(lines):
        m = _FENCE.match(lines[i])
        if not m or (m.group(2)[0] == "`" and "`" in m.group(3)):
            prose.append(lines[i])   # not a fence; ```code``` on one line is inline code
            i += 1
            continue
        indent, fence = len(m.group(1)), m.group(2)
        info = m.group(3).split()
        body = []
        i += 1
        while i < len(lines):
            line = lines[i]
            i += 1
            s = line.strip()
            if len(s) >= len(fence) and set(s) == {fence[0]}:
                break   # the closing fence
            # Lines lose the indent of their fence (a block inside a list item).
            cut = len(line) - len(line.lstrip(" \t"))
            body.append(line[min(cut, indent):])
        if "".join(prose).strip():
            segments.append(("prose", "\n".join(prose), ""))
        prose = []
        segments.append(("block", "\n".join(body).strip("\n"), info[0].lower() if info else ""))
    if "".join(prose).strip():
        segments.append(("prose", "\n".join(prose), ""))
    return segments


def pictures_text(n: int) -> str:
    return tr("1 picture attached") if n == 1 else tr("{n} pictures attached", n=n)


def _html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def style_links(doc, spans=None):
    """Links of an answer (the sources of a search, a file): green and
    underlined, so they read as links; the palette's link colour is the
    text's own in the look "Tinte". spans: (position, length) of the links,
    default every link of doc."""
    if spans is None:
        spans = []
        block = doc.begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                if it.fragment().charFormat().isAnchor():
                    spans.append((it.fragment().position(), it.fragment().length()))
                it += 1
            block = block.next()
    link = QTextCharFormat()
    link.setForeground(QColor(theme.SIGNAL))
    link.setFontUnderline(True)
    link.setUnderlineColor(QColor(theme.SIGNAL))
    for pos, length in spans:
        cur = QTextCursor(doc)
        cur.setPosition(pos)
        cur.setPosition(pos + length, QTextCursor.MoveMode.KeepAnchor)
        cur.mergeCharFormat(link)


class QuestionLabel(QLabel):
    """The question at the top: a long one (much spoken) shows its first
    QUESTION_LINES lines, ending in "…", so the answer keeps its room; a
    click shows all of it, another click folds it again."""
    toggled = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._full = ""
        self.open = False
        self.cut = False
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setMinimumWidth(1)

    def setText(self, text):
        self._full, self.open = text, False
        self._shorten()

    def text(self):
        return self._full

    def _shorten(self):
        self.ensurePolished()            # the style sheet's font, not the default one
        width = (self.contentsRect().width() if self.width() > 1 else WIDTH - 2 * MARGIN - 2 * PADDING) - 8   # some air
        layout = QTextLayout(self._full, self.font())
        layout.beginLayout()
        lines = []
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            lines.append((line.textStart(), line.textLength()))
        layout.endLayout()
        self.cut = len(lines) > QUESTION_LINES
        shown = self._full
        folded = self.cut and not self.open
        if folded:
            head = [self._full[a:a + n].rstrip() for a, n in lines[:QUESTION_LINES - 1]]
            rest = self._full[lines[QUESTION_LINES - 1][0]:].replace("\n", " ")
            tail = self.fontMetrics().elidedText(rest, Qt.TextElideMode.ElideRight, width)
            shown = "\n".join(head + [tail])
        # Folded, the lines are the ones measured here: the label's own
        # wrapping differs by a few px and made a fourth line of them.
        self.setWordWrap(not folded)
        self.setToolTip(tr("Click to show the whole question") if self.cut and not self.open
                        else tr("Click to fold the question") if self.cut else "")
        self.setCursor(Qt.CursorShape.PointingHandCursor if self.cut else Qt.CursorShape.ArrowCursor)
        if shown != super().text():
            super().setText(shown)

    def mousePressEvent(self, event):
        if self.cut and event.button() == Qt.MouseButton.LeftButton:
            self.open = not self.open
            self._shorten()
            self.toggled.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self._shorten()


class ElidedLabel(QLabel):
    """One line, cut with "…" at the width it really has."""

    def __init__(self):
        super().__init__()
        self._full = ""
        self.setMinimumWidth(1)

    def set_full_text(self, text):
        self._full = text
        self._elide()

    def full_text(self):
        return self._full

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        width = self.width() if self.width() > 1 else WIDTH - 2 * MARGIN - 2 * PADDING   # before the first layout
        self.setText(self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, width))


def _md_escape(text: str) -> str:
    """Plain text that shows as written inside Markdown."""
    return re.sub(r"([\\`*_\[\]#<>|~])", r"\\\1", " ".join(text.split()))


class FollowUpEdit(QPlainTextEdit):
    """The follow-up field: Enter sends, Shift+Enter starts a new line; it
    grows with its text up to INPUT_LINES lines."""

    submitted = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setTabChangesFocus(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().contentsChanged.connect(self._grow)
        self._grow()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.submitted.emit()
            return
        if event.key() == Qt.Key.Key_Escape:
            event.ignore()               # the window closes
            return
        super().keyPressEvent(event)

    def _grow(self):
        line = self.fontMetrics().lineSpacing()
        wanted = max(1, int(self.document().size().height()))
        lines = min(INPUT_LINES, wanted)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded if wanted > INPUT_LINES
                                        else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedHeight(lines * line + 22)


class Grip(QSizeGrip):
    """The corner grip; using it stops the window from sizing itself."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setFixedSize(14, 14)
        self.setToolTip(tr("Drag to make the window bigger or smaller."))

    def mousePressEvent(self, event):
        self.win._start_sizing()
        super().mousePressEvent(event)

    def paintEvent(self, event):
        # Two short diagonal lines inside the card's rounded corner.
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(theme.TEXT_FAINT), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(11, 3, 3, 11)
        p.drawLine(11, 7, 7, 11)
        p.end()


_CURSORS = {
    Qt.Edge.LeftEdge: Qt.CursorShape.SizeHorCursor, Qt.Edge.RightEdge: Qt.CursorShape.SizeHorCursor,
    Qt.Edge.TopEdge: Qt.CursorShape.SizeVerCursor, Qt.Edge.BottomEdge: Qt.CursorShape.SizeVerCursor,
    Qt.Edge.TopEdge | Qt.Edge.LeftEdge: Qt.CursorShape.SizeFDiagCursor,
    Qt.Edge.BottomEdge | Qt.Edge.RightEdge: Qt.CursorShape.SizeFDiagCursor,
    Qt.Edge.TopEdge | Qt.Edge.RightEdge: Qt.CursorShape.SizeBDiagCursor,
    Qt.Edge.BottomEdge | Qt.Edge.LeftEdge: Qt.CursorShape.SizeBDiagCursor,
}


THUMB = 96                 # height of a photo's thumbnail in a card, logical px


class AnswerView(QTextBrowser):
    """The answer. Pictures a card names as brepper:thumb/... come from
    self.images (filled as they arrive); until then a grey square."""

    def __init__(self):
        super().__init__()
        self.images = {}

    def loadResource(self, kind, url):
        if url.scheme() == LINK_SCHEME and url.path().startswith("thumb/"):
            img = self.images.get(url.path())
            if img is None:
                ratio = self.devicePixelRatioF()
                img = QImage(int(THUMB * ratio), int(THUMB * ratio), QImage.Format.Format_RGB32)
                img.fill(QColor(theme.SURFACE_HIGH))
                img.setDevicePixelRatio(ratio)
            return img
        return super().loadResource(kind, url)


class AnswerWindow(QWidget):
    """Rounded dark card with the question, the streamed answer and two buttons."""

    insert_requested = pyqtSignal(str)
    closed = pyqtSignal()
    released = pyqtSignal()   # the worker is done with this window (emitted from its thread)
    pending_dropped = pyqtSignal()   # "Remove" on the windows waiting for the next question
    follow_up_requested = pyqtSignal(str)   # a further question from the field at the bottom
    tools_allowed = pyqtSignal(list, bool)  # a card's "Allow once" / "Always allow": tool names, for good
    terminal_requested = pyqtSignal()       # "Continue in terminal": the conversation's session goes on there

    # Carry calls from the worker thread to the GUI thread.
    _chunk = pyqtSignal(str)
    _step = pyqtSignal(str)
    _notice = pyqtSignal(str)
    _cards_in = pyqtSignal(object)
    _done = pyqtSignal()
    _failed = pyqtSignal(str)
    _thumb_in = pyqtSignal(int, object)   # a photo's thumbnail arrived: its number, bytes or None

    def __init__(self):
        flags = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        # macOS hides a tool window whenever another program is in front, which is
        # always so while dictating: this one stays.
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.setMinimumWidth(MIN_WIDTH)
        self.resize(WIDTH, 120)
        self.setMouseTracking(True)       # the resize cursor at the border
        self._text = ""           # the latest answer
        self._cards = []          # what the bot's tools found for it (cards.py), shown under it
        self._actions = []        # every card button of the conversation; its link is its index
        self._edits = []          # the email cards that can be changed by hand ("Edit"); likewise
        self._by_uid = {}         # the cards of the conversation by their uid, so a later card can close one
        self._files = []          # every file a card opens ({"url", "title"}); its link is its index
        self._thumbs = []         # every photo row with a thumbnail; brepper:thumb/<index>
        self._prefix = ""         # the earlier turns, as Markdown, shown above it
        self._blocks = []         # the text of each fenced block in the conversation
        self._copied = None       # the block whose link says "Copied" for a moment
        self._state = "idle"      # idle, waiting, streaming, done, error
        self._anchor = QPoint(0, 0)
        self._moved = False       # dragged by the user: stays where it was put
        self._drag = None         # pointer offset while dragged by hand
        self._sized = False       # resized by the user: keeps that size, the answer scrolls
        self._resize = None       # (edges, geometry, pointer) while resized by hand
        self.gone = False         # closed: a worker still streaming stops (read from its thread)

        self.card = QFrame()
        self.card.setObjectName("answerCard")
        self.card.setStyleSheet(theme.card_css("QFrame#answerCard"))
        outer = QVBoxLayout(self)
        outer.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)   # _fit sizes the window
        outer.setContentsMargins(MARGIN, MARGIN, MARGIN, MARGIN)
        outer.addWidget(self.card)
        self.card.setMouseTracking(True)

        v = QVBoxLayout(self.card)
        v.setContentsMargins(PADDING, PADDING - 2, PADDING, PADDING)
        v.setSpacing(theme.SPACE['m'])
        head = QHBoxLayout()
        head.setSpacing(8)
        self.head_app = QLabel()
        self.head_app.setStyleSheet(theme.heading_css(theme.TYPE['caption'], 700) + f" color: {theme.TEXT};")
        self.head_title = ElidedLabel()
        self.head_title.setStyleSheet(theme.heading_css(theme.TYPE["caption"], 500) + f" color: {theme.TEXT_MUTED};")
        head.addWidget(self.head_app)
        head.addWidget(self.head_title, 1)
        self.head = QWidget()
        self.head.setLayout(head)
        head.setContentsMargins(0, 0, 0, 0)
        self.head.setCursor(Qt.CursorShape.SizeAllCursor)
        self.head.hide()
        v.addWidget(self.head)
        # The windows the question carried, when it carried more than one (sources.py).
        self.sources_box = QWidget()
        box = QVBoxLayout(self.sources_box)
        box.setContentsMargins(0, 0, 0, 0)
        self.sources_box.hide()
        v.addWidget(self.sources_box)
        self.question = QuestionLabel()
        self.question.toggled.connect(self._fit)
        self.question.setStyleSheet(theme.heading_css(theme.TYPE['lead'], 500) + f" color: {theme.TEXT_MUTED};"
                                    f" border-bottom: 1px solid {theme.LINE}; padding-bottom: {theme.SPACE['m']}px;")
        v.addWidget(self.question)

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.status)
        self._calm = QGraphicsOpacityEffect(self.status)
        self._calm.setOpacity(1.0)
        self.status.setGraphicsEffect(self._calm)
        self._breath = QVariantAnimation(self)
        self._breath.setDuration(BREATHE_MS)
        self._breath.setKeyValueAt(0.0, 1.0)
        self._breath.setKeyValueAt(0.5, 0.45)
        self._breath.setKeyValueAt(1.0, 1.0)
        self._breath.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._breath.setLoopCount(-1)
        self._breath.valueChanged.connect(lambda v: self._calm.setOpacity(float(v)))
        self._appear = QPropertyAnimation(self, b"windowOpacity", self)
        self._appear.setDuration(APPEAR_MS)
        self._appear.setStartValue(0.0)
        self._appear.setEndValue(1.0)
        self._appear.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.view = AnswerView()
        # Links are handled here: the block links act as buttons, others open in the browser.
        self.view.setOpenLinks(False)
        self.view.anchorClicked.connect(self._on_link)
        # The reader's place: on the newest line until they scroll away, then
        # where they scrolled to; back at the bottom, on the newest line again.
        self._stick = True
        self._moving = False         # the window itself moves the bar, not the reader
        self.view.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self.view.verticalScrollBar().rangeChanged.connect(self._on_range)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.view.setStyleSheet(
            f"QTextBrowser {{ background: transparent; color: {theme.TEXT}; border: 0; padding: 0;"
            f" selection-background-color: {theme.SIGNAL}; selection-color: {theme.INK}; }}")
        self.view.document().setDocumentMargin(0)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        v.addWidget(self.view, 1)       # a window made bigger by hand gives the room to the answer

        # A question sent while the answer was still coming: it goes right after.
        self._queued = ""
        self.queued = QLabel()
        self.queued.setWordWrap(True)
        self.queued.setTextFormat(Qt.TextFormat.RichText)
        self.queued.setStyleSheet(theme.caption_css(theme.TEXT_MUTED))
        self.queued.linkActivated.connect(lambda _: self._unqueue())
        self.queued.hide()
        v.addWidget(self.queued)
        # Windows clicked while dictating the next question: they go with it.
        self.pending = QLabel()
        self.pending.setWordWrap(True)
        self.pending.setTextFormat(Qt.TextFormat.RichText)
        self.pending.setStyleSheet(theme.caption_css(theme.TEXT_MUTED))
        self.pending.linkActivated.connect(lambda _: self.pending_dropped.emit())
        self.pending.hide()
        v.addWidget(self.pending)

        ask = QHBoxLayout()
        ask.setSpacing(8)
        self.input = FollowUpEdit()
        self.input.setPlaceholderText(tr("Follow-up question: type or dictate, Enter sends"))
        self.input.submitted.connect(self._submit)
        self.input.textChanged.connect(self._refit_later)
        self.send_btn = QPushButton(tr("Send"))
        self.send_btn.clicked.connect(self._submit)
        ask.addWidget(self.input, 1)
        ask.addWidget(self.send_btn, 0, Qt.AlignmentFlag.AlignBottom)
        v.addLayout(ask)

        buttons = QHBoxLayout()
        self.close_btn = QPushButton(tr("Close"))
        self.close_btn.clicked.connect(self.close)
        buttons.addWidget(self.close_btn)
        # The bot keeps the conversation as a session (Claude Code, Hermes): the
        # window that started it can hand it to a terminal (terminal.py).
        self.resume = None
        self._asked = []
        self.terminal_btn = QPushButton(tr("Continue in terminal"))
        self.terminal_btn.setToolTip(tr("Opens this conversation in a terminal, with everything said so far."))
        self.terminal_btn.clicked.connect(self.terminal_requested.emit)
        self.terminal_btn.hide()
        buttons.addWidget(self.terminal_btn)
        buttons.addStretch()
        self.copy_btn = QPushButton(tr("Copy"))
        self.copy_btn.clicked.connect(self._copy)
        self.insert_btn = QPushButton(tr("Insert"))
        self.insert_btn.setDefault(True)
        self.insert_btn.clicked.connect(self._insert)
        buttons.addWidget(self.copy_btn)
        buttons.addWidget(self.insert_btn)
        v.addLayout(buttons)

        self.grip = Grip(self)
        self._chunk.connect(self._on_chunk)
        self._step.connect(self._on_step)
        self._notice.connect(self._on_notice)
        # Nothing at all for SLOW_S seconds after asking: the window says so.
        self._slow = QTimer(self)
        self._slow.setSingleShot(True)
        self._slow.setInterval(SLOW_S * 1000)
        self._slow.timeout.connect(self._on_slow)
        self._slow_shown = False
        self._cards_in.connect(self._on_cards)
        self._thumb_in.connect(self._on_thumb)
        self._steps = 0           # steps the bot took for the current question
        self._done.connect(self._on_done)
        self._failed.connect(self._on_failed)
        self._set_status(tr("Asking..."), theme.TEXT_MUTED)

    # --- public API, thread-safe where it says so ---------------------------------

    def show_at(self, pos: QPoint, question: str, info=None, tiles=()):
        """Open next to the pointer in the waiting state for a new question;
        info (a wm.WMInfo) names the window it was asked in; tiles (sources.py)
        are the windows double-clicked into it, shown when there are any."""
        self._anchor = QPoint(pos)
        self._moved = False
        self._set_heading(info)
        self._set_sources(tiles)
        self._text = ""
        self._cards = []
        self._actions = []
        self._edits = []
        self._by_uid = {}
        self._files = []
        self._thumbs = []
        self._asked = []                 # the pictures sent with follow-ups (start_follow_up)
        self.pending.hide()
        self._queued = ""
        self.queued.hide()
        self.view.images.clear()
        self._prefix = ""
        self._blocks = []
        self._copied = None
        self._state = "waiting"
        self._steps = 0
        self.input.clear()
        self.question.setText(question)
        self.question.setVisible(bool(question))
        self.view.clear()
        self._stick = True
        self._set_status(tr("Asking..."), theme.TEXT_MUTED)
        self._fit()
        if not self.isVisible():
            self.setWindowOpacity(0.0)
            self.show()
            self._appear.start()
        else:
            self.show()
        self._refit_later()
        self.raise_()
        self.activateWindow()
        self.view.setFocus()

    def show_saved(self, pos: QPoint, question: str, prefix: str, text: str, info=None):
        """Open a kept conversation (conversations.py) as it was left: the
        first question, the answers and follow-ups; ready for the next one."""
        self.show_at(pos, question, info)
        self._prefix, self._text = prefix or "", text or ""
        self._state = "streaming"
        self._breathe(False)
        self.status.hide()
        self.view.show()
        self._render()
        self._on_done()
        self._fit()
        self._refit_later()

    def start_follow_up(self, question: str, tiles=()):
        """The next turn: the conversation so far moves up, the question
        below it with the pictures that go with it (tiles, sources.py), and
        the window waits for the answer. GUI thread."""
        self._prefix = self._display().rstrip() + "\n\n---\n\n**" + _md_escape(question) + "**\n\n"
        shown = []
        ratio = self.view.devicePixelRatioF()
        for tile in tiles or ():
            image = tile[0]
            if image is None or image.isNull():
                continue
            n = len(self._asked)
            self._asked.append(tile)
            small = image.scaledToHeight(int(ASKED_THUMB * ratio), Qt.TransformationMode.SmoothTransformation)
            small.setDevicePixelRatio(ratio)
            self.view.images[f"thumb/asked{n}"] = small
            # Qt drops a picture without words; its link comes in _link_thumbs.
            alt = _md_escape(" ".join(x for x in tile[1:] if x) or tr("picture")).replace("]", "")
            shown.append(f"![{alt}]({LINK_SCHEME}:thumb/asked{n})")
        if shown:
            self.pending.hide()
            self._prefix += " ".join(shown) + "\n\n*" + pictures_text(len(shown)) + "*\n\n"
        self._text = ""
        self._cards = []
        self._copied = None
        self._state = "waiting"
        self._steps = 0
        self._stick = True               # a new question: down to it
        self.view.show()
        self._render()
        self._set_status(tr("Asking..."), theme.TEXT_MUTED)
        self._refit_later()

    def busy(self) -> bool:
        """A question is on its way: no follow-up until it is answered."""
        return self._state in ("waiting", "streaming")

    def set_pending(self, tiles):
        """The windows (tiles, sources.py) that go with the next question,
        named above the field; none hides the line. GUI thread."""
        tiles = list(tiles or ())
        pics = sum(t[0] is not None for t in tiles)
        if not tiles:
            self.pending.hide()
        else:
            what = ((tr("1 picture") if pics == 1 else tr("{n} pictures", n=pics)) if pics == len(tiles) else
                    tr("1 window") if len(tiles) == 1 else tr("{n} windows", n=len(tiles)))
            names = ", ".join(" — ".join(x for x in t[1:] if x) for t in tiles if any(t[1:]))
            self.pending.setText(
                _html(tr("With the next question: {what}", what=what)) + (f" ({_html(names)})" if names else "")
                + f' · <a href="drop" style="color: {theme.SIGNAL};">{tr("Remove")}</a>')
            self.pending.show()
        self._refit_later()

    def add_to_input(self, text: str):
        """A dictation made while this window had the focus. GUI thread."""
        text = text.strip()
        if not text:
            return
        cur = self.input.textCursor()
        before = self.input.toPlainText()[:cur.position()]
        cur.insertText((" " if before and not before[-1].isspace() else "") + text)
        self.input.setTextCursor(cur)
        self.raise_()
        self.activateWindow()
        self.input.setFocus()

    def anchor(self) -> QPoint:
        return QPoint(self._anchor)

    def _set_sources(self, tiles):
        box = self.sources_box.layout()
        while box.count():
            item = box.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        tiles = list(tiles or ())
        if tiles:
            import sources
            box.addWidget(sources.SourceRow(tiles))
        self.sources_box.setVisible(bool(tiles))

    def _set_heading(self, info):
        app, title = window_heading(info)
        self.head.setVisible(bool(app or title))
        self.head_app.setText(app)
        self.head_app.setVisible(bool(app))
        self.head_title.set_full_text(title)
        full = (getattr(info, "window_title", "") or "") if info is not None else ""
        url = (getattr(info, "url", "") or "") if info is not None else ""
        self.head.setToolTip("\n".join(x for x in (full, url) if x))
        self.setWindowTitle(" · ".join(x for x in (app, title) if x) or "Brepper Dictate")

    def append_text(self, chunk: str):
        """Add a piece of the answer; safe from any thread."""
        self._chunk.emit(chunk)

    def add_cards(self, cards):
        """Cards from the bot's tools (cards.py) for the answer; safe from any thread."""
        self._cards_in.emit(list(cards))

    def show_progress(self, step: str):
        """The bot is busy with a step (a search, a page, a tool) before or
        while it answers; safe from any thread."""
        self._step.emit(step)

    def show_notice(self, text: str):
        """A word of the service while the answer waits (its model is not
        reachable); safe from any thread."""
        self._notice.emit(text)

    def finish(self):
        """The answer is complete; safe from any thread."""
        self._done.emit()

    def show_error(self, message: str):
        """Replace the content with one sentence; safe from any thread."""
        self._failed.emit(message)

    def text(self) -> str:
        """The latest answer so far, as the Markdown the bot sent."""
        return self._text

    def _display(self) -> str:
        shown = cards.to_markdown(self._cards)
        return self._prefix + self._text + (("\n\n" if self._text.strip() else "") + shown if shown else "")

    def blocks(self) -> list:
        """The text of each fenced block (each draft) in the answer so far."""
        return list(self._blocks)

    # --- GUI thread -------------------------------------------------------------

    def _on_chunk(self, chunk: str):
        if self._state == "error" or not chunk:
            return  # a late chunk from a request that already failed
        self._text += chunk
        self._state = "streaming"
        self._slow.stop()
        self._breathe(False)
        self.status.hide()
        self.view.show()
        self._render()
        self._fit()
        self._refit_later()
        self._update_buttons()

    def _on_cards(self, found):
        if self._state not in ("waiting", "streaming"):
            return
        for card in found:
            for a in card.get("actions") or []:
                if not isinstance(a, dict):
                    continue
                if a.get("say"):
                    a["_href"] = f"{LINK_SCHEME}:say/{len(self._actions)}"
                    a["_card_uid"] = card.get("uid")
                    self._actions.append(a)
                elif cards.openable(a.get("url")):
                    a["_href"] = self._file_link(a["url"], cards.label_name(a.get("label")))
            if card.get("uid") and card.get("type") not in cards.CLOSING:
                self._by_uid[str(card["uid"])] = card
            if card.get("type") in cards.CLOSING:
                self._close_card(card)
            if card.get("type") == "email_ready" and str(card.get("body") or "").strip():
                # Change it by hand (email_edit.py): its own button, before Send.
                card["actions"] = [{"id": "edit", "label": tr("Edit"), "_href": f"{LINK_SCHEME}:edit/{len(self._edits)}"}
                                   ] + [a for a in card.get("actions") or [] if isinstance(a, dict)]
                self._edits.append(card)
            if card.get("type") in ("contacts_found", "contact_picker"):
                for row in (card.get("contacts") or [])[:cards.MAX_ROWS]:
                    words = cards.pick_words(row) if isinstance(row, dict) else ""
                    if words:
                        row["_href"] = f"{LINK_SCHEME}:say/{len(self._actions)}"
                        self._actions.append({"say": words})
            for row in card.get("documents") or []:
                if isinstance(row, dict) and cards.openable(row.get("url")):
                    row["_href"] = self._file_link(row["url"], row.get("title") or "")
            if card.get("type") == "photos_found":
                for row in (card.get("photos") or [])[:cards.MAX_ROWS]:
                    if isinstance(row, dict) and cards.openable(row.get("url")):
                        row["_href"] = self._file_link(row["url"], row.get("original_name") or "")
                        self._load_thumb(row)
        self._cards += found
        if not cards.to_markdown(found) and not any(c.get("_shown_on") for c in found):
            return                       # none this window knows how to show
        self.view.show()
        self._render()
        self._fit()
        self._refit_later()

    def _on_step(self, step: str):
        if self._state not in ("waiting", "streaming"):
            return
        self._steps += 1
        self._slow.stop()                # the bot is at work
        self.status.setText(tr("Step {n} · {step}", n=self._steps, step=step))
        self.status.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        self.status.show()
        self._fit()

    def _on_notice(self, text: str):
        if self._state not in ("waiting", "streaming"):
            return
        self._slow.stop()
        self._slow_shown = True          # Hermes said what it is: no guess over it
        self._breathe(False)
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {theme.WARN};")
        self.status.show()
        self._fit()

    def _on_slow(self):
        """Nothing came for a long while: say so, the window keeps waiting."""
        if self._state != "waiting" or self._steps or self._slow_shown:
            return
        self._slow_shown = True
        self._breathe(False)
        self.status.setText(tr("No answer after {s} seconds. The bot or the language model behind it may not be "
                               "reachable; the window keeps waiting.", s=SLOW_S))
        self.status.setStyleSheet(f"color: {theme.WARN};")
        self.status.show()
        self._fit()

    def _on_done(self):
        self._slow.stop()
        self._breathe(False)
        if self._state == "error":
            return
        self._state = "done"
        if self._text.strip():
            self.status.hide()           # the last step's line
        if not self._text.strip() and not cards.to_markdown(self._cards):
            self._set_status(tr("The bot sent an empty answer."), theme.TEXT_MUTED)
        elif not self._text.strip():
            self.status.hide()
        self._update_buttons()
        for ms in (120, 600):            # once the last layout and fonts have settled
            QTimer.singleShot(ms, self._check_fit)
        if self.isActiveWindow() and not self.input.hasFocus():
            self.input.setFocus()        # ready for a follow-up

    def _submit(self):
        question = self.input.toPlainText().strip()
        if not question or self._state == "idle":
            return
        self.input.clear()
        if self.busy():
            self.queue(question)         # the answer is still coming: it goes right after
            return
        self.follow_up_requested.emit(question)

    def queue(self, question: str):
        """A question sent while the answer is still coming: kept, named
        above the field, and asked once the answer is in (send_queued).
        Several are asked as one. GUI thread."""
        question = question.strip()
        if not question:
            return
        self._queued = (self._queued + "\n\n" + question).strip()
        short = " ".join(self._queued.split())
        short = short if len(short) <= 90 else short[:89].rstrip() + "…"
        self.queued.setText(_html(tr("Goes after the answer: \u201c{question}\u201d", question=short))
                            + f' · <a href="back" style="color: {theme.SIGNAL};">{tr("Back into the field")}</a>')
        self.queued.show()
        self._refit_later()

    def send_queued(self):
        """The answer is in: the question kept meanwhile goes now."""
        if not self._queued or self.busy() or self._state in ("idle", "error"):
            return
        question, self._queued = self._queued, ""
        self.queued.hide()
        self.follow_up_requested.emit(question)

    def _unqueue(self):
        """The kept question back into the field, to change it (or after an error)."""
        if not self._queued:
            return
        question, self._queued = self._queued, ""
        self.queued.hide()
        rest = self.input.toPlainText().strip()
        self.input.setPlainText(question + ("\n\n" + rest if rest else ""))
        self.input.moveCursor(QTextCursor.MoveOperation.End)
        self.input.setFocus()
        self._refit_later()

    def _on_failed(self, message: str):
        self._state = "error"
        self._text = ""
        self._cards = []
        self._copied = None
        if self._prefix:
            self._render()           # the earlier turns stay
        else:
            self._blocks = []
            self.view.clear()
        self._set_status(message, theme.ERROR)
        self._unqueue()              # not asked into an error: back in the field, nothing lost

    def _breathe(self, on: bool):
        """The waiting line breathes while nothing has come yet."""
        if on:
            self._breath.start()
        else:
            self._breath.stop()
            self._calm.setOpacity(1.0)

    def show_note(self, message: str):
        """A line under the answer that leaves the answer as it is."""
        self.status.setText(message)
        self.status.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        self.status.show()
        self._fit()

    def _set_status(self, message: str, colour: str):
        asking = message == tr("Asking...")
        self._breathe(asking)
        if asking:
            self._slow_shown = False
            self._slow.start()
        else:
            self._slow.stop()
        self.status.setText(message)
        self.status.setStyleSheet(f"color: {colour};")
        self.status.show()
        if not self._prefix:
            self.view.hide()
        self._update_buttons()
        self._fit()

    def _update_buttons(self):
        has_text = bool(self._text.strip())
        self.copy_btn.setEnabled(has_text)
        self.insert_btn.setEnabled(has_text)
        self.send_btn.setEnabled(self._state != "idle")     # while the answer comes it keeps the question (queue)
        self.terminal_btn.setVisible(bool(self.resume) and not self.busy())
        self.insert_btn.setToolTip(
            tr("Closes this window and inserts the draft where the cursor was.") if self._draft()
            else tr("Closes this window and inserts the answer where the cursor was."))

    def _draft(self) -> str:
        """The one block of the latest answer when it has exactly one fenced
        block, else ""."""
        blocks = [text for kind, text, _ in split_blocks(self._text) if kind == "block"]
        return blocks[0] if len(blocks) == 1 and blocks[0].strip() else ""

    # --- rendering --------------------------------------------------------------

    def _on_scrolled(self, value: int):
        if not self._moving:
            self._stick = value >= self.view.verticalScrollBar().maximum() - 4

    def _on_range(self, low: int, high: int):
        """More answer (or a new window height): stay on the newest line when
        there; elsewhere Qt keeps the place."""
        if self._stick and not self._moving:
            self._move_bar(high)

    def _move_bar(self, value: int):
        self._moving = True
        try:
            self.view.verticalScrollBar().setValue(value)
        finally:
            self._moving = False

    def _in_place(self, work):
        """Run work (which builds the document anew or measures it at full
        height, both put the bar back to its top) with the reader kept in
        place: on the newest line when there, else on the same spot."""
        if self._moving:
            return work()
        bar = self.view.verticalScrollBar()
        keep = bar.value()
        self._moving = True
        try:
            return work()
        finally:
            self._moving = False
            self._move_bar(bar.maximum() if self._stick else keep)

    def _render(self):
        self._in_place(self._render_document)

    def _render_document(self):
        """Show the answer: Markdown as before, each fenced block as a card
        with its own Copy and Insert links."""
        segments = split_blocks(self._display())
        self._blocks = [text for kind, text, _ in segments if kind == "block"]
        if not self._blocks:
            self.view.setMarkdown(self._display())
            self._link_thumbs()
            self._chip_links()
            return
        self.view.clear()
        doc = self.view.document()
        cur = QTextCursor(doc)
        n = 0
        for kind, text, lang in segments:
            cur.movePosition(QTextCursor.MoveOperation.End)
            if kind == "prose":
                part = QTextDocument()
                part.setMarkdown(text)
                cur.insertFragment(QTextDocumentFragment(part))
            else:
                self._insert_card(cur, n, text, lang)
                n += 1
        # The empty paragraphs Qt keeps around a table at the start or the end
        # of the document: no extra line there.
        tiny = QTextCharFormat()
        tiny.setFontPointSize(1)
        for kind, block in ((segments[0][0], doc.firstBlock()), (segments[-1][0], doc.lastBlock())):
            if kind == "block" and not block.text():
                QTextCursor(block).setBlockCharFormat(tiny)
        self._link_thumbs()
        self._chip_links()

    def _chip_links(self):
        """A card's buttons (say/edit links) as chips: green on a dark green
        ground, with a little room inside, so they read as buttons."""
        doc = self.view.document()
        spans, links = [], []
        block = doc.begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                href = frag.charFormat().anchorHref()
                if href.startswith(f"{LINK_SCHEME}:say/") or href.startswith(f"{LINK_SCHEME}:edit/"):
                    spans.append((frag.position(), frag.length(), frag.charFormat()))
                elif href and (not href.startswith(f"{LINK_SCHEME}:") or href.startswith(f"{LINK_SCHEME}:view/")):
                    links.append((frag.position(), frag.length()))
                it += 1
            block = block.next()
        style_links(doc, links)
        for pos, length, fmt in reversed(spans):          # from the end: earlier positions stay put
            chip = QTextCharFormat(fmt)
            chip.setBackground(QColor(theme.SIGNAL_SOFT))
            chip.setForeground(QColor(theme.SIGNAL))
            chip.setFontUnderline(False)
            chip.setFontWeight(600)
            cur = QTextCursor(doc)
            cur.setPosition(pos)
            cur.setPosition(pos + length, QTextCursor.MoveMode.KeepAnchor)
            cur.mergeCharFormat(chip)
            for at in (pos + length, pos):
                pad = QTextCursor(doc)
                pad.setPosition(at)
                pad.insertText(CHIP_PAD, chip)

    def _link_thumbs(self):
        """Qt's Markdown keeps no link around a picture: each photo's
        thumbnail gets the link to its photo here."""
        if not self._thumbs and not self._asked:
            return
        prefix = f"{LINK_SCHEME}:thumb/"
        block = self.view.document().begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                fmt = frag.charFormat()
                name = fmt.toImageFormat().name() if fmt.isImageFormat() else ""
                n = name[len(prefix):].split(".")[0] if name.startswith(prefix) else ""
                if n.startswith("asked") and n[5:].isdigit():
                    # A picture sent with a follow-up: a click shows it large.
                    cur = QTextCursor(self.view.document())
                    cur.setPosition(frag.position())
                    cur.setPosition(frag.position() + frag.length(), QTextCursor.MoveMode.KeepAnchor)
                    link = QTextCharFormat()
                    link.setAnchor(True)
                    link.setAnchorHref(f"{LINK_SCHEME}:picture/{n[5:]}")
                    asked = self._asked[int(n[5:])] if int(n[5:]) < len(self._asked) else (None, "", "")
                    link.setToolTip(" · ".join(x for x in asked[1:] if x))
                    cur.mergeCharFormat(link)
                elif n.isdigit() and int(n) < len(self._thumbs) and self._thumbs[int(n)].get("_href"):
                    cur = QTextCursor(self.view.document())
                    cur.setPosition(frag.position())
                    cur.setPosition(frag.position() + frag.length(), QTextCursor.MoveMode.KeepAnchor)
                    link = QTextCharFormat()
                    link.setAnchor(True)
                    link.setAnchorHref(self._thumbs[int(n)]["_href"])
                    link.setToolTip(self._thumbs[int(n)].get("original_name") or "")
                    cur.mergeCharFormat(link)
                it += 1
            block = block.next()

    def _insert_card(self, cur: QTextCursor, n: int, text: str, lang: str):
        """One fenced block as a framed table: the links on top, the text below."""
        fmt = QTextTableFormat()
        fmt.setBorder(1)
        fmt.setBorderBrush(QColor(theme.LINE))
        fmt.setBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_Solid)
        fmt.setBorderCollapse(True)
        fmt.setCellPadding(9)
        fmt.setCellSpacing(0)
        fmt.setBackground(QColor(theme.INK))
        fmt.setWidth(QTextLength(QTextLength.Type.PercentageLength, 100))
        fmt.setTopMargin(6)
        fmt.setBottomMargin(10)
        table = cur.insertTable(2, 1, fmt)

        head = table.cellAt(0, 0).firstCursorPosition()
        right = QTextBlockFormat()
        right.setAlignment(Qt.AlignmentFlag.AlignRight)
        head.setBlockFormat(right)
        shade = QTextCharFormat()
        shade.setBackground(QColor(theme.INK))
        table.cellAt(0, 0).setFormat(shade)
        copy_label = tr("Copied") if self._copied == n else tr("Copy")
        head.insertText(copy_label, self._link_format(f"copy/{n}", tr("Copies only this text.")))
        head.insertText("\u2003\u2003", QTextCharFormat())
        head.insertText(tr("Insert"), self._link_format(
            f"insert/{n}", tr("Closes this window and inserts only this text where the cursor was.")))

        body = table.cellAt(1, 0).firstCursorPosition()
        plain = QTextCharFormat()
        plain.setForeground(QColor(theme.TEXT))
        if lang not in PROSE_LANGS:
            plain.setFontFamilies([QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()])
        body.insertText(text, plain)

    @staticmethod
    def _link_format(action: str, tip: str) -> QTextCharFormat:
        f = QTextCharFormat()
        f.setAnchor(True)
        f.setAnchorHref(f"{LINK_SCHEME}:{action}")
        f.setForeground(QColor(theme.SIGNAL))
        f.setFontWeight(600)
        f.setFontUnderline(False)
        f.setToolTip(tip)
        return f

    def _file_link(self, url: str, title: str) -> str:
        """The link of a card's file: opens it in Brepper (viewer.py)."""
        self._files.append({"url": url, "title": title})
        return f"{LINK_SCHEME}:view/{len(self._files) - 1}"

    def _load_thumb(self, row: dict):
        """Fetch a photo's picture in the background; the card shows a grey
        square until it is there."""
        n = len(self._thumbs)
        self._thumbs.append(row)
        row["_thumb"] = f"{LINK_SCHEME}:thumb/{n}"

        def fetch():
            import viewer
            try:
                data = viewer.fetch(row["url"])
            except Exception:  # noqa: BLE001 — the grey square stays; a click still opens it
                data = None
            self._thumb_in.emit(n, data)
        threading.Thread(target=fetch, daemon=True).start()

    def _on_thumb(self, n: int, data):
        if not data or n >= len(self._thumbs):
            return
        img = QImage.fromData(data)
        if img.isNull():
            return
        ratio = self.view.devicePixelRatioF()
        img = img.scaledToHeight(int(THUMB * ratio), Qt.TransformationMode.SmoothTransformation)
        img.setDevicePixelRatio(ratio)
        name = f"thumb/{n}.1"              # a new name: the document keeps the grey square under the old one
        self.view.images[name] = img
        old = self._thumbs[n]["_thumb"]
        self._thumbs[n]["_thumb"] = f"{LINK_SCHEME}:{name}"
        self._prefix = self._prefix.replace(f"({old})", f"({LINK_SCHEME}:{name})")
        if self._state != "idle":
            self._render()
            self._fit()

    def _on_link(self, url: QUrl):
        if url.scheme() != LINK_SCHEME:
            QDesktopServices.openUrl(url)
            return
        action, _, n = url.path().partition("/")
        if action == "say":
            self._say(int(n) if n.isdigit() else -1)
            return
        if action == "edit":
            self._edit(int(n) if n.isdigit() else -1)
            return
        if action == "picture":
            if n.isdigit() and int(n) < len(self._asked):
                import sources
                sources.show_picture(self._asked[int(n)], int(n) + 1)
            return
        if action == "view":
            if n.isdigit() and int(n) < len(self._files):
                import viewer
                viewer.show(self._files[int(n)]["url"], self._files[int(n)]["title"])
            return
        if not n.isdigit() or int(n) >= len(self._blocks):
            return
        if action == "copy":
            self._copy_block(int(n))
        elif action == "insert":
            self._insert_block(int(n))

    def _say(self, n: int):
        """A card's button: its words go to the bot as the next question,
        as if typed. Not while an answer is still coming."""
        if not 0 <= n < len(self._actions) or self._actions[n].get("_closed") or self.busy() \
                or self._state == "idle":
            return
        action = self._actions[n]
        if action.get("allow"):
            # Claude may use these tools now: the card says so, then the turn goes on.
            self.tools_allowed.emit(list(action["allow"]), bool(action.get("always")))
            self._close_card({"type": "done", "card_uid": action.get("_card_uid"), "text": tr("Allowed")})
        self.follow_up_requested.emit(action["say"])

    def _close_card(self, closing: dict):
        """A card is dealt with (an email went out, a deletion was
        confirmed): it says so and loses its buttons, also in an earlier
        turn of the conversation."""
        target = self._by_uid.get(str(closing.get("card_uid") or ""))
        if target is None:
            return                                   # shown as a card of its own
        closing["_shown_on"] = True
        if target.get("_done"):
            return
        label = cards.done_label(closing)
        if not any(c is target for c in self._cards):
            old = cards.to_markdown([target])
            target["_done"] = label
            self._prefix = self._prefix.replace(old, cards.to_markdown([target]))
        target["_done"] = label
        for a in target.get("actions") or []:
            if isinstance(a, dict):
                a["_closed"] = True                  # a link still on screen does nothing

    def _edit(self, n: int):
        """An email card's "Edit": the user changes the draft, the bot prepares it again."""
        if not 0 <= n < len(self._edits) or self._edits[n].get("_done") or self.busy() or self._state == "idle":
            return
        import email_edit
        dlg = email_edit.EmailEditDialog(self._edits[n], self)
        if dlg.exec() == QDialog.DialogCode.Accepted and not self.busy():
            self.follow_up_requested.emit(dlg.request())

    def _fit(self):
        self._in_place(self._fit_height)

    def _fit_height(self):
        """Grow with the answer up to MAX_HEIGHT, then the view scrolls.

        The text is measured at the width the view really has, without a
        scroll bar. The bar may still appear whenever the text does not fit
        (a measurement off by a line, fonts that changed): then the answer
        can be scrolled to, instead of hiding below the edge with nothing to
        show it is there. Run again on the next event-loop pass, when the
        style sheet and the fonts have been applied, and after the answer
        is complete (_check_fit)."""
        if self._sized:
            self._place()                # the user's size; the answer scrolls inside
            return
        if not self.view.isHidden():
            doc = self.view.document()
            width = self.view.viewport().width() if self.view.isVisible() else 0
            if width <= 0 or self.view.verticalScrollBar().isVisible():
                width = self.width() - 2 * MARGIN - 2 * PADDING - 2 * self.view.frameWidth()
            doc.setTextWidth(width)
            want = math.ceil(doc.size().height()) + 2 * self.view.frameWidth() + 2
            self.view.setFixedHeight(max(want, 24))
            h, top = self._wanted_height(), self._max_height()
            capped = h > top
            if capped:
                self.view.setFixedHeight(max(want - (h - top), 24))
            self.view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.resize(self.width(), min(self._wanted_height(), self._max_height()))
        self._place()

    def _check_fit(self):
        """After the answer: if any of it is still below the edge while the
        window could be taller, it grows by what is missing; the newest line
        is shown, and the window drawn anew (Windows sometimes keeps the old
        picture of a translucent window that just grew)."""
        if self.gone or not self.isVisible():
            return
        bar = self.view.verticalScrollBar()
        if not self._sized and not self.view.isHidden() and bar.maximum() > 0 and self.height() < self._max_height():
            self.view.setFixedHeight(self.view.height() + bar.maximum())
            self.resize(self.width(), min(self._wanted_height(), self._max_height()))
            self._place()
        if self._stick:
            self._move_bar(bar.maximum())
        self.update()

    def _max_height(self):
        """MAX_HEIGHT, and with the question unfolded the lines it shows
        beyond QUESTION_LINES on top, so the answer keeps its room (up to
        most of the screen)."""
        q = self.question
        if q.isHidden() or not (q.cut and q.open):
            return MAX_HEIGHT
        extra = q.heightForWidth(max(q.width(), 1)) - (QUESTION_LINES * q.fontMetrics().lineSpacing())
        screen = QGuiApplication.screenAt(self._anchor) or QGuiApplication.primaryScreen()
        room = int(screen.availableGeometry().height() * 0.85) if screen else MAX_HEIGHT
        return max(MAX_HEIGHT, min(MAX_HEIGHT + max(extra, 0), room))

    def _refit_later(self):
        QTimer.singleShot(0, self._fit)

    def _wanted_height(self):
        # Asked of the card at the real width (the labels wrap), not of the outer
        # layout: that one caches the card's hint until the next event loop pass.
        self.card.layout().invalidate()
        h = self.card.heightForWidth(self.width() - 2 * MARGIN)
        return (h if h > 0 else self.card.sizeHint().height()) + 2 * MARGIN

    def _place(self):
        """Beside the pointer, flipped to its other side and then clamped
        when the screen edge is near (the way PieOverlay.show_at clamps).
        Once dragged, it stays where it was put and is only kept on screen."""
        pos = self._anchor
        if self._moved:
            pos = self.frameGeometry().center()
        screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        g = screen.availableGeometry()
        w, h = self.width(), self.height()
        if self._moved:
            self.move(min(max(self.x(), g.left()), g.right() - w), min(max(self.y(), g.top()), g.bottom() - h))
            return
        x = pos.x() + GAP
        if x + w > g.right():
            x = pos.x() - GAP - w
        y = pos.y() + GAP
        if y + h > g.bottom():
            y = pos.y() - GAP - h
        x = min(max(x, g.left()), g.right() - w)
        y = min(max(y, g.top()), g.bottom() - h)
        self.move(x, y)

    def _copy(self):
        if not self._text:
            return
        QGuiApplication.clipboard().setText(self._text)
        self.copy_btn.setText(tr("Copied"))
        QTimer.singleShot(1200, lambda: self.copy_btn.setText(tr("Copy")))

    def _copy_block(self, n: int):
        QGuiApplication.clipboard().setText(self._blocks[n])
        self._show_copied(n)
        QTimer.singleShot(1200, lambda: self._copied == n and self._show_copied(None))

    def _show_copied(self, n):
        """Switch a block's link between "Copy" and "Copied", scroll position kept."""
        self._copied = n
        self._render()

    def _insert_block(self, n: int):
        text = self._blocks[n]
        if not text.strip():
            return
        self.close()
        self.insert_requested.emit(text)

    def _insert(self):
        # The one draft of an answer is what the user wants pasted, not the words around it.
        text = self._draft() or self._text
        if not text:
            return
        # Close first, so the previous window has the focus again when the caller pastes.
        self.close()
        self.insert_requested.emit(text)

    # --- moving and resizing by hand ---------------------------------------------------

    def _start_sizing(self):
        """From now on the window has the size the user gives it: the view
        takes whatever room there is and scrolls."""
        self._sized = True
        self._moved = True
        self.setMinimumHeight(MIN_HEIGHT)
        self.view.setMinimumHeight(40)
        self.view.setMaximumHeight(16777215)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        if self._prefix or self._text:
            self.view.show()

    def _edges_at(self, p) -> Qt.Edge:
        e = Qt.Edge(0)
        if p.x() < EDGE:
            e |= Qt.Edge.LeftEdge
        elif p.x() >= self.width() - EDGE:
            e |= Qt.Edge.RightEdge
        if p.y() < EDGE:
            e |= Qt.Edge.TopEdge
        elif p.y() >= self.height() - EDGE:
            e |= Qt.Edge.BottomEdge
        return e

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.grip.move(self.width() - MARGIN - self.grip.width() - 2, self.height() - MARGIN - self.grip.height() - 2)
        self.grip.raise_()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        edges = self._edges_at(event.position().toPoint())
        handle = self.windowHandle()
        if edges != Qt.Edge(0):
            self._start_sizing()
            if handle is not None and handle.startSystemResize(edges):
                return                   # the window system resizes it
            self._resize = (edges, self.geometry(), event.globalPosition().toPoint())
            return
        self._moved = True
        if handle is not None and handle.startSystemMove():
            return                       # the window system moves it (X11, Wayland, Windows)
        self._drag = event.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, event):
        if self._resize is not None:
            edges, g, start = self._resize
            d = event.globalPosition().toPoint() - start
            left, top, right, bottom = g.left(), g.top(), g.right(), g.bottom()
            if edges & Qt.Edge.LeftEdge:
                left = min(left + d.x(), right - MIN_WIDTH)
            if edges & Qt.Edge.RightEdge:
                right = max(right + d.x(), left + MIN_WIDTH)
            if edges & Qt.Edge.TopEdge:
                top = min(top + d.y(), bottom - MIN_HEIGHT)
            if edges & Qt.Edge.BottomEdge:
                bottom = max(bottom + d.y(), top + MIN_HEIGHT)
            self.setGeometry(left, top, right - left + 1, bottom - top + 1)
        elif self._drag is not None:
            self.move(event.globalPosition().toPoint() - self._drag)
        else:
            shape = _CURSORS.get(self._edges_at(event.position().toPoint()))
            if shape is None:
                self.unsetCursor()
            else:
                self.setCursor(shape)
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag = None
        self._resize = None
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        self.gone = True
        was_open = self.isVisible()
        super().closeEvent(event)
        if was_open:  # a deferred close after Esc or Insert must not report twice
            self.closed.emit()
