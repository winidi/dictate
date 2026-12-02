"""Change a prepared email by hand: the "Edit" of an email card.

The window shows the draft the bot prepared (cards.py, email_ready with
"body"): sender, recipient, subject and the whole text, all changeable.
"Apply" does not send anything and does not talk to the mail server itself:
request() turns the changed draft into words for the bot, which prepares
the email again with exactly them (Yorik: prepare_email). Its new card
then has the Send button.
"""
from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QPlainTextEdit,
                             QVBoxLayout)

import cards
import theme
from i18n import tr


def accounts_of(card) -> list:
    """The sender addresses to choose from: the card's accounts, else its sender."""
    found = [str(a.get("email")) for a in card.get("accounts") or [] if isinstance(a, dict) and a.get("email")]
    if card.get("from") and card["from"] not in found:
        found.insert(0, str(card["from"]))
    return found


def request(values: dict, attachments=()) -> str:
    """What the bot is told to prepare: the user's own words, unchanged."""
    lines = [tr("Prepare the email again with exactly this, word for word, without rewording anything; "
                "do not send it yet.")]
    if values.get("from"):
        lines.append(tr("From:") + " " + values["from"])
    lines += [tr("To:") + " " + values.get("to", ""), tr("Subject:") + " " + values.get("subject", "")]
    if attachments:
        lines.append(tr("Keep the attachments: {files}", files=", ".join(attachments)))
    lines += [tr("Text:"), values.get("body", "")]
    return "\n".join(lines)


class EmailEditDialog(QDialog):
    def __init__(self, card: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Edit email"))
        self.setMinimumSize(560, 460)
        v = QVBoxLayout(self)
        form = QFormLayout()
        self.sender = QComboBox()
        self.sender.setEditable(False)
        senders = accounts_of(card)
        self.sender.addItems(senders)
        if card.get("from") in senders:
            self.sender.setCurrentText(card["from"])
        if len(senders) > 1:
            form.addRow(tr("From:"), self.sender)
        elif senders:
            form.addRow(tr("From:"), QLabel(senders[0]))
        self.to = QLineEdit(str(card.get("to") or ""))
        self.subject = QLineEdit(str(card.get("subject") or ""))
        form.addRow(tr("To:"), self.to)
        form.addRow(tr("Subject:"), self.subject)
        v.addLayout(form)
        self.body = QPlainTextEdit(str(card.get("body") or ""))
        v.addWidget(self.body, 1)
        self.attachments = cards.attachments_of(card)
        if self.attachments:
            note = QLabel(tr("Attachment:") + " " + ", ".join(self.attachments))
            note.setStyleSheet(theme.note_css())
            v.addWidget(note)
        buttons = QDialogButtonBox()
        buttons.addButton(tr("Cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        apply = buttons.addButton(tr("Apply"), QDialogButtonBox.ButtonRole.AcceptRole)
        apply.setDefault(True)
        apply.setToolTip(tr("The bot prepares the email again with your changes. Nothing is sent yet."))
        buttons.accepted.connect(self._apply)
        buttons.rejected.connect(self.reject)
        v.addWidget(buttons)
        self.body.setFocus()

    def _apply(self):
        if "@" not in self.to.text():
            self.to.setStyleSheet(f"border: 1px solid {theme.ERROR};")
            self.to.setFocus()
            return
        self.accept()

    def values(self) -> dict:
        return {"from": self.sender.currentText() if self.sender.count() else "",
                "to": self.to.text().strip(), "subject": self.subject.text().strip(),
                "body": self.body.toPlainText().rstrip()}

    def request(self) -> str:
        return request(self.values(), self.attachments)
