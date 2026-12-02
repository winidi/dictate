"""Asking once for a star on GitHub, after Brepper has proved useful.

The words of this PC's own dictations are counted in a small file of their
own, core.STATE_DIR / "star_ask.json", on this machine only; nothing is sent
anywhere. When they reach WORDS on at least DAYS different days, the main
window shows one quiet line with three buttons (gui.py). The answer is kept:

    ""             not asked yet, counting
    "shown"        the line is up, no answer yet (it comes back after a restart)
    "later"        asked again once at LATER_WORDS
    "shown_again"  the second and last time; any answer ends it
    "done"         a star was given, "No thanks", or the second time was answered

A damaged or unreadable file counts as a fresh start; nothing here raises.
"""
import json
import threading
from datetime import date

import core

PATH = core.STATE_DIR / "star_ask.json"
URL = "https://github.com/winidi/brepper-dictate"
WORDS = 1000          # about 30 dictations
LATER_WORDS = 5000
DAYS = 2              # not on the first evening of trying it out

NEW, SHOWN, LATER, SHOWN_AGAIN, DONE = "", "shown", "later", "shown_again", "done"
STATES = (NEW, SHOWN, LATER, SHOWN_AGAIN, DONE)
VISIBLE = (SHOWN, SHOWN_AGAIN)

_lock = threading.Lock()


def _blank():
    return {"words": 0, "days": [], "state": NEW}


def load(path=None) -> dict:
    """The kept counts; a missing or broken file is a fresh start."""
    try:
        with open(path or PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return _blank()
    if not isinstance(data, dict):
        return _blank()
    out = _blank()
    try:
        out["words"] = max(0, int(data.get("words", 0)))
    except (TypeError, ValueError):
        pass
    days = data.get("days")
    if isinstance(days, list):
        out["days"] = [d for d in days if isinstance(d, str)][:DAYS]
    if data.get("state") in STATES:
        out["state"] = data["state"]
    return out


def _save(data, path=None):
    path = path or PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    tmp.replace(path)


def due(data) -> bool:
    """Whether the line should come up now."""
    if data["state"] == NEW:
        return data["words"] >= WORDS and len(data["days"]) >= DAYS
    if data["state"] == LATER:
        return data["words"] >= LATER_WORDS
    return False


def count(words: int, today=None, path=None) -> bool:
    """Add one dictation of words. True exactly when the line comes up for
    the first or the second time (the GUI then shows it and notifies once).
    Once done, nothing is read or written any more."""
    today = (today or date.today()).isoformat()
    with _lock:
        data = load(path)
        if data["state"] in VISIBLE + (DONE,):
            return False
        data["words"] += max(0, int(words or 0))
        if today not in data["days"] and len(data["days"]) < DAYS:
            data["days"].append(today)
        show = due(data)
        if show:
            data["state"] = SHOWN if data["state"] == NEW else SHOWN_AGAIN
        try:
            _save(data, path)
        except OSError as e:
            core.log.warning("star_ask: could not save: %s", e)
            return False          # not kept, so not shown: it would come back on every dictation
        return show


def visible(path=None) -> bool:
    """The line is up and waits for an answer (also after a restart)."""
    return load(path)["state"] in VISIBLE


def answer(choice: str, path=None) -> None:
    """"star", "no" or "later". The second time, every answer ends it."""
    with _lock:
        data = load(path)
        if data["state"] not in VISIBLE:
            return
        data["state"] = LATER if choice == "later" and data["state"] == SHOWN else DONE
        try:
            _save(data, path)
        except OSError as e:
            core.log.warning("star_ask: could not save: %s", e)
