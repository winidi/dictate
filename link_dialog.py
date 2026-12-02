"""The "Use a workstation" window on a PC that uses another one: paste the
code from the workstation's "Connect devices", connect, and choose what
goes there (speech recognition, written text, bot). device_link.py does
the work; this window runs it in worker threads and shows each step.
"""
import threading

from PyQt6.QtCore import QObject, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QGuiApplication
from PyQt6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit,
                             QVBoxLayout)

import core
import device_link
import theme
from i18n import tr
from phone_dialog import StepBox, _button, _esc


class _Signals(QObject):
    done = pyqtSignal(object, object)     # callback, value (an Exception on failure)


def problem(e) -> tuple:
    """(sentence, small print) for a LinkError or anything else."""
    if not isinstance(e, device_link.LinkError):
        return tr("Something went wrong."), str(e)
    text = {
        "badcode": tr("That is not a code from \"Connect devices\". Copy the whole code, it starts with "
                      "dictate://"),
        "helper": tr("Dictate's network part is missing in this installation. Install Brepper Dictate again."),
        "net": tr("This computer could not join the workstation's network."),
        "pin": tr("Something answered in the workstation's place, so nothing was sent. Make a new code on the "
                  "workstation."),
        "unreachable": tr("The workstation does not answer. Is it on, with \"Connect devices\" switched on?"),
        "token": tr("The workstation does not know this code (removed there?). Make a new one."),
        "old": tr("The workstation runs an older Dictate. Update it there first."),
        "login": tr("Sign in once in the browser, with the same account as the workstation."),
    }.get(e.code, tr("Something went wrong."))
    return text, e.detail


class LinkDialog(QDialog):
    """Returns the settings to apply in .updates after Accepted."""

    def __init__(self, cfg, link: device_link.Link, parent=None, code=""):
        super().__init__(parent)
        self.cfg = cfg
        self.link = link
        self.updates = {}
        self.code = device_link.saved_code(cfg)
        self.offer = None
        self._closed = False
        self._sig = _Signals()
        self._sig.done.connect(lambda fn, value: None if self._closed else fn(value))
        self.setWindowTitle(tr("Use a workstation"))
        self.setMinimumWidth(620)

        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 14)
        v.setSpacing(12)
        head = QLabel(tr("Use a workstation"))
        head.setStyleSheet(theme.heading_css(theme.TYPE["title"]))
        v.addWidget(head)
        intro = QLabel(tr("A workstation is a PC with Dictate that is always on. This computer can use its "
                          "speech recognition, its written text and its bot, so it needs no models of its own."))
        intro.setWordWrap(True)
        v.addWidget(intro)

        self.step1 = StepBox(1, tr("Code from the workstation"))
        self.code_edit = QPlainTextEdit()
        self.code_edit.setPlaceholderText(tr("On the workstation: Connect devices → Computer → Copy code. "
                                             "Paste it here."))
        self.code_edit.setFixedHeight(76)
        self.step1.body.insertWidget(1, self.code_edit)
        v.addWidget(self.step1)

        self.step2 = StepBox(2, tr("What this computer uses"), bar=False)
        self.use_stt = QCheckBox(tr("Speech recognition on the workstation"))
        self.use_polish = QCheckBox(tr("Written text with the workstation's language model"))
        self.use_bot = QCheckBox(tr("\"Ask your bot\" with the workstation's bot"))
        for i, box in enumerate((self.use_stt, self.use_polish, self.use_bot)):
            self.step2.body.insertWidget(1 + i, box)
        v.addWidget(self.step2)

        bottom = QHBoxLayout()
        self.unlink_btn = _button(tr("Stop using it"), self._unlink)
        bottom.addWidget(self.unlink_btn)
        bottom.addStretch()
        bottom.addWidget(_button(tr("Cancel"), self.reject))
        self.apply_btn = _button(tr("Apply"), self._apply)
        self.apply_btn.setDefault(True)
        bottom.addWidget(self.apply_btn)
        v.addLayout(bottom)

        linked = self.code is not None
        self.unlink_btn.setVisible(linked)
        if code:                          # pasted in Settings: connect with it right away
            self.unlink_btn.setVisible(False)
            self.code_edit.setPlainText(code)
            self._connect()
        elif linked:
            link = cfg.get("link") or {}
            self.use_stt.setChecked(bool(link.get("stt")))
            self.use_polish.setChecked(bool(link.get("polish")))
            self.use_bot.setChecked(bool(link.get("bot")))
            self.code_edit.hide()
            self._connect_saved()
        else:
            self._ask_code()

    # --- step 1 -------------------------------------------------------------------
    def _bg(self, fn, then):
        def work():
            try:
                value = fn()
            except Exception as e:
                value = e
            self._sig.done.emit(then, value)
        threading.Thread(target=work, daemon=True).start()

    def _ask_code(self, text=None, small=""):
        s = self.step1
        s.set_state("idle" if text is None else "error")
        s.show_text(text or tr("Paste the code the workstation shows for a computer."), small=small)
        self.code_edit.show()
        s.set_buttons((tr("Paste"), self._paste), (tr("Connect"), self._connect))
        self._step2_off()

    def _paste(self):
        self.code_edit.setPlainText(QGuiApplication.clipboard().text().strip())
        self._connect()

    def _connect(self):
        try:
            code = device_link.parse_code(self.code_edit.toPlainText())
        except device_link.LinkError as e:
            self._ask_code(*problem(e))
            return
        self.code = code
        self._start(code, 0)

    def _connect_saved(self):
        link = self.cfg.get("link") or {}
        self._start(self.code, int(link.get("local_port") or 0))

    def _start(self, code, port):
        s = self.step1
        s.set_state("busy")
        s.set_buttons()
        s.show_text(tr("Connecting to {name} …", name=_esc(code.name or tr("the workstation"))))
        self._step2_off()

        def work():
            if self.link.base and self.link.helper is not None and self.link.helper.alive \
                    and device_link.saved_code(self.cfg) == code:
                base = self.link.base             # already connected since Dictate started
            else:
                base = self.link.start(code, port)
            return base, self.link.check(code.token)
        self._bg(work, self._on_connected)

    def _on_connected(self, value):
        if isinstance(value, device_link.LinkError) and value.code == "login":
            s = self.step1
            s.set_state("busy")
            s.show_text(problem(value)[0])
            s.set_buttons((tr("Sign in"), lambda: QDesktopServices.openUrl(QUrl(value.url))))
            QDesktopServices.openUrl(QUrl(value.url))
            self._bg(lambda: (self.link.wait_login(180), self.link.check(self.code.token)), self._on_connected)
            return
        if isinstance(value, Exception):
            core.log.warning("workstation link: %s", value)
            self._ask_code(*problem(value))
            return
        base, offer = value
        self.base, self.offer = base, offer
        s = self.step1
        s.set_state("ok")
        s.set_buttons()
        self.code_edit.hide()
        s.show_text(tr("Connected with <b>{name}</b>. There this computer is called \"{who}\".",
                       name=_esc(self.code.name or tr("the workstation")), who=_esc(offer.who)))
        self._step2_on(offer)

    # --- step 2 -------------------------------------------------------------------
    def _step2_off(self):
        self.step2.set_state("idle")
        self.step2.show_text(tr("Waits for step 1."))
        for box in (self.use_stt, self.use_polish, self.use_bot):
            box.setEnabled(False)
        self.apply_btn.setEnabled(False)

    def _step2_on(self, offer):
        fresh = not (self.cfg.get("link") or {})
        self.step2.set_state("ok")
        notes = []
        self.use_stt.setEnabled(True)
        self.use_polish.setEnabled(offer.polish)
        self.use_bot.setEnabled(offer.bot)
        if fresh:                         # out of the box: everything the workstation has
            self.use_stt.setChecked(True)
            self.use_polish.setChecked(offer.polish)
            self.use_bot.setChecked(offer.bot)
        if not offer.polish:
            self.use_polish.setChecked(False)
            notes.append(tr("Written text is switched off on the workstation."))
        if not offer.bot:
            self.use_bot.setChecked(False)
            notes.append(tr("The workstation gives this computer no bot (there: Connect devices, \"Bot…\")."))
        self.step2.show_text(tr("Ticked parts run on the workstation; the others on this computer.")
                             + ("<br>" + " ".join(_esc(n) for n in notes) if notes else ""))
        self.apply_btn.setEnabled(True)

    def _apply(self):
        switches = {"stt": self.use_stt.isChecked(), "polish": self.use_polish.isChecked(),
                    "bot": self.use_bot.isChecked()}
        port = int(self.base.rsplit(":", 1)[1]) if self.code.kind == device_link.KIND_NET else 0
        self.updates = device_link.presets(self.base, self.code.token, cfg=self.cfg, **switches)
        self.updates["link"] = device_link.remember(self.code, self.base, port, switches)
        self.accept()

    def _unlink(self):
        answer = QMessageBox.question(self, tr("Stop using it"), tr(
            "Stop using the workstation? Speech recognition, written text and the bot go back to this "
            "computer's own settings."))
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.updates = device_link.unlink(self.cfg)
        self.updates["_forget"] = True
        self.accept()

    def done(self, r):
        self._closed = True
        super().done(r)
