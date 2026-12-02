"""Whether this PC lets the workstation keep its dictations (C3).

A workstation may ask to keep a device's dictations in its own history
(server/app.py, "store_dictations"). It says so in every transcription
answer (X-Brepper-Store: off|ask). When that changes from what this PC
knew, it reads /api/privacy and, for a new request, asks the person in a
dialog; the answer goes back with POST /api/privacy, and only while it is
yes does a dictation carry store=1. No answer counts as no.

What this PC knows lives in cfg["server_store"], per workstation (its
address and a hash of the token, so a newly linked workstation starts at
no):

    {"http://ws:8000#3f2a...": {"store": "ask", "consent": true}}

No Qt in here except the dialog, which is imported when it is shown.
"""
import hashlib
import threading
from urllib.parse import urlparse

import core
from i18n import tr

OFF, ASK = "off", "ask"
ASKED, STOPPED = "asked", "stopped"        # what changed()
HEADER = "X-Brepper-Store"

_lock = threading.Lock()
_pending = set()          # workstations whose question is on screen
listener = None           # listener(kind, cfg, privacy): set by the desktop app


def base_url(cfg) -> str:
    return (cfg.get("server_url") or core.DEFAULT_CONFIG["server_url"]).strip().rstrip("/")


def server_key(cfg) -> str:
    token = (cfg.get("server_token") or "").encode("utf-8")
    return f"{base_url(cfg)}#{hashlib.sha256(token).hexdigest()[:12]}"


def known(cfg) -> dict:
    """{"store": "off"|"ask", "consent": bool (only once answered)} for the workstation in use."""
    v = (cfg.get("server_store") or {}).get(server_key(cfg))
    return dict(v) if isinstance(v, dict) else {}


def wants_store(cfg) -> bool:
    """True while the workstation asks and the person said yes: send store=1."""
    k = known(cfg)
    return k.get("store") == ASK and k.get("consent") is True


def remember(cfg, store: str, consent=None) -> None:
    """Notes the workstation's request and the person's answer; "off"
    forgets the answer, so a new request asks again."""
    entry = {"store": ASK if store == ASK else OFF}
    if entry["store"] == ASK and consent is not None:
        entry["consent"] = bool(consent)
    all_ = dict(cfg.get("server_store") or {})
    all_[server_key(cfg)] = entry
    cfg["server_store"] = all_


def changed(cfg, header) -> str:
    """ASKED when the workstation asks and has no answer yet, STOPPED when
    it stopped asking, else ""."""
    header = (header or "").strip().lower()
    if header not in (OFF, ASK):
        return ""
    k = known(cfg)
    if header == ASK and (k.get("store") != ASK or "consent" not in k):
        return ASKED
    if header == OFF and k.get("store") == ASK:
        return STOPPED
    return ""


def observe(cfg, header) -> str:
    """Called with the header of each transcription answer (a worker
    thread). On a change, reads /api/privacy in a thread of its own and
    hands the result to the listener; one question per workstation at a
    time. Returns what changed."""
    kind = changed(cfg, header)
    if not kind or listener is None:
        return kind
    key = server_key(cfg)
    with _lock:
        if key in _pending:
            return kind
        _pending.add(key)
    fallback = {"store_dictations": ASK if kind == ASKED else OFF}

    def run():
        privacy = fetch(cfg) or fallback
        try:
            listener(kind, cfg, privacy)
        except Exception:
            core.log.exception("store request")
            done(cfg)
    threading.Thread(target=run, daemon=True).start()
    return kind


def done(cfg) -> None:
    """The question for cfg's workstation is answered (or not shown)."""
    with _lock:
        _pending.discard(server_key(cfg))


def _headers(cfg) -> dict:
    return {"Authorization": f"Bearer {cfg.get('server_token') or ''}"}


def fetch(cfg, timeout=5.0):
    """GET /api/privacy, or None when it cannot be read."""
    try:
        r = core.requests.get(base_url(cfg) + "/api/privacy", headers=_headers(cfg), timeout=timeout)
        if r.status_code == 200:
            body = r.json()
            return body if isinstance(body, dict) else None
    except Exception as e:
        core.log.warning("privacy settings of the workstation: %s", e)
    return None


def report(cfg, consent: bool, timeout=5.0) -> bool:
    """POST /api/privacy with the person's answer; True when it arrived."""
    try:
        r = core.requests.post(base_url(cfg) + "/api/privacy", json={"consent": bool(consent)},
                               headers=_headers(cfg), timeout=timeout)
        return r.status_code == 200
    except Exception as e:
        core.log.warning("could not send the answer to the workstation: %s", e)
        return False


def workstation_name(cfg) -> str:
    """The name the workstation's code gave it, else its host name."""
    link = cfg.get("link") or {}
    if link.get("name") and link.get("token") == cfg.get("server_token"):
        return link["name"]
    return urlparse(base_url(cfg)).hostname or base_url(cfg)


def question(name: str) -> str:
    return tr("The PC ‚{name}‘ would like to keep your dictations in its history. Without your "
              "consent it only keeps how much you dictate.", name=name)


def stopped_note(name: str) -> str:
    return tr("{name} no longer keeps your dictations.", name=name)


def ask(parent, name: str, answered):
    """The question as a dialog that does not block; answered(True|False)
    once it closes. Closing it without a choice is no."""
    from PyQt6.QtWidgets import QMessageBox
    box = QMessageBox(parent)
    box.setWindowTitle(tr("Keep dictations?"))
    box.setIcon(QMessageBox.Icon.Question)
    box.setText(question(name))
    allow = box.addButton(tr("Allow"), QMessageBox.ButtonRole.AcceptRole)
    deny = box.addButton(tr("Do not allow"), QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(deny)
    box.setEscapeButton(deny)
    box.finished.connect(lambda _=0: answered(box.clickedButton() is allow))
    box.open()
    return box
