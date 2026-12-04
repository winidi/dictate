"""The "Connect phone" assistant: three steps that Dictate checks itself.

1. Tailscale on this PC: installed, signed in, MagicDNS on. Shows the account,
   because the phone must sign in with the same one.
2. Phone access: the Dictate server inside this app, shared with
   `tailscale serve`, checked through the MagicDNS name (phone_link.py).
3. The phone: a setup code with a token of its own, three instructions, and
   "connected" as soon as the phone's first request with that token arrives.

The "Built-in" connection replaces step 1 with Dictate's own network node
(net_helper.py): a Tailscale account (sign in once in the browser) or an own
Headscale (address and key). The phone then gets a join code and joins the
same network without the Tailscale app.

Every external command runs on a worker thread with a timeout; the results
come back through a signal, so the window never freezes.
"""
import threading
from urllib.parse import urlparse

from PyQt6.QtCore import QObject, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QGuiApplication, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QRadioButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

import core
import net_helper
import person_bot
import phone_link
import tailscale_util as ts
import theme
from i18n import tr
from server import people as people_store
from server import tokens as tokens_mod
from server import usage as usage_mod

# The look "Tinte" (theme.py). Badges carry ink text on these.
GREEN, RED, GREY, AMBER = theme.SIGNAL, theme.ERROR, theme.TEXT_FAINT, theme.WARN
STATUS_POLL_MS = 3000      # step 1 while waiting for an install or a sign-in
USED_POLL_MS = 1000        # step 3 while waiting for the phone
ENABLE_RETRY_MS = 5000     # step 2 after "allow in browser"
LOGIN_RETRY_MS = 2000      # built-in network while the sign-in page is open


def qr_pixmap(text: str, size: int) -> QPixmap:
    """A QR code as dark modules on white, at a whole number of pixels per
    module so it stays sharp. Light background in every theme: scanners
    expect it."""
    import qrcode
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=3)
    qr.add_data(text)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    n = len(matrix)
    scale = max(2, size // n)
    pm = QPixmap(n * scale, n * scale)
    pm.fill(QColor("white"))
    p = QPainter(pm)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("black"))
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            if dark:
                p.drawRect(x * scale, y * scale, scale, scale)
    p.end()
    return pm


def _button(label, fn) -> QPushButton:
    """A button that Enter never presses by itself: Enter in the name field
    must not switch phone access off or close the window."""
    b = QPushButton(label)
    b.setAutoDefault(False)
    b.setDefault(False)
    b.clicked.connect(fn)
    return b


def _fmt_time(stamp: str) -> str:
    """"2026-11-07T14:02:11" -> "07.11. 14:02"."""
    try:
        date, clock = stamp.split("T")
        _, m, d = date.split("-")
        return f"{d}.{m}. {clock[:5]}"
    except ValueError:
        return stamp


class _Signals(QObject):
    done = pyqtSignal(object, object)     # callback, value: a worker's result for the GUI thread
    url = pyqtSignal(str)                 # a sign-in page to open


class CopyRow(QWidget):
    """A command to paste into a terminal, with a copy button."""

    def __init__(self, text=""):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit(text)
        self.edit.setReadOnly(True)
        self.edit.setStyleSheet("font-family: Consolas, 'DejaVu Sans Mono', monospace;")
        h.addWidget(self.edit, 1)
        self.btn = _button(tr("Copy"), self._copy)
        h.addWidget(self.btn)

    def set(self, text):
        self.edit.setText(text)
        self.setVisible(bool(text))

    def _copy(self):
        QGuiApplication.clipboard().setText(self.edit.text())
        self.btn.setText(tr("Copied"))
        QTimer.singleShot(1500, lambda: self.btn.setText(tr("Copy")))


class StepBox(QFrame):
    """One numbered step: a round badge (number, ✓ or !), a title, a text,
    a copy row and a row of buttons that change with the state."""

    def __init__(self, number, title, bar=True):
        super().__init__()
        self.number = number
        self.bar = bar          # a running bar while busy (step 3 has its own)
        self.setObjectName("step")
        grid = QGridLayout(self)
        grid.setContentsMargins(14, 12, 14, 12)
        grid.setHorizontalSpacing(12)
        self.badge = QLabel(str(number))
        self.badge.setFixedSize(30, 30)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        grid.addWidget(self.badge, 0, 0, Qt.AlignmentFlag.AlignTop)
        self.title = QLabel(title)
        self.title.setStyleSheet(theme.heading_css(theme.TYPE["lead"], 700))
        grid.addWidget(self.title, 0, 1)
        self.body = QVBoxLayout()
        self.body.setSpacing(8)
        grid.addLayout(self.body, 1, 1)
        grid.setColumnStretch(1, 1)
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.TextFormat.RichText)
        self.text.setOpenExternalLinks(True)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.body.addWidget(self.text)
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setMaximumHeight(6)
        self.busy.setTextVisible(False)
        self.busy.hide()
        self.body.addWidget(self.busy)
        self.copy = CopyRow()
        self.copy.hide()
        self.body.addWidget(self.copy)
        self.small = QLabel()
        self.small.setWordWrap(True)
        self.small.setStyleSheet(theme.caption_css())
        self.small.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.small.hide()
        self.body.addWidget(self.small)
        self.buttons = QHBoxLayout()
        self.buttons.addStretch()
        self.body.addLayout(self.buttons)
        self._buttons = []
        self.set_state("idle")

    def set_state(self, state):
        """idle (grey number), busy (amber number), ok (green ✓), error (red !)."""
        self.state = state
        colour = {"ok": GREEN, "error": RED, "busy": AMBER}.get(state, GREY)
        mark = {"ok": "✓", "error": "!"}.get(state, str(self.number))
        self.badge.setText(mark)
        self.badge.setStyleSheet(f"background: {colour}; color: {theme.INK}; border-radius: 15px;"
                                 "font-size: 15px; font-weight: 700;")
        self.busy.setVisible(state == "busy" and self.bar)

    def show_text(self, html, small="", copy=""):
        self.text.setText(html)
        self.small.setText(small)
        self.small.setVisible(bool(small))
        self.copy.set(copy)

    def set_buttons(self, *buttons):
        """buttons: (label, callback) pairs, the main action first."""
        for b in self._buttons:
            b.setParent(None)
            b.deleteLater()
        self._buttons = []
        for label, fn in buttons:
            b = _button(label, fn)
            self.buttons.insertWidget(self.buttons.count() - 1, b)
            self._buttons.append(b)


class PhoneDialog(QDialog):
    def __init__(self, access: phone_link.PhoneAccess, on_access=None, parent=None):
        """access: the main window's PhoneAccess (the server outlives this
        window); on_access(port or None): phone access was switched on/off."""
        super().__init__(parent)
        self.access = access
        self.people = people_store.PeopleStore()   # each person's bot (server/people.py)
        self.on_access = on_access or (lambda port: None)
        self.setWindowTitle(tr("Connect devices"))
        self._sig = _Signals()
        self._sig.done.connect(lambda fn, value: None if self._closed else fn(value))
        self._sig.url.connect(self._open_url)
        self._closed = False
        self._status = None            # last ts.Status
        self._status_running = False
        self._ensure_running = False
        self._login = None
        self._installing = False       # downloading the installer
        self._awaiting_install = False # the installer runs; "not installed" is expected meanwhile
        self._token = None             # the device code on screen
        self._kind = phone_link.PHONE_KIND   # what step 3 sets up: a phone or another computer
        self._connected_shown = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        page = QWidget()
        scroll.setWidget(page)
        v = QVBoxLayout(page)
        v.setContentsMargins(20, 18, 20, 12)
        v.setSpacing(12)
        head = QLabel(tr("Connect devices"))
        head.setStyleSheet(theme.heading_css(theme.TYPE["title"]))
        v.addWidget(head)
        intro = QLabel(tr("Dictate on your phone too, through this PC: three steps, and Dictate "
                          "checks each one itself. It is free and works from anywhere."))
        intro.setWordWrap(True)
        v.addWidget(intro)

        # The ways to connect, side by side: the Tailscale app, or Brepper's
        # built-in network with a Tailscale account, an own server or the
        # test service. The last three are the built-in mode underneath.
        mode_box = QVBoxLayout()
        mode_box.setSpacing(4)
        # Asked as a question, so the four ways read as a choice and not as
        # Tailscale being required: the first is only preselected.
        ask = QLabel(tr("How should the phone reach this PC? Choose one:"))
        ask.setStyleSheet("font-weight: 700;")
        mode_box.addWidget(ask)
        self.mode_system = QRadioButton(tr("Tailscale app on this PC and the phone"))
        self.net_tailscale = QRadioButton(tr("Tailscale account, without the app (sign in once in the browser)"))
        self.net_headscale = QRadioButton(tr("Own server (Headscale), for example your own VPS"))
        self.net_dictate = QRadioButton(tr("net.brepper.com: free test service, no account"))
        self._mode_group = QButtonGroup(self)
        for b in (self.mode_system, self.net_tailscale, self.net_headscale, self.net_dictate):
            self._mode_group.addButton(b)
            mode_box.addWidget(b)
        v.addLayout(mode_box)

        self.step1 = StepBox(1, tr("Tailscale on this PC"))
        self.step2 = StepBox(2, tr("Phone access"))
        self.step3 = StepBox(3, tr("Set up a device"), bar=False)
        for s in (self.step1, self.step2, self.step3):
            v.addWidget(s)
        self._build_net_form()
        if access.mode != phone_link.MODE_BUILTIN:
            self.mode_system.setChecked(True)
        self.mode_system.toggled.connect(lambda on: on and self._switch_mode(False))
        for b in (self.net_tailscale, self.net_headscale, self.net_dictate):
            b.toggled.connect(lambda on, b=b: on and self._net_choice(b))
        self._build_phone_part()
        self._build_list(v)
        v.addStretch()

        bottom = QHBoxLayout()
        bottom.setContentsMargins(20, 6, 20, 14)
        bottom.addStretch()
        close = _button(tr("Close"), self.close)
        bottom.addWidget(close)
        outer.addLayout(bottom)

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(STATUS_POLL_MS)
        self._status_timer.timeout.connect(self.check_tailscale)
        self._used_timer = QTimer(self)
        self._used_timer.setInterval(USED_POLL_MS)
        self._used_timer.timeout.connect(self._poll_used)
        self._enable_timer = QTimer(self)
        self._enable_timer.setInterval(ENABLE_RETRY_MS)
        self._enable_timer.timeout.connect(lambda: self.ensure_access(quiet=True))
        self._enable_tries = 0
        self._login_timer = QTimer(self)
        self._login_timer.setInterval(LOGIN_RETRY_MS)
        self._login_timer.timeout.connect(lambda: self.ensure_access(quiet=True))
        self._login_url_opened = ""

        self.resize(720, 860)
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.resize(min(720, avail.width() - 40), min(900, avail.height() - 60))

        self.step2.show_text(tr("Waits for step 1."))
        self._phone_waiting()
        self.refresh_list()
        self._start_mode()

    @property
    def builtin(self) -> bool:
        return self.access.mode == phone_link.MODE_BUILTIN

    def _start_mode(self):
        if self.builtin:
            self.step1.title.setText(tr("Network"))
            self.net_form.hide()
            self._builtin_start()
        else:
            self.step1.title.setText(tr("Tailscale on this PC"))
            self.net_form.hide()
            self.check_tailscale()

    def _save_cfg(self):
        try:
            core.save_config(self.access.cfg)
        except Exception:
            core.log.exception("could not save the settings")

    def _switch_mode(self, builtin):
        want = phone_link.MODE_BUILTIN if builtin else phone_link.MODE_SYSTEM
        if self.access.mode == want:
            return
        for t in (self._status_timer, self._enable_timer, self._login_timer):
            t.stop()
        self._status = None
        self.step1.set_state("busy")
        self.step1.set_buttons()
        self.step1.show_text(tr("Switching …"))

        def work():
            if self.access.on or self.access.server is not None or self.access.net is not None:
                self.access.stop(unmap=True)
            self.access.cfg["phone_net"] = want
            return want
        self._bg(work, lambda _: (self.on_access(None), self._save_cfg(), self._step2_waits(),
                                  self._start_mode()))

    # --- built-in network (step 1) ----------------------------------------------------
    def _build_net_form(self):
        self.net_form = QWidget()
        f = QVBoxLayout(self.net_form)
        f.setContentsMargins(0, 0, 0, 0)
        f.setSpacing(6)
        self.hs_box = QWidget()
        g = QGridLayout(self.hs_box)
        g.setContentsMargins(22, 0, 0, 0)
        self.net_control = QLineEdit()
        self.net_control.setPlaceholderText(tr("https://net.example.com or a join code"))
        self.net_control.editingFinished.connect(self._join_code_pasted)
        self.net_pc_key = QLineEdit()
        self.net_pc_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.net_phone_key = QLineEdit()
        self.net_phone_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.net_phone_key.setPlaceholderText(tr("optional"))
        self.net_pc_key.setPlaceholderText(tr("only for a Headscale without Dictate sign-up"))
        for row, (label, w) in enumerate(((tr("Server or join code:"), self.net_control),
                                          (tr("Key for this PC:"), self.net_pc_key),
                                          (tr("Key for the phone:"), self.net_phone_key))):
            g.addWidget(QLabel(label), row, 0)
            g.addWidget(w, row, 1)
        f.addWidget(self.hs_box)
        self.test_notice = QLabel(tr(
            "net.brepper.com is a free test service without any guarantee: it may be slow, fail or be "
            "switched off at any time, and nobody is responsible for it working. For lasting use choose a "
            "Tailscale account or your own server. Audio and text stay encrypted end to end; the service "
            "only introduces the devices."))
        self.test_notice.setWordWrap(True)
        self.test_notice.setContentsMargins(22, 0, 0, 0)
        self.test_notice.setStyleSheet(f"color: {theme.WARN};")
        f.insertWidget(0, self.test_notice)
        cfg = self.access.cfg
        control = self.access.control_url
        test_url = phone_link.dictate_net_url(cfg)
        ours = bool(test_url) and cfg.get("net_register_url") == net_helper.check_control(test_url)
        self.net_dictate.setVisible(bool(test_url))   # the test network: only where it is switched on
        if control:
            self.net_control.setText(control)
        if self.access.mode == phone_link.MODE_BUILTIN:
            self._active_net_button().setChecked(True)
        self.hs_box.setVisible(self.net_headscale.isChecked())
        self.test_notice.setVisible(self.net_dictate.isChecked())
        self.step1.body.insertWidget(1, self.net_form)
        self.net_form.hide()

    def _active_net_button(self):
        """The built-in network this PC uses (or would use first): the test
        service only when this PC already signed up there, an own server when
        one is set, else a Tailscale account (the default: nothing to host)."""
        cfg = self.access.cfg
        test_url = phone_link.dictate_net_url(cfg)
        if test_url and cfg.get("net_register_url") == net_helper.check_control(test_url):
            return self.net_dictate
        if self.access.control_url:
            return self.net_headscale
        return self.net_tailscale

    def _net_choice(self, button):
        """A built-in network chosen at the top: from the Tailscale app this
        switches the mode; within the built-in mode the form asks to connect,
        unless it is the network already in use."""
        self.hs_box.setVisible(button is self.net_headscale)
        self.test_notice.setVisible(button is self.net_dictate)
        if self.access.mode != phone_link.MODE_BUILTIN:
            self._switch_mode(True)
            return
        if self.access.net_configured() and button is self._active_net_button():
            if not self.net_form.isHidden():
                self._builtin_start()
            return
        self._show_net_form()

    def _join_code_pasted(self):
        text = self.net_control.text().strip()
        if not text.lower().startswith("dictate://join"):
            return
        try:
            info = net_helper.parse_join(text)
        except ValueError as e:
            self.step1.show_text(tr("That code cannot be used here."), small=str(e))
            return
        self.net_control.setText(info.control)
        if info.key and not self.net_pc_key.text().strip():
            self.net_pc_key.setText(info.key)

    def _show_net_form(self, text=None, small=""):
        self._login_timer.stop()
        s1 = self.step1
        s1.set_state("idle" if text is None else "error")
        s1.show_text(text or tr("Brepper Dictate connects this PC and your phone through its own private "
                                "network, without the Tailscale app. Click Connect to start."), small=small)
        self.net_form.show()
        s1.set_buttons((tr("Connect"), self._net_connect))
        self._step2_waits()

    def _builtin_start(self):
        self._status_timer.stop()
        chosen = self._mode_group.checkedButton()
        other = chosen in (self.net_tailscale, self.net_headscale, self.net_dictate) and chosen is not self._active_net_button()
        if not self.access.net_configured() or other:
            self._show_net_form()
            return
        self.net_form.hide()
        self.step1.set_state("busy")
        self.step1.set_buttons()
        self.step1.show_text(tr("Connecting to the network …"))
        self.ensure_access()

    def _net_connect(self):
        if self.net_dictate.isChecked():
            self._net_register(phone_link.dictate_net_url(self.access.cfg))
            return
        if self.net_tailscale.isChecked():
            control, pc_key, phone_key = "", "", ""
        else:
            self._join_code_pasted()
            control = self.net_control.text().strip()
            pc_key, phone_key = self.net_pc_key.text().strip(), self.net_phone_key.text().strip()
            if not control:
                self._show_net_form(tr("Enter the address of your server."))
                return
            same_node = control.rstrip("/") == self.access.control_url and net_helper.registered(self.access.net_state_dir)
            if not pc_key and not same_node:
                # An own server with our setup: sign up by its address, like the Dictate network.
                self._net_register(control)
                return
        try:
            self.access.net_setup(control, pc_key, phone_key)
        except ValueError as e:
            self._show_net_form(tr("That does not work yet: {why}", why=_esc(str(e))))
            return
        self._save_cfg()
        self.net_pc_key.clear()                # used once; the node keeps its own identity
        self.net_form.hide()
        self.step1.set_state("busy")
        self.step1.set_buttons()
        self.step1.show_text(tr("Connecting to the network …"))
        self.ensure_access()

    def _net_register(self, url):
        """Sign up without an account at a server with Dictate sign-up
        (dictate-register), then connect. An account this PC already has
        there is kept; one at another server is deleted first."""
        try:
            url = net_helper.check_control(url)
        except ValueError as e:
            self._show_net_form(tr("That does not work yet: {why}", why=_esc(str(e))))
            return
        self.net_form.hide()
        self.step1.set_state("busy")
        self.step1.set_buttons()
        self.step1.show_text(tr("Signing up at {server} …", server=_esc(urlparse(url).hostname or url)))
        acc = self.access

        def work():
            cfg = acc.cfg
            if cfg.get("net_register_url") == url and cfg.get("net_account") and net_helper.registered(acc.net_state_dir):
                cfg["phone_net"], cfg["net_chosen"] = phone_link.MODE_BUILTIN, True
                return "kept"
            if cfg.get("net_account"):
                acc.net_forget()
            acc.net_register(url)
            return "new"
        self._bg(work, self._on_registered)

    def _on_registered(self, value):
        if isinstance(value, Exception):
            self._show_net_form(*_signup_problem(value))
            return
        self._save_cfg()
        self.step1.show_text(tr("Connecting to the network …"))
        self.ensure_access()

    def _net_leave(self):
        answer = QMessageBox.question(self, tr("Leave network"), tr(
            "Remove this PC from the network? Phones can no longer reach it until you connect again."))
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.step1.set_state("busy")
        self.step1.set_buttons()
        self.step1.show_text(tr("Leaving the network …"))
        self._bg(self.access.net_forget, lambda _: (self.on_access(None), self._save_cfg(), self._show_net_form()))

    def _on_builtin_result(self, r) -> bool:
        """Step 1 of the built-in mode; True when r was about the network."""
        s1 = self.step1
        if r.ok:
            self._login_timer.stop()
            st = self.access.net_snapshot()
            s1.set_state("ok")
            s1.show_text(tr("Connected: this PC is <b>{name}</b> in the network <b>{net}</b>.",
                            name=_esc(st.name if st else ""), net=_esc(self._net_label(st))))
            s1.set_buttons((tr("Leave network"), self._net_leave))
            return False
        if r.code == "login":
            s1.set_state("busy")
            s1.show_text(tr("Sign this PC in to Tailscale once: click <b>Sign in</b> and log in in the "
                            "browser. Dictate continues by itself."))
            s1.set_buttons((tr("Sign in"), lambda: self._open_login(r.url)),
                           (tr("Other network"), self._show_net_form))
            if not self._login_timer.isActive():
                self._login_timer.start()
            self._step2_waits()
            return True
        self._login_timer.stop()
        if r.code == "netsetup":
            self._show_net_form()
        elif r.code == "netkey":
            self._show_net_form(tr("The network did not accept the key. Create a new key on your "
                                   "Headscale server and enter it."), small=r.detail)
        elif r.code == "helper":
            s1.set_state("error")
            s1.show_text(tr("The network part of Dictate is missing. Please install Dictate again."),
                         small=r.detail)
            s1.set_buttons((tr("Check again"), lambda: self.ensure_access()))
        elif r.code == "net":
            s1.set_state("error")
            s1.show_text(tr("Dictate could not connect to the network. Check the internet connection "
                            "and the server address."), small=r.detail)
            s1.set_buttons((tr("Check again"), lambda: self.ensure_access()),
                           (tr("Other network"), self._show_net_form))
        else:
            st = self.access.net_snapshot()
            if st and st.state == "running":
                s1.set_state("ok")
                s1.show_text(tr("Connected: this PC is <b>{name}</b> in the network <b>{net}</b>.",
                                name=_esc(st.name), net=_esc(self._net_label(st))))
                s1.set_buttons((tr("Leave network"), self._net_leave))
            return False
        self._step2_waits()
        return True

    def _net_label(self, st):
        if not self.access.control_url:
            return (st.tailnet if st else "") or "Tailscale"
        return self.access.control_url.split("://", 1)[-1]

    def _open_login(self, url):
        self._login_url_opened = url
        self._open_url(url)

    # --- plumbing ---------------------------------------------------------------
    def _bg(self, fn, done):
        def work():
            try:
                value = fn()
            except Exception as e:             # shown as text, never a crash
                core.log.exception("phone assistant")
                value = e
            self._sig.done.emit(done, value)
        threading.Thread(target=work, daemon=True).start()

    def _open_url(self, url):
        QDesktopServices.openUrl(QUrl(url))

    def closeEvent(self, event):
        self._closed = True
        for t in (self._status_timer, self._used_timer, self._enable_timer, self._login_timer):
            t.stop()
        super().closeEvent(event)

    # --- step 1 -------------------------------------------------------------------
    def check_tailscale(self):
        if self._status_running:
            return
        self._status_running = True
        if self._status is None:
            self.step1.set_state("busy")
            self.step1.show_text(tr("Checking …"))
        self._bg(ts.status, self._on_status)

    def _on_status(self, st):
        self._status_running = False
        if self.builtin:
            return                               # an answer from before the switch
        if isinstance(st, Exception):
            st = ts.Status(installed=bool(ts.find_cli()), state="Error", message=str(st))
        before = self._status
        self._status = st
        s1 = self.step1
        if st.ready:
            self._status_timer.stop()
            if self._login:
                self._login.stop()
                self._login = None
            s1.set_state("ok")
            s1.show_text(tr("Ready. This PC is signed in as <b>{account}</b>. Your phone must "
                            "sign in with this <b>same account</b>.", account=_esc(st.login_name or st.tailnet)))
            s1.set_buttons()
            if before is None or not before.ready or not self.access.on:
                self.ensure_access()
            self._update_account_line()
            return
        # Not ready: say why, offer the next step, and watch for the change.
        self._status_timer.start()
        if self._installing or self._login is not None or (self._awaiting_install and not st.installed):
            return                              # the text of that action stays until it is done
        self._awaiting_install = False
        s1.set_state("error")
        self._step2_waits()
        if not st.installed:
            self._show_install()
        elif st.state == "NeedsLogin":
            s1.show_text(tr("Tailscale is installed but not signed in yet."))
            s1.set_buttons((tr("Sign in"), lambda: self.start_login("login")))
        elif st.state == "Stopped":
            s1.show_text(tr("Tailscale is switched off."))
            s1.set_buttons((tr("Switch on"), lambda: self.start_login("up")))
        elif st.state in ("Starting", "NoState"):
            s1.set_state("busy")
            s1.show_text(tr("Tailscale is starting …"))
            s1.set_buttons()
        elif st.state == "NeedsMachineAuth":
            s1.show_text(tr("The owner of the Tailscale network still has to approve this PC. "
                            "Approve it on the Machines page, then come back."))
            s1.set_buttons((tr("Open Machines page"), lambda: self._open_url("https://login.tailscale.com/admin/machines")))
        elif st.state == "NoDaemon":
            if core.IS_WINDOWS:
                s1.show_text(tr("Tailscale is installed but not running."), small=st.message)
                s1.set_buttons((tr("Start Tailscale"), self._start_windows_app))
            else:
                s1.show_text(tr("Tailscale is installed but its service is not running. Open a terminal, "
                                "paste this command and press Enter:"), small=st.message,
                             copy="sudo systemctl enable --now tailscaled")
                s1.set_buttons((tr("Check again"), self.check_tailscale))
        elif st.running and not st.magic_dns:
            s1.show_text(tr("In your Tailscale account <b>MagicDNS</b> is switched off. Dictate needs it, "
                            "so the phone finds this PC by its name. Open the DNS page, click "
                            "<b>Enable MagicDNS</b>, then come back."))
            s1.set_buttons((tr("Open DNS settings"), lambda: self._open_url(ts.DNS_ADMIN_URL)),
                           (tr("Check again"), self.check_tailscale))
        else:
            s1.show_text(tr("Dictate cannot read the state of Tailscale."), small=st.message or st.state)
            s1.set_buttons((tr("Check again"), self.check_tailscale))

    def _show_install(self):
        s1 = self.step1
        lead = tr("Tailscale is not installed yet. Tailscale connects your phone with this PC, "
                  "privately and from anywhere. It is free.")
        if core.IS_WINDOWS:
            s1.show_text(lead)
            s1.set_buttons((tr("Install Tailscale"), self.install_windows))
        elif core.IS_LINUX:
            s1.show_text(lead + "<br><br>" + tr("Open a terminal, paste this command and press Enter. "
                                                "It asks for your password. Dictate notices by itself when it is done."),
                         copy=ts.LINUX_INSTALL_CMD)
            s1.set_buttons()
        else:
            s1.show_text(lead + "<br><br>" + tr("Install Tailscale from its website, open it and sign in. "
                                                "Dictate notices by itself when it is done."))
            s1.set_buttons((tr("Open download page"), lambda: self._open_url(ts.MACOS_DOWNLOAD_URL)))

    def install_windows(self):
        self._installing = True
        s1 = self.step1
        s1.set_state("busy")
        s1.set_buttons()
        s1.show_text(tr("Downloading Tailscale …"))
        progress = lambda done, total: self._sig.done.emit(self._on_install_progress, (done, total))  # noqa: E731

        def work():
            path = ts.download_windows_installer(progress)
            ok, signer = ts.windows_signature(path)
            if not ok:
                raise RuntimeError(tr("The downloaded file is not signed by Tailscale ({signer}).",
                                      signer=signer or "?"))
            ts.launch_installer(path)
            return path
        self._bg(work, self._on_installer_started)

    def _on_install_progress(self, value):
        done, total = value
        if self._installing and total:
            self.step1.show_text(tr("Downloading Tailscale … {pct} %", pct=int(done * 100 / total)))

    def _on_installer_started(self, result):
        s1 = self.step1
        if isinstance(result, Exception):
            self._installing = False
            s1.set_state("error")
            s1.show_text(tr("Tailscale could not be installed automatically. Download it from "
                            "<a href='{url}'>tailscale.com/download</a> and install it; Dictate "
                            "notices by itself when it is done.", url=ts.DOWNLOAD_PAGE_URL), small=str(result))
            s1.set_buttons((tr("Try again"), self.install_windows))
            return
        s1.show_text(tr("The Tailscale installer is open. Windows asks whether it may make changes: "
                        "click <b>Yes</b> and follow the installer. Afterwards Tailscale asks you to "
                        "sign in. Dictate notices by itself when it is done."))
        s1.set_buttons((tr("Download again"), self.install_windows))
        self._installing = False
        self._awaiting_install = True
        self._status_timer.start()

    def _start_windows_app(self):
        if not ts.launch_windows_app():
            self.step1.show_text(tr("Start Tailscale from the Start menu."))
        self._status_timer.start()

    def start_login(self, how):
        """how: "login" for a first sign-in, "up" to switch Tailscale on."""
        if self._login is not None:
            return
        s1 = self.step1
        s1.set_state("busy")
        s1.set_buttons()
        s1.show_text(tr("Your browser opens the Tailscale sign-in. Sign in there, for example with your "
                        "Google or Microsoft account. Dictate notices by itself when it is done.")
                     if how == "login" else tr("Switching Tailscale on …"))
        self._login = ts.LoginProcess(args=(how,), on_url=self._sig.url.emit).start()
        self._login_url_shown = False
        self._status_timer.start()
        QTimer.singleShot(1000, self._watch_login)

    def _watch_login(self):
        lp = self._login
        if lp is None or self._closed:
            return
        if lp.url and not self._login_url_shown:
            self._login_url_shown = True
            self.step1.show_text(self.step1.text.text() + "<br><br>" + tr(
                "No browser window? <a href='{url}'>Open the sign-in page</a>.", url=lp.url))
        if lp.done.is_set():
            self._login = None
            out = lp.output
            low = out.lower()
            if ts.needs_all_flags(out):
                self.step1.set_state("error")
                self.step1.show_text(tr("Switch Tailscale on in its own window: click the Tailscale icon "
                                        "next to the clock and choose <b>Connect</b>."), small=out.strip()[:300])
                self.step1.set_buttons((tr("Check again"), self.check_tailscale))
                if core.IS_WINDOWS:
                    ts.launch_windows_app()
            elif "access denied" in low or "operator" in low:
                self.step1.set_state("error")
                self.step1.show_text(tr("Tailscale needs a one-time permission for Dictate. Open a terminal, "
                                        "paste this command and press Enter, then click <b>Check again</b>:"),
                                     small=out.strip()[:300], copy=ts.LINUX_OPERATOR_CMD)
                self.step1.set_buttons((tr("Check again"), self.check_tailscale))
            self.check_tailscale()
            return
        QTimer.singleShot(1000, self._watch_login)

    # --- step 2 -------------------------------------------------------------------
    def _step2_waits(self):
        if self._ensure_running:
            return
        self.step2.set_state("idle")
        self.step2.show_text(tr("Waits for step 1."))
        self.step2.set_buttons()
        self._phone_waiting()

    def ensure_access(self, quiet=False):
        if self._ensure_running:
            return
        self._ensure_running = True
        s2 = self.step2
        if not quiet:
            s2.set_state("busy")
            s2.set_buttons()
            s2.show_text(tr("Checking Tailscale …"))
        texts = {"tailscale": tr("Checking Tailscale …"), "server": tr("Starting the Dictate server …"),
                 "serve": tr("Sharing it in your Tailscale network …"), "selfcheck": tr("Checking the connection …"),
                 "net": tr("Starting the network …"), "connect": tr("Connecting to the network …")}
        step = lambda key: self._sig.done.emit(self._on_ensure_progress, texts.get(key, ""))  # noqa: E731
        self._quiet = quiet
        self._bg(lambda: self.access.ensure(step), self._on_ensure)

    def _on_ensure_progress(self, text):
        if self._ensure_running and text and not getattr(self, "_quiet", False):
            self.step2.show_text(text)

    def _on_ensure(self, r):
        self._ensure_running = False
        s2 = self.step2
        if isinstance(r, Exception):
            r = phone_link.Result(False, "server", str(r))
        if self.builtin and self._on_builtin_result(r):
            return
        if r.ok:
            self._enable_timer.stop()
            s2.set_state("ok")
            s2.show_text(tr("On. Your phone reaches Dictate at <b>{url}</b>. Phone access now starts "
                            "by itself whenever Dictate starts.", url=_esc(self.access.url)))
            s2.set_buttons((tr("Switch phone access off"), self.switch_off))
            self.on_access(r.port)
            self._show_phone()
            return
        if self._enable_timer.isActive() and r.code == "enable":
            self._enable_tries += 1
            if self._enable_tries < 60:
                return                         # still waiting for the browser; keep the text
            self._enable_timer.stop()
        again = (tr("Check again"), lambda: self.ensure_access())
        s2.set_state("error")
        self._phone_waiting(tr("Waits for step 2."))
        if r.code == "tailscale":
            self._status = None
            self._step2_waits()
            self.check_tailscale()
        elif r.code == "deps":
            s2.show_text(tr("Parts of Dictate are missing for this. Please install Dictate again."), small=r.detail)
            s2.set_buttons(again)
        elif r.code == "model":
            s2.show_text(tr("For the phone Dictate needs its speech recognition on this PC "
                            "(one-time download, about 640 MB)."))
            s2.set_buttons((tr("Download model"), self.download_model))
        elif r.code == "port":
            s2.show_text(tr("Another program already uses port {port}, so Dictate cannot start its server "
                            "there. Close that program or restart the PC, then click <b>Check again</b>.",
                            port=_esc(r.detail.split(":")[0])), small=r.detail)
            s2.set_buttons(again)
        elif r.code == "enable":
            s2.show_text(tr("Tailscale has to allow sharing in your network once. Click <b>Allow in "
                            "browser</b> and confirm it there; Dictate then continues by itself."))
            s2.set_buttons((tr("Allow in browser"), lambda: self._allow_in_browser(r.url)), again)
        elif r.code == "operator":
            s2.show_text(tr("Tailscale needs a one-time permission for Dictate. Open a terminal, paste this "
                            "command and press Enter, then click <b>Check again</b>:"),
                         small=r.detail, copy=ts.LINUX_OPERATOR_CMD)
            s2.set_buttons(again)
        elif r.code == "stopped":
            s2.show_text(tr("Tailscale is switched off or signed out."), small=r.detail)
            self._status = None
            self.check_tailscale()
        elif r.code == "selfcheck":
            s2.show_text(tr("The Dictate server runs, but it cannot be reached through Tailscale. Check that "
                            "Tailscale is connected, then click <b>Check again</b>."), small=r.detail)
            s2.set_buttons(again)
        elif r.code == "serve":
            s2.show_text(tr("Tailscale did not share the Dictate server."), small=r.detail)
            s2.set_buttons(again)
        else:
            s2.show_text(tr("The Dictate server did not start."), small=r.detail)
            s2.set_buttons(again)

    def _allow_in_browser(self, url):
        self._open_url(url)
        self._enable_tries = 0
        self._enable_timer.start()

    def download_model(self):
        s2 = self.step2
        s2.set_state("busy")
        s2.set_buttons()
        s2.show_text(tr("Downloading the speech recognition …"))
        import local_stt
        report = lambda msg: self._sig.done.emit(lambda m: s2.show_text(_esc(m)), msg)  # noqa: E731
        self._bg(lambda: local_stt.download_model(report), self._on_model)

    def _on_model(self, result):
        if isinstance(result, Exception):
            self.step2.set_state("error")
            self.step2.show_text(tr("The download failed. Check the internet connection and try again."),
                                 small=str(result))
            self.step2.set_buttons((tr("Try again"), self.download_model))
            return
        self.ensure_access()

    def switch_off(self):
        self.step2.set_state("busy")
        self.step2.set_buttons()
        self.step2.show_text(tr("Switching phone access off …"))
        self._bg(lambda: self.access.stop(unmap=True), self._on_switched_off)

    def _on_switched_off(self, _):
        self.on_access(None)
        self.step2.set_state("idle")
        self.step2.show_text(tr("Phone access is off. Phones cannot dictate through this PC until you "
                                "switch it on again."))
        self.step2.set_buttons((tr("Switch phone access on"), lambda: self.ensure_access()))
        self._phone_waiting(tr("Waits for step 2."))

    # --- step 3 -------------------------------------------------------------------
    def _build_phone_part(self):
        s3 = self.step3
        self.phone_part = QWidget()
        pv = QVBoxLayout(self.phone_part)
        pv.setContentsMargins(0, 0, 0, 0)
        pv.setSpacing(10)
        kind_row = QHBoxLayout()
        kind_row.addWidget(QLabel(tr("Device:")))
        self.kind_phone = QRadioButton(tr("Phone"))
        self.kind_pc = QRadioButton(tr("Computer"))
        self.kind_phone.setChecked(True)
        self._kind_group = QButtonGroup(self)
        for b in (self.kind_phone, self.kind_pc):
            self._kind_group.addButton(b)
            kind_row.addWidget(b)
        kind_row.addStretch()
        self.kind_pc.toggled.connect(self._switch_kind)
        pv.addLayout(kind_row)
        name_row = QHBoxLayout()
        self.name_label = QLabel(tr("Name of the phone:"))
        name_row.addWidget(self.name_label)
        self.name_edit = QLineEdit()
        self.name_edit.setMaxLength(40)
        self.name_edit.editingFinished.connect(self._rename)
        name_row.addWidget(self.name_edit, 1)
        pv.addLayout(name_row)
        self._build_owner_row(pv)

        self.phone_row = QWidget()
        row = QHBoxLayout(self.phone_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(16)
        self.qr = QLabel()
        self.qr.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self.qr.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        row.addWidget(self.qr, 0, Qt.AlignmentFlag.AlignTop)
        steps = QVBoxLayout()
        steps.setSpacing(10)
        self.instr = []
        for i in range(3):
            line = QHBoxLayout()
            num = QLabel(f"{i + 1}.")
            num.setStyleSheet("font-weight: 700;")
            num.setAlignment(Qt.AlignmentFlag.AlignTop)
            line.addWidget(num, 0, Qt.AlignmentFlag.AlignTop)
            lab = QLabel()
            lab.setWordWrap(True)
            lab.setTextFormat(Qt.TextFormat.RichText)
            lab.setOpenExternalLinks(True)
            lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
            line.addWidget(lab, 1)
            steps.addLayout(line)
            self.instr.append(lab)
        # A store code under the line that names the app: the phone's camera
        # opens the Play Store page. The first row follows line 1 (Tailscale
        # with the app, Brepper Dictate without it), the second line 2.
        self.play_row, self.play_qr, self.play_hint = self._play_code_row()
        self.app_row, self.app_qr, self.app_hint = self._play_code_row()
        steps.insertWidget(1, self.play_row)
        steps.insertWidget(3, self.app_row)
        steps.addStretch()
        row.addLayout(steps, 1)
        pv.addWidget(self.phone_row)

        # Another computer: the code as text to copy, and where to paste it.
        self.pc_box = QWidget()
        cv = QVBoxLayout(self.pc_box)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(8)
        self.pc_instr = []
        for i in range(3):
            line = QHBoxLayout()
            num = QLabel(f"{i + 1}.")
            num.setStyleSheet("font-weight: 700;")
            line.addWidget(num, 0, Qt.AlignmentFlag.AlignTop)
            lab = QLabel()
            lab.setWordWrap(True)
            lab.setTextFormat(Qt.TextFormat.RichText)
            lab.setOpenExternalLinks(True)
            lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
            line.addWidget(lab, 1)
            cv.addLayout(line)
            self.pc_instr.append(lab)
        self.pc_code = QPlainTextEdit()
        self.pc_code.setReadOnly(True)
        self.pc_code.setFixedHeight(76)
        self.pc_code.setToolTip(tr("Whoever has this code can use this PC's Dictate: send it only to yourself."))
        cv.addWidget(self.pc_code)
        copy_row = QHBoxLayout()
        self.pc_copy = _button(tr("Copy code"), self._copy_pc_code)
        copy_row.addWidget(self.pc_copy)
        self.pc_invite = _button(tr("Copy invitation"), self._copy_pc_invitation)
        self.pc_invite.setToolTip(tr("A message with the download link and the code, to send to the person "
                                     "(only to them: whoever has the code can use this PC's Dictate)."))
        copy_row.addWidget(self.pc_invite)
        copy_row.addStretch()
        cv.addLayout(copy_row)
        pv.addWidget(self.pc_box)
        self.pc_box.hide()

        wait_row = QHBoxLayout()
        self.wait_busy = QProgressBar()
        self.wait_busy.setRange(0, 0)
        self.wait_busy.setFixedWidth(60)
        self.wait_busy.setMaximumHeight(6)
        self.wait_busy.setTextVisible(False)
        wait_row.addWidget(self.wait_busy)
        self.wait_label = QLabel()
        self.wait_label.setTextFormat(Qt.TextFormat.PlainText)    # the name is the person's text
        self.wait_label.setStyleSheet(theme.heading_css(theme.TYPE["lead"], 700))
        wait_row.addWidget(self.wait_label, 1)
        pv.addLayout(wait_row)
        self.try_label = QLabel(tr("Try it: on the phone open any app, tap into a text field and tap the "
                                   "Dictate bubble. Speak, and the text appears in the field."))
        self.try_label.setWordWrap(True)
        pv.addWidget(self.try_label)
        another = QHBoxLayout()
        another.addStretch()
        self.another_btn = _button(tr("Connect another device"), self._another_phone)
        another.addWidget(self.another_btn)
        pv.addLayout(another)
        s3.body.insertWidget(1, self.phone_part)

    @staticmethod
    def _play_code_row():
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addSpacing(22)
        qr = QLabel()
        h.addWidget(qr)
        hint = QLabel()
        hint.setStyleSheet(theme.caption_css())
        h.addWidget(hint)
        h.addStretch()
        return row, qr, hint

    @staticmethod
    def _show_play_code(row, qr, hint, url, app):
        """Show the Play Store code of an app under its line, or hide the row
        while there is no link."""
        if not url:
            row.hide()
            return
        qr.setPixmap(qr_pixmap(url, 96))
        qr.setToolTip(url)
        hint.setText(tr("Scan this with the phone's camera\nto open {app} in the Play Store.", app=app))
        row.show()

    def _update_account_line(self):
        if self.builtin:
            self._update_builtin_lines()
            return
        self._show_play_code(self.play_row, self.play_qr, self.play_hint, ts.PLAY_STORE_URL, "Tailscale")
        self._show_play_code(self.app_row, self.app_qr, self.app_hint, phone_link.DICTATE_APP_URL, "Brepper Dictate")
        account = _esc((self._status.login_name or self._status.tailnet) if self._status else "") or "?"
        play = f"<a href='{ts.PLAY_STORE_URL}'>{tr('Play Store')}</a>"
        self.instr[0].setText(tr("Install the app <b>Tailscale</b> from the {play} and sign in with the "
                                 "<b>same account</b> as on this PC: <b>{account}</b>", play=play, account=account))
        if phone_link.DICTATE_APP_URL:
            app = f"<a href='{phone_link.DICTATE_APP_URL}'>{tr('Play Store')}</a>"
        else:
            app = "<i>" + tr("Link follows") + "</i>"
        self.instr[1].setText(tr("Install the <b>Brepper Dictate</b> app: {link}", link=app))
        self.instr[2].setText(tr("Open the Brepper Dictate app, tap <b>{scan}</b> and scan the code on the left.",
                                 scan=tr("Scan code")))

    def _update_builtin_lines(self):
        """Built-in mode: no Tailscale app on the phone, the code says which network."""
        self._show_play_code(self.play_row, self.play_qr, self.play_hint, phone_link.DICTATE_APP_URL, "Brepper Dictate")
        self.app_row.hide()
        if phone_link.DICTATE_APP_URL:
            app = f"<a href='{phone_link.DICTATE_APP_URL}'>{tr('Play Store')}</a>"
        else:
            app = "<i>" + tr("Link follows") + "</i>"
        self.instr[0].setText(tr("Install the <b>Brepper Dictate</b> app: {link}", link=app))
        self.instr[1].setText(tr("Open the Brepper Dictate app, tap <b>{scan}</b> and scan the code on the left.",
                                 scan=tr("Scan code")))
        if not self.access.control_url:
            st = self.access.net_snapshot()
            self.instr[2].setText(tr("The app opens the Tailscale sign-in once: sign in with the <b>same "
                                     "account</b> as this PC ({account}). The Tailscale app is not needed.",
                                     account=_esc(self._net_label(st))))
        elif self.access.cfg.get("net_phone_key"):
            self.instr[2].setText(tr("The phone joins your network by itself with the key in the code. "
                                     "The Tailscale app is not needed."))
        else:
            self.instr[2].setText(tr("The code has no key for the phone: the app shows a registration link, "
                                     "which you confirm on your Headscale server. Easier: leave the network and "
                                     "connect again with a key for the phone."))

    def _phone_waiting(self, text=None):
        self._used_timer.stop()
        self.step3.set_state("idle")
        self.step3.show_text(text or tr("Waits for step 2."))
        self.step3.text.show()
        self.phone_part.hide()

    def _kind_base(self):
        return tr("Computer") if self._kind == phone_link.PC_KIND else tr("Phone")

    def _switch_kind(self, pc):
        kind = phone_link.PC_KIND if pc else phone_link.PHONE_KIND
        if kind == self._kind:
            return
        self._kind = kind
        self.name_label.setText(tr("Name of the computer:") if pc else tr("Name of the phone:"))
        self.phone_row.setVisible(not pc)
        self.pc_box.setVisible(pc)
        if self.access.on:
            self._show_phone()

    def _update_pc_lines(self):
        link = "<a href='https://brepper.com/download/'>brepper.com/download</a>"
        self.pc_instr[0].setText(tr("Install <b>Brepper Dictate</b> on the other computer: {link}", link=link))
        self.pc_instr[1].setText(tr("Copy this code there and start Brepper: the first start finds it by "
                                    "itself (later: Settings → General → <b>Use a workstation</b>)."))
        if not self.builtin:
            account = _esc((self._status.login_name or self._status.tailnet) if self._status else "") or "?"
            self.pc_instr[2].setText(tr("The other computer needs the <b>Tailscale</b> app, signed in with the "
                                        "<b>same account</b> as this PC: <b>{account}</b>", account=account))
        elif not self.access.control_url:
            self.pc_instr[2].setText(tr("The other computer signs in to Tailscale once in the browser, with the "
                                        "<b>same account</b> as this PC. It does not need the Tailscale app."))
        else:
            self.pc_instr[2].setText(tr("The other computer joins your network by itself with the code. "
                                        "It does not need the Tailscale app."))

    def invitation(self) -> str:
        """The message for the person: where to get Brepper, the code, and
        what the other computer needs for this way of connecting."""
        lines = [tr("You can use Brepper Dictate with my PC:"), "",
                 tr("1. Install it: {url}", url="https://brepper.com/download/"),
                 tr("2. Copy this whole message and start Brepper. It finds the code by itself."), ""]
        if not self.builtin:
            account = (self._status.login_name or self._status.tailnet) if self._status else ""
            lines += [tr("You also need the Tailscale app (tailscale.com/download), signed in as: {account}",
                         account=account or "?"), ""]
        elif not self.access.control_url:
            lines += [tr("Brepper asks you once to sign in to Tailscale in the browser, with the same account "
                         "as my PC."), ""]
        lines.append(self.pc_code.toPlainText().strip())
        return "\n".join(lines)

    def _copy_pc_invitation(self):
        QGuiApplication.clipboard().setText(self.invitation())
        self.pc_invite.setText(tr("Copied"))
        QTimer.singleShot(1500, lambda: self.pc_invite.setText(tr("Copy invitation")))

    def _copy_pc_code(self):
        QGuiApplication.clipboard().setText(self.pc_code.toPlainText())
        self.pc_copy.setText(tr("Copied"))
        QTimer.singleShot(1500, lambda: self.pc_copy.setText(tr("Copy code")))

    # --- whose device: which bot it reaches (server/people.py) -------------------
    def _build_owner_row(self, pv):
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("Belongs to:")))
        self.owner_me = QRadioButton(tr("me"))
        self.owner_other = QRadioButton(tr("someone else"))
        self._owner_group = QButtonGroup(self)
        for b in (self.owner_me, self.owner_other):
            self._owner_group.addButton(b)
            row.addWidget(b)
        self.other_bot = QComboBox()
        row.addWidget(self.other_bot, 1)
        pv.addLayout(row)
        self.owner_hint = QLabel()
        self.owner_hint.setWordWrap(True)
        self.owner_hint.setStyleSheet(theme.caption_css())
        pv.addWidget(self.owner_hint)
        self.owner_me.toggled.connect(lambda on: on and self._owner_chosen())
        self.owner_other.toggled.connect(lambda on: on and self._owner_chosen())
        self.other_bot.activated.connect(lambda _: self._owner_chosen())
        self._owner_reset()

    def _device_name(self) -> str:
        return next((e.get("name", "") for e in self.access.store.entries() if e.get("token") == self._token), "")

    def _owner_reset(self):
        """A new device: nothing chosen, so it reaches no bot until it is."""
        self._owner_group.setExclusive(False)
        self.owner_me.setChecked(False)
        self.owner_other.setChecked(False)
        self._owner_group.setExclusive(True)
        self.other_bot.hide()
        self.owner_hint.setText(tr("Until you choose, this device gets no bot. \"Me\": your bot, which knows "
                                   "your memory, calendar and mail. \"Someone else\": their own Hermes profile "
                                   "or no bot."))

    def _fill_other_bots(self, name):
        import hermes_profiles
        self.other_bot.clear()
        names = hermes_profiles.profiles()
        for p in names:
            self.other_bot.addItem(tr("Hermes profile {name}", name=p), p)
        self.other_bot.addItem(tr("No bot"), "")
        pick = self.other_bot.findData(hermes_profiles.suggest(name, names))
        self.other_bot.setCurrentIndex(pick if pick >= 0 else self.other_bot.count() - 1)

    def _owner_chosen(self):
        import hermes_profiles
        name = self._device_name()
        if not name:
            return
        if self.owner_me.isChecked():
            self.other_bot.hide()
            entry = {"bot": people_store.BOT_WORKSTATION}
            self.owner_hint.setText(tr("{name} uses your bot.", name=name))
        else:
            if not self.other_bot.isVisible():
                self._fill_other_bots(name)
                self.other_bot.show()
            profile = self.other_bot.currentData()
            entry = (hermes_profiles.connection(profile, self.access.cfg.get("bot_url", "")) if profile else None) \
                or {"bot": people_store.BOT_NONE}
            self.owner_hint.setText(
                tr("{name} reaches only the Hermes profile {profile}.", name=name, profile=profile) if profile else
                tr("{name} gets no bot. A Hermes profile of their own: hermes profile create <name>, then "
                   "\"Bot…\" in the list below.", name=name))
        try:
            self.people.set(name, entry)
        except Exception as e:
            core.log.warning("person's bot: %s", e)
        self.refresh_list()

    def _show_phone(self):
        if self._kind == phone_link.PC_KIND:
            self._update_pc_lines()
        else:
            self._update_account_line()
        kind, base = self._kind, self._kind_base()
        self._bg(lambda: (kind, *self.access.pending_device(kind, base)), self._on_pending)

    def _on_pending(self, value):
        if isinstance(value, Exception):
            self.step3.set_state("error")
            self.step3.show_text(tr("Dictate could not make a code for the phone."), small=str(value))
            return
        kind, name, token = value
        if kind != self._kind:
            return                      # switched meanwhile; that switch asked again
        self._token = token
        self._connected_shown = False
        self.name_edit.setText(name)
        self._owner_reset()
        code = self.access.code_for(token, fresh=True)   # each code shown: a key nobody used
        if kind == phone_link.PC_KIND:
            self.pc_code.setPlainText(code)
        else:
            self.qr.setPixmap(qr_pixmap(code, 260))
            self.qr.setToolTip(tr("Setup code for {name}", name=name))
        self.step3.set_state("busy")
        self.step3.show_text("")
        self.step3.text.hide()
        self.phone_part.show()
        self.wait_busy.show()
        self.wait_label.setText(tr("Waiting for your computer …") if kind == phone_link.PC_KIND
                                else tr("Waiting for your phone …"))
        self.wait_label.setStyleSheet(theme.heading_css(theme.TYPE["lead"], 700))
        self.try_label.hide()
        self.another_btn.hide()
        self._used_timer.start()
        self.refresh_list()

    def _poll_used(self):
        if not self._token:
            return
        try:
            used = self.access.used(self._token)
        except Exception:
            return
        if used and not self._connected_shown:
            self._connected_shown = True
            self._used_timer.stop()
            self.step3.set_state("ok")
            self.wait_busy.hide()
            self.wait_label.setText(tr("{name} connected ✓", name=self.name_edit.text().strip() or self._kind_base()))
            self.wait_label.setStyleSheet(theme.heading_css(theme.TYPE["lead"], 700) + f" color: {GREEN};")
            self.try_label.setText(
                tr("Try it: on the other computer hold the hotkey and speak; it now uses this PC.")
                if self._kind == phone_link.PC_KIND else
                tr("Try it: on the phone open any app, tap into a text field and tap the "
                   "Dictate bubble. Speak, and the text appears in the field."))
            self.try_label.show()
            self.another_btn.show()
            self.refresh_list()

    def _rename(self):
        if not self._token:
            return
        wanted = self.name_edit.text().strip()
        if not wanted:
            self.refresh_list()
            return
        old = next((e.get("name", "") for e in self.access.store.entries() if e.get("token") == self._token), "")
        try:
            name = self.access.rename(self._token, wanted)
            if old and old != name:
                self.people.rename(old, name)    # the person's bot goes with the new name
            if self.owner_other.isChecked():
                self._fill_other_bots(name)       # "Anna Laptop" now points at anna's profile
                self._owner_chosen()
        except Exception as e:
            core.log.warning("rename failed: %s", e)
            return
        if name != wanted:
            self.name_edit.setText(name)
        self.qr.setToolTip(tr("Setup code for {name}", name=name))
        self.refresh_list()

    def _another_phone(self):
        kind, base = self._kind, self._kind_base()
        self._bg(lambda: (kind, *self.access.new_device(kind, base)), self._on_pending)

    # --- connected phones -------------------------------------------------------
    def _build_list(self, v):
        self.list_box = QFrame()
        self.list_box.setObjectName("step")
        lv = QVBoxLayout(self.list_box)
        lv.setContentsMargins(14, 10, 14, 10)
        t = QLabel(tr("Connected devices"))
        t.setStyleSheet(theme.heading_css(theme.TYPE["lead"], 700))
        lv.addWidget(t)
        self.list_rows = QVBoxLayout()
        self.list_rows.setSpacing(4)
        lv.addLayout(self.list_rows)
        self.usage_total = QLabel()
        self.usage_total.setStyleSheet(theme.caption_css())
        self.usage_total.setWordWrap(True)
        lv.addWidget(self.usage_total)
        self.per_person_box = QCheckBox(tr("Count usage per person"))
        self.per_person_box.setChecked(usage_mod.per_person(self.access.cfg))
        self.per_person_box.setToolTip(tr(
            "This PC always counts how many dictations, minutes and words come in, never their text. "
            "Switched off, it keeps only totals over all people and no names. In a company, numbers per "
            "person can count as suited to monitoring employees (Germany: § 87 (1) no. 6 BetrVG, works "
            "council); this is a hint, not legal advice."))
        self.per_person_box.toggled.connect(self._per_person_toggled)
        lv.addWidget(self.per_person_box)
        v.addWidget(self.list_box)

    def _per_person_toggled(self, on):
        self.access.cfg["usage_per_person"] = bool(on)
        if not on:
            try:
                usage_mod.Usage().totals_only()      # the names leave the file at once
            except Exception:
                core.log.exception("usage file")
        self._save_cfg()
        self.refresh_list()

    def _usage_line(self, u7, u30) -> str:
        """Numbers only: dictations and minutes of 7 and 30 days, words of 30."""
        u7 = u7 or {"dictations": 0, "seconds": 0}
        u30 = u30 or {"dictations": 0, "seconds": 0, "words": 0}
        return tr("Last 7 days: {d7} dictations, {m7} min · last 30 days: {d30} dictations, {m30} min, "
                  "{w30} words", d7=u7["dictations"], m7=round(u7["seconds"] / 60), d30=u30["dictations"],
                  m30=round(u30["seconds"] / 60), w30=u30["words"])

    def _store_row(self, entry, label=""):
        """Keep this device's dictations here: off or ask, and what its person said."""
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(16, 0, 0, 0)
        text = QLabel(label + tr("Keep dictations on this PC:"))
        text.setStyleSheet(theme.caption_css())
        h.addWidget(text)
        box = QComboBox()
        box.addItem(tr("Off"), tokens_mod.STORE_OFF)
        box.addItem(tr("Ask"), tokens_mod.STORE_ASK)
        box.setCurrentIndex(box.findData(entry.get("store_dictations") or tokens_mod.STORE_OFF))
        box.setToolTip(tr("Ask: the device asks its person. Only with their yes does this PC keep their "
                          "dictations in its history. Without it, it only counts how much they dictate."))
        box.currentIndexChanged.connect(
            lambda _=0, t=entry["token"], b=box: self._set_store(t, b.currentData()))
        h.addWidget(box)
        status = QLabel(store_status_text(tokens_mod.store_status(entry)))
        status.setStyleSheet(theme.caption_css())
        h.addWidget(status, 1)
        return row

    def _set_store(self, token, value):
        try:
            self.access.store.set_store_dictations(token, value)
        except Exception as e:
            QMessageBox.warning(self, tr("Keep dictations on this PC:"), str(e))
        QTimer.singleShot(0, self.refresh_list)

    def refresh_list(self):
        while self.list_rows.count():
            item = self.list_rows.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        try:
            phones = self.access.phones()
        except Exception as e:
            phones = []
            core.log.warning("token list: %s", e)
        per_person = usage_mod.per_person(self.access.cfg)
        try:
            use = usage_mod.Usage()
            u7, u30 = use.summary(7), use.summary(30)
        except Exception as e:
            u7, u30 = {}, {}
            core.log.warning("usage: %s", e)
        everybody = {k: sum(u.get(k, 0) for u in u30.values()) for k in ("dictations", "seconds", "words")}
        everybody7 = {k: sum(u.get(k, 0) for u in u7.values()) for k in ("dictations", "seconds")}
        self.usage_total.setText(tr("All devices together. ") + self._usage_line(everybody7, everybody))
        self.usage_total.setVisible(bool(phones))
        if not phones:
            empty = QLabel(tr("No devices yet."))
            empty.setStyleSheet(theme.caption_css())
            self.list_rows.addWidget(empty)
            return
        try:
            entries = self.access.store.entries()
        except Exception:
            entries = []
        for p in phones:
            person = QWidget()
            pv = QVBoxLayout(person)
            pv.setContentsMargins(0, 0, 0, 0)
            pv.setSpacing(2)
            row = QWidget()
            pv.addWidget(row)
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            name = QLabel(f"<b>{_esc(p['name'])}</b>")
            h.addWidget(name)
            if p.get("kind") == phone_link.PC_KIND:
                kind = QLabel(tr("Computer"))
                kind.setStyleSheet(theme.caption_css())
                h.addWidget(kind)
            if p["used"]:
                state = tr("connected, last active {when}", when=_fmt_time(p["used"]))
            else:
                state = tr("not connected yet")
            st = QLabel(state)
            st.setStyleSheet(theme.caption_css())
            h.addWidget(st, 1)
            bot = QLabel(person_bot.summary(self.people.get(p["name"])))
            bot.setStyleSheet(theme.caption_css())
            h.addWidget(bot)
            h.addWidget(_button(tr("Bot…"), lambda _=False, n=p["name"]: self._person_bot(n)))
            rm = _button(tr("Remove"), lambda _=False, n=p["name"]: self._remove(n))
            h.addWidget(rm)
            if per_person:
                numbers = QLabel(self._usage_line(u7.get(p["name"]), u30.get(p["name"])))
                numbers.setStyleSheet(theme.caption_css())
                numbers.setContentsMargins(16, 0, 0, 0)
                pv.addWidget(numbers)
            mine = sorted((e for e in entries if e.get("name") == p["name"]), key=lambda e: e.get("created", ""))
            for e in mine:
                label = tr("Device from {when}: ", when=_fmt_time(e.get("created", ""))) if len(mine) > 1 else ""
                pv.addWidget(self._store_row(e, label))
            self.list_rows.addWidget(person)

    def _person_bot(self, name):
        """Which bot answers this person (server/people.py)."""
        person_bot.PersonBotDialog(name, self.access.cfg, self.people, self).exec()
        self.refresh_list()

    def _remove(self, name):
        answer = QMessageBox.question(
            self, tr("Remove device"),
            tr("Remove \"{name}\"? It can no longer dictate through this PC.", name=name))
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.access.remove(name)
            self.people.remove(name)
        except Exception as e:
            QMessageBox.warning(self, tr("Remove device"), str(e))
        gone = bool(self._token) and not any(e.get("token") == self._token for e in self.access.store.entries())
        self.refresh_list()
        if gone and self.access.on:
            self._show_phone()          # the code on screen was that phone's: make a new one


def store_status_text(status: str) -> str:
    """The device list's word for server.tokens.store_status()."""
    return {tokens_mod.STATUS_ASKED: tr("Asked"), tokens_mod.STATUS_ALLOWED: tr("Allowed"),
            tokens_mod.STATUS_REFUSED: tr("Declined")}.get(status, tr("Off"))


def _esc(text) -> str:
    import html
    return html.escape(str(text or ""))


def _signup_problem(e):
    """(text, small) for a failed sign-up without an account."""
    if isinstance(e, net_helper.RegistrationError):
        if e.status == 429:
            return tr("Too many sign-ups from this internet connection. Please try again in an hour."), str(e)
        if e.status in (404, 405):
            return tr("This server has no sign-up without a key. Enter the key for this PC."), str(e)
        if e.status == 503:
            return tr("This network is full at the moment."), str(e)
        return tr("The server refused the sign-up."), str(e)
    if isinstance(e, ValueError):
        return tr("That does not work yet: {why}", why=_esc(str(e))), ""
    return tr("The server cannot be reached. Check the internet connection and try again."), str(e)
