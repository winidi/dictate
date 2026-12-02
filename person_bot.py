"""The window behind "Bot…" in the list of connected devices: which bot
answers this person's "Ask your bot" (server/people.py). The workstation's
own, a Hermes profile on this workstation (hermes_profiles.py), any other
OpenAI-compatible connection, or none.

A Hermes profile that may reach the whole computer (terminal, files …) is
refused here: it would read the owner's files. The window offers to lock it,
and makes new profiles locked.
"""
import re
import threading

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import (QApplication, QButtonGroup, QComboBox, QDialog, QFormLayout, QHBoxLayout,
                             QInputDialog, QLabel, QLineEdit, QRadioButton, QVBoxLayout, QWidget)

import hermes_profiles
import theme
from i18n import tr
from server import people as people_mod

CHOICE_WORKSTATION, CHOICE_HERMES, CHOICE_OWN, CHOICE_NONE = range(4)


def summary(entry: dict) -> str:
    """One line for the device list: who answers this person."""
    bot = (entry or {}).get("bot", people_mod.BOT_NONE)
    if bot == people_mod.BOT_NONE:
        return tr("no bot")
    if bot == people_mod.BOT_OWN:
        profile = hermes_profiles.profile_of(entry)
        return tr("bot: Hermes profile {name}", name=profile) if profile else tr("bot: own connection")
    return tr("bot: yours (the workstation's)")


class _Signals(QObject):
    tested = pyqtSignal(str, bool)


def test_connection(url: str, key: str, timeout: float = 8.0) -> tuple:
    """(ok, text) for GET <url>/models with key."""
    import requests
    s = requests.Session()
    s.trust_env = False
    try:
        r = s.get(url.rstrip("/") + "/models", headers={"Authorization": f"Bearer {key}"} if key else {},
                  timeout=timeout)
    except requests.RequestException as e:
        return False, tr("Not reachable: {err}", err=str(e)[:160])
    if r.status_code in (401, 403):
        return False, tr("The key is not accepted.")
    if r.status_code >= 400:
        return False, tr("The server answered HTTP {code}.", code=r.status_code)
    return True, tr("Connected.")


class PersonBotDialog(QDialog):
    def __init__(self, name: str, cfg, store: people_mod.PeopleStore, parent=None, hermes_home=None):
        super().__init__(parent)
        self.name, self.cfg, self.store = name, cfg, store
        self.home = hermes_home or hermes_profiles.HERMES_HOME
        self.setWindowTitle(tr("Bot for {name}", name=name))
        self.setMinimumWidth(560)
        self._sig = _Signals()
        self._sig.tested.connect(self._on_tested)
        self._closed = False

        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 14)
        v.setSpacing(10)
        head = QLabel(tr("Bot for {name}", name=name))
        head.setStyleSheet(theme.heading_css(theme.TYPE["title"]))
        v.addWidget(head)
        intro = QLabel(tr("Who answers when {name} uses \"Ask your bot\" on their devices. The keys stay on "
                          "this workstation.", name=name))
        intro.setWordWrap(True)
        v.addWidget(intro)

        self.group = QButtonGroup(self)
        own_bot = (cfg.get("bot_url") or "").strip()
        self.r_workstation = QRadioButton(tr("Yours: this workstation's bot") + (
            "" if own_bot else " " + tr("(none set up)")))
        self.r_hermes = QRadioButton(tr("A Hermes profile on this workstation"))
        self.r_own = QRadioButton(tr("Another connection (OpenAI-compatible)"))
        self.r_none = QRadioButton(tr("No bot"))
        for i, r in enumerate((self.r_workstation, self.r_hermes, self.r_own, self.r_none)):
            self.group.addButton(r, i)

        v.addWidget(self.r_workstation)
        note = QLabel(tr("Only for your own devices: this bot knows you, your memory, calendar and mail."))
        note.setWordWrap(True)
        note.setStyleSheet(theme.caption_css() + f" margin-left: {theme.SPACE['xl']}px;")
        v.addWidget(note)

        from phone_dialog import _button
        v.addWidget(self.r_hermes)
        self.profile = QComboBox()
        names = hermes_profiles.profiles(self.home)
        for p in names:
            self.profile.addItem(p, p)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.profile, 1)
        self.new_btn = _button(tr("New profile …"), self._new_profile)
        self.new_btn.setToolTip(tr("A new Hermes profile for {name}: its own key, memory and sessions, your "
                                   "model, and only tools that stay inside it.", name=name))
        h.addWidget(self.new_btn)
        self.hermes_box = self._indent(row)
        v.addWidget(self.hermes_box)
        self.none_note = None
        if not names:
            self.r_hermes.setEnabled(bool(hermes_profiles.program()))
            self.none_note = QLabel(tr("No Hermes profile with its own key yet: make one with New profile …")
                                    if hermes_profiles.program() else
                                    tr("No Hermes profile with its own key found (hermes profile create <name>)."))
            self.none_note.setWordWrap(True)
            self.none_note.setStyleSheet(theme.caption_css() + f" margin-left: {theme.SPACE['xl']}px;")
            v.addWidget(self.none_note)

        v.addWidget(self.r_own)
        form = QFormLayout()
        self.url = QLineEdit()
        self.url.setPlaceholderText("http://127.0.0.1:8642/v1")
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.model = QLineEdit()
        self.model.setPlaceholderText(tr("empty = the server's default"))
        form.addRow(tr("Address:"), self.url)
        form.addRow(tr("Key:"), self.key)
        form.addRow(tr("Model:"), self.model)
        own_w = QWidget()
        own_w.setLayout(form)
        self.own_box = self._indent(own_w)
        v.addWidget(self.own_box)

        v.addWidget(self.r_none)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        v.addWidget(self.status)

        self.lock_btn = _button(tr("Lock this profile"), self._lock)
        self.lock_btn.hide()
        v.addWidget(self.lock_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self._to_lock = ""

        bottom = QHBoxLayout()
        self.test_btn = _button(tr("Test"), self._test)
        bottom.addWidget(self.test_btn)
        bottom.addStretch()
        bottom.addWidget(_button(tr("Cancel"), self.reject))
        save = _button(tr("Save"), self._save)
        save.setDefault(True)
        bottom.addWidget(save)
        v.addLayout(bottom)

        self.group.idToggled.connect(lambda *_: self._sync())
        self._load(store.get(name), names)
        self._sync()

    @staticmethod
    def _indent(w):
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(24, 0, 0, 0)
        h.addWidget(w)
        return box

    def _load(self, entry, names):
        bot = entry.get("bot")
        profile = hermes_profiles.profile_of(entry) if bot == people_mod.BOT_OWN else ""
        if bot == people_mod.BOT_WORKSTATION:
            self.r_workstation.setChecked(True)
        elif profile and profile in names:
            self.r_hermes.setChecked(True)
            self.profile.setCurrentIndex(self.profile.findData(profile))
        elif bot == people_mod.BOT_OWN:
            self.r_own.setChecked(True)
            self.url.setText(entry.get("url", ""))
            self.key.setText(entry.get("key", ""))
            self.model.setText(entry.get("model", ""))
        else:
            self.r_none.setChecked(True)            # nothing chosen yet: no bot
        if self.r_hermes.isEnabled() and not profile:
            # A person whose name names a profile ("Anna Laptop" -> anna): offer that one.
            i = self.profile.findData(hermes_profiles.suggest(self.name, names))
            if i >= 0:
                self.profile.setCurrentIndex(i)

    def _sync(self):
        choice = self.group.checkedId()
        self.hermes_box.setEnabled(choice == CHOICE_HERMES)
        self.own_box.setEnabled(choice == CHOICE_OWN)
        self.test_btn.setEnabled(choice in (CHOICE_HERMES, CHOICE_OWN))
        self.status.setText("")
        self.lock_btn.hide()

    def entry(self) -> dict:
        """What the chosen option stores (raises ValueError when incomplete)."""
        choice = self.group.checkedId()
        if choice == CHOICE_NONE:
            return {"bot": people_mod.BOT_NONE}
        if choice == CHOICE_HERMES:
            e = hermes_profiles.connection(self.profile.currentData() or "", self.cfg.get("bot_url", ""),
                                           self.home)
            if e is None:
                raise ValueError(tr("That Hermes profile has no API key."))
            return e
        if choice == CHOICE_OWN:
            if not self.url.text().strip():
                raise ValueError(tr("Enter the address of the connection."))
            return {"bot": people_mod.BOT_OWN, "url": self.url.text().strip(), "key": self.key.text().strip(),
                    "model": self.model.text().strip()}
        return {"bot": people_mod.BOT_WORKSTATION}

    def _test(self):
        try:
            e = self.entry()
        except ValueError as err:
            self._on_tested(str(err), False)
            return
        self.status.setText(tr("Testing …"))

        def work():
            ok, text = test_connection(e["url"], e["key"])
            self._sig.tested.emit(text, ok)
        threading.Thread(target=work, daemon=True).start()

    def _on_tested(self, text, ok):
        if self._closed:
            return
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {theme.OK if ok else theme.WARN};")

    def _save(self):
        try:
            entry = self.entry()
            if not self._contained(entry):
                return
            self.store.set(self.name, entry)
        except ValueError as err:
            self._on_tested(str(err), False)
            return
        self.accept()

    def _contained(self, entry) -> bool:
        """False (and says why) when the entry is a Hermes profile on this
        workstation that may reach beyond itself, or cannot be checked."""
        profile = hermes_profiles.profile_of(entry) if entry.get("bot") == people_mod.BOT_OWN else ""
        if not profile or not hermes_profiles.is_local(entry.get("url", "")):
            return True
        try:
            wide = hermes_profiles.wide_tools(profile, self.home)
        except hermes_profiles.HermesError as err:
            self._on_tested(tr("Brepper cannot check what the profile {profile} may do: {err}",
                               profile=profile, err=str(err)), False)
            return False
        if not wide:
            return True
        tools = tr("every tool") if wide == ["all"] else ", ".join(wide)
        self._on_tested(tr("Through Brepper the profile {profile} may reach this whole computer ({tools}): "
                           "your files and keys too. Lock it first, so it keeps to its own things.",
                           profile=profile, tools=tools), False)
        self._to_lock = profile
        self.lock_btn.show()
        return False

    def _lock(self):
        try:
            hermes_profiles.lock(self._to_lock, self.home)
        except hermes_profiles.HermesError as err:
            self._on_tested(str(err), False)
            return
        self.lock_btn.hide()
        self._on_tested(tr("Locked: through Brepper {profile} now has only web search, its own memory, "
                           "sessions, skills and to-do list, and its own MCP servers.", profile=self._to_lock),
                        True)

    def _new_profile(self):
        guess = re.sub(r"[^a-z0-9_-]", "", (self.name.split() or [""])[0].lower())
        name, ok = QInputDialog.getText(self, tr("New Hermes profile"),
                                        tr("Name of the profile (lowercase letters and digits):"), text=guess)
        name = (name or "").strip().lower()
        if not ok or not name:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            hermes_profiles.create(name, self.home)
        except hermes_profiles.HermesError as err:
            self._on_tested(str(err), False)
            return
        finally:
            QApplication.restoreOverrideCursor()
        if self.profile.findData(name) < 0:
            self.profile.addItem(name, name)
        self.profile.setCurrentIndex(self.profile.findData(name))
        self.r_hermes.setEnabled(True)
        self.r_hermes.setChecked(True)
        if self.none_note is not None:
            self.none_note.hide()
        self._on_tested(tr("Profile {profile} is made: its own key, your model, only its own things. Restart "
                           "Hermes once (hermes gateway restart) so that it answers for it.", profile=name), True)

    def done(self, r):
        self._closed = True
        super().done(r)
