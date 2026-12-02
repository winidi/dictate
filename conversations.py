"""The conversations with a bot ("Ask a bot"), kept to open them again.

One JSON file, core.STATE_DIR / "conversations.json", on this machine only,
kept like the dictation history (history.py): cfg["history_days"] decides how
long, 0 keeps nothing. Each conversation is saved again after every answer.

A conversation holds what the answer window showed (the first question, the
window it was asked in, the answers and follow-ups as Markdown), what goes
to the bot for the next follow-up (the messages, without pictures: those
went to the bot once and stay out of this file), the bot's id of its last
answer and, where there is one, the session to carry it on in a terminal.
"""
import json
import re
import threading
import time
import uuid
from datetime import datetime

import core
import history

PATH = core.STATE_DIR / "conversations.json"
KEEP_MAX = 200           # the newest ones; older ones are dropped
_lock = threading.Lock()

# Brepper's own links in an answer point into the window that showed it:
# pictures (thumb) are dropped, a file's link (view) gets its real address.
_THUMB = re.compile(r"!\[[^\]]*\]\(brepper:[^)]*\)")


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def _plain_messages(messages) -> list:
    """The messages without their pictures: a picture becomes "[picture]"."""
    out = []
    for m in messages or ():
        content = m.get("content")
        if isinstance(content, list):
            parts = []
            for p in content:
                if not isinstance(p, dict):
                    continue
                if p.get("type") in ("text", "input_text"):
                    parts.append(p.get("text") or "")
                else:
                    parts.append("[picture]")
            content = "\n".join(x for x in parts if x)
        out.append({"role": m.get("role", "user"), "content": content if isinstance(content, str) else ""})
    return out


def clean_markdown(text: str, files=()) -> str:
    """An answer's Markdown without the window's own picture links; a file's
    link points at the file itself."""
    text = re.sub(r"\[\]\(brepper:[^)]*\)", "", _THUMB.sub("", text or ""))   # and the links that held them

    def view(m):
        n = int(m.group(1))
        return f"({files[n]['url']})" if n < len(files) and files[n].get("url") else "()"
    return re.sub(r"\(brepper:view/(\d+)\)", view, text)


def make(conv: dict, prefix: str, text: str, messages, response_id="", resume=None, files=(), now=None) -> dict:
    """A conversation to save: conv is what the window knows of it (id,
    started, backend, model, reasoning, question, app, title, url)."""
    now = time.time() if now is None else now
    entry = {k: conv.get(k, "") for k in ("id", "started", "backend", "model", "reasoning", "question",
                                           "app", "title", "url")}
    entry.update(
        updated=datetime.fromtimestamp(now).isoformat(timespec="seconds"),
        prefix=clean_markdown(prefix, files),
        text=clean_markdown(text, files),
        messages=_plain_messages(messages),
        response_id=response_id or "",
        resume=resume or None,
        turns=1 + (prefix or "").count("\n\n---\n\n"),
    )
    return entry


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, ValueError):
        return []
    return [e for e in data if isinstance(e, dict) and e.get("id")] if isinstance(data, list) else []


def _write(path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False)
    history._private(tmp)
    tmp.replace(path)


def _expired(entry, keep, now):
    if keep < 0:
        return False
    try:
        when = datetime.fromisoformat(entry.get("updated") or entry.get("started") or "").timestamp()
    except ValueError:
        return True
    return now - when > keep * 86400


def load(cfg, path=None, now=None) -> list:
    """The kept conversations, newest first. Drops expired ones."""
    path = path or PATH
    now = time.time() if now is None else now
    keep = history.days(cfg)
    with _lock:
        if keep == 0:
            history._delete(path)
            return []
        entries = _read(path)
        kept = [e for e in entries if not _expired(e, keep, now)]
        if len(kept) != len(entries):
            _write(path, kept)
    return sorted(kept, key=lambda e: e.get("updated") or "", reverse=True)


def save(cfg, entry, path=None):
    """Keep entry, in place of the one with its id. Nothing with the
    history switched off."""
    path = path or PATH
    if not history.enabled(cfg) or not entry.get("id"):
        return
    with _lock:
        entries = [e for e in _read(path) if e.get("id") != entry["id"]] + [entry]
        entries.sort(key=lambda e: e.get("updated") or "")
        _write(path, entries[-KEEP_MAX:])


def delete(entry_id, path=None):
    path = path or PATH
    with _lock:
        entries = _read(path)
        kept = [e for e in entries if e.get("id") != entry_id]
        if len(kept) != len(entries):
            _write(path, kept)


def clear(path=None):
    with _lock:
        history._delete(path or PATH)


def search(entries, query):
    """Conversations whose question or answers contain every word of query."""
    words = (query or "").lower().split()
    if not words:
        return list(entries)
    return [e for e in entries
            if all(w in " ".join((e.get("question") or "", e.get("prefix") or "", e.get("text") or "",
                                  e.get("app") or "", e.get("title") or "")).lower() for w in words)]
