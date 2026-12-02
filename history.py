"""The dictation history ("Verlauf") and the statistics drawn from it.

One JSON line per dictation in core.STATE_DIR / "history.jsonl", on this
machine only. cfg["history_days"] decides how long a line is kept: 0 stores
nothing (and deletes what is there), -1 keeps everything. Each line holds
when, where to (program and window title), how long the recording was, the
raw transcript ("as spoken"), the text that was inserted, its word count and
the provider, so a polish can always be undone by hand.

"source" and "device" say where a line was dictated: "pc" with the
computer's name for this PC's own dictations, "phone" (or "pc" for another
desktop) with the device's name for a device that uses this PC as its
workstation and agreed to have its dictations kept here (server/app.py,
/api/privacy). Old lines without them read as this PC's.
"""
import json
import socket
import threading
import time
from collections import Counter
from datetime import date, datetime, timedelta

import core

HISTORY_PATH = core.STATE_DIR / "history.jsonl"
DEFAULT_DAYS = 30
RETENTION_CHOICES = (0, 7, 30, 90, 365, -1)   # what Settings offers; 0 off, -1 forever
SOURCE_PC, SOURCE_PHONE = "pc", "phone"
SOURCES = (SOURCE_PC, SOURCE_PHONE)
TYPING_WPM = 40          # "time saved": typing at this speed against speaking

_lock = threading.Lock()


def days(cfg) -> int:
    try:
        return int(cfg.get("history_days", DEFAULT_DAYS))
    except (TypeError, ValueError):
        return DEFAULT_DAYS


def enabled(cfg) -> bool:
    return days(cfg) != 0


def word_count(text: str) -> int:
    return len((text or "").split())


def computer_name() -> str:
    """This PC's name, the device of its own dictations."""
    try:
        return socket.gethostname() or "PC"
    except OSError:
        return "PC"


def make_entry(text, raw, seconds, app="", title="", provider="", mode="", now=None,
               source=SOURCE_PC, device=""):
    """One history line. A PC's own dictation is source "pc" with the
    computer's name as device unless device names another one."""
    now = datetime.now().astimezone() if now is None else now
    source = source if source in SOURCES else SOURCE_PC
    return {
        "time": now.isoformat(timespec="seconds"),
        "app": app or "",
        "title": title or "",
        "seconds": round(float(seconds), 2),
        "raw": raw or "",
        "text": text or "",
        "words": word_count(text),
        "provider": provider or "",
        "mode": mode or "",
        "source": source,
        "device": device or (computer_name() if source == SOURCE_PC else ""),
    }


def source_of(entry) -> str:
    """"pc" or "phone"; old lines without a source are this PC's."""
    s = entry.get("source")
    return s if s in SOURCES else SOURCE_PC


def device_of(entry, here="") -> str:
    """The device a line came from; here for an old line of this PC without one."""
    return entry.get("device") or (here if source_of(entry) == SOURCE_PC else "")


def _when(entry):
    try:
        return datetime.fromisoformat(entry["time"])
    except (KeyError, TypeError, ValueError):
        return None


def _read(path):
    entries = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue          # a line cut short by a crash costs that line only
                if isinstance(e, dict) and _when(e) is not None:
                    entries.append(e)
    except FileNotFoundError:
        pass
    return entries


def _write(path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    _private(tmp)
    tmp.replace(path)


def _private(path):
    if not core.IS_WINDOWS:          # the profile folder already is private on Windows
        try:
            path.chmod(0o600)
        except OSError:
            pass


def _expired(entry, keep_days, now):
    if keep_days < 0:
        return False
    when = _when(entry)
    return when is None or now - when.timestamp() > keep_days * 86400


def load(cfg, path=None, now=None):
    """All kept entries, oldest first. Drops expired ones from the file."""
    path = path or HISTORY_PATH
    now = time.time() if now is None else now
    keep = days(cfg)
    with _lock:
        if keep == 0:
            _delete(path)
            return []
        entries = _read(path)
        kept = [e for e in entries if not _expired(e, keep, now)]
        if len(kept) != len(entries):
            _write(path, kept)
        return kept


def add(cfg, entry, path=None, now=None):
    """Append one dictation. Nothing happens with the history switched off.
    The file is rewritten only when its oldest line has expired."""
    path = path or HISTORY_PATH
    if not enabled(cfg):
        return
    now = time.time() if now is None else now
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if new:
            _private(path)
        with open(path, encoding="utf-8") as f:
            first = f.readline()
        try:
            oldest = json.loads(first)
        except ValueError:
            oldest = {}
        if _expired(oldest, days(cfg), now):
            _write(path, [e for e in _read(path) if not _expired(e, days(cfg), now)])


def last(cfg, path=None):
    entries = load(cfg, path)
    return entries[-1] if entries else None


def _delete(path):
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def clear(path=None):
    with _lock:
        _delete(path or HISTORY_PATH)


def search(entries, query):
    """Entries whose written or spoken text, program or title contain every
    word of query (any case). Newest first."""
    words = (query or "").lower().split()
    out = []
    for e in reversed(entries):
        hay = " ".join(str(e.get(k, "")) for k in ("text", "raw", "app", "title")).lower()
        if all(w in hay for w in words):
            out.append(e)
    return out


FILTER_ALL, FILTER_HERE, FILTER_PHONES, FILTER_COMPUTERS = "all", "here", "phones", "computers"


def from_where(entries, which, here):
    """The entries of one origin: FILTER_HERE this PC (here, or an old line
    without a device), FILTER_PHONES the phones, FILTER_COMPUTERS other
    desktops that use this PC as their workstation; FILTER_ALL all."""
    if which == FILTER_HERE:
        return [e for e in entries if source_of(e) == SOURCE_PC and device_of(e, here) == here]
    if which == FILTER_PHONES:
        return [e for e in entries if source_of(e) == SOURCE_PHONE]
    if which == FILTER_COMPUTERS:
        return [e for e in entries if source_of(e) == SOURCE_PC and device_of(e, here) != here]
    return list(entries)


# ---------------------------------------------------------------------------
# Statistics

def _streaks(days_with_words, today):
    """(current, longest) run of consecutive days. The current run still
    counts when today has nothing yet but yesterday had."""
    if not days_with_words:
        return 0, 0
    longest = run = 0
    prev = None
    for d in sorted(days_with_words):
        run = run + 1 if prev is not None and d - prev == timedelta(days=1) else 1
        longest = max(longest, run)
        prev = d
    current = 0
    d = today if today in days_with_words else today - timedelta(days=1)
    while d in days_with_words:
        current += 1
        d -= timedelta(days=1)
    return current, longest


def stats(entries, today=None, top=5, here=""):
    """Totals for the statistics page. today defaults to the local date;
    here is the device name for old lines of this PC without one.

    The phone app computes the same numbers from its own history, field by
    field, so every field is described here:

    dictations      number of entries
    words           sum of "words"
    words_today     words of entries dictated on today's date (their own clock)
    words_week      words from Monday of this week up to today
    wpm             words / (seconds / 60), rounded; 0 below one second of audio
    streak          the current run of consecutive days with words; it still
                    counts when today has none yet but yesterday had
    longest_streak  the longest such run
    top_apps        [(app, words)], the `top` apps with the most words, most
                    first, apps without words left out
    seconds         sum of "seconds" (audio), rounded to 0.1
    active_days     number of distinct days with words
    saved_seconds   time saved against typing at TYPING_WPM words a minute:
                    int(max(0, words * 60 / TYPING_WPM - seconds))
    by_source       {"pc": {...}, "phone": {...}}, each with dictations, words
                    and seconds (rounded to 0.1); a source without entries has zeros
    by_device       [{"source", "device", "dictations", "words", "seconds"}],
                    one per (source, device), most words first
    """
    today = today or date.today()
    week_start = today - timedelta(days=today.weekday())     # Monday
    total = today_words = week_words = 0
    seconds = 0.0
    per_app = Counter()
    active_days = set()
    by_source = {s: {"dictations": 0, "words": 0, "seconds": 0.0} for s in SOURCES}
    by_device = {}
    for e in entries:
        when = _when(e)
        if when is None:
            continue
        day = when.date()           # the day on the clock where it was dictated
        w = int(e.get("words") or 0)
        secs = float(e.get("seconds") or 0)
        total += w
        seconds += secs
        if day == today:
            today_words += w
        if week_start <= day <= today:
            week_words += w
        if w:
            active_days.add(day)
        per_app[e.get("app") or ""] += w
        src = source_of(e)
        for bucket in (by_source[src],
                       by_device.setdefault((src, device_of(e, here)),
                                            {"dictations": 0, "words": 0, "seconds": 0.0})):
            bucket["dictations"] += 1
            bucket["words"] += w
            bucket["seconds"] += secs
    current, longest = _streaks(active_days, today)
    for b in list(by_source.values()) + list(by_device.values()):
        b["seconds"] = round(b["seconds"], 1)
    devices = [dict(source=src, device=dev, **b) for (src, dev), b in by_device.items()]
    devices.sort(key=lambda d: (-d["words"], d["source"], d["device"]))
    return {
        "dictations": len(entries),
        "words": total,
        "words_today": today_words,
        "words_week": week_words,
        "wpm": round(total / (seconds / 60)) if seconds >= 1 else 0,
        "streak": current,
        "longest_streak": longest,
        "top_apps": [(app, n) for app, n in per_app.most_common() if n][:top],
        "seconds": round(seconds, 1),
        "active_days": len(active_days),
        "saved_seconds": int(max(0.0, total * 60 / TYPING_WPM - seconds)),
        "by_source": by_source,
        "by_device": devices,
    }
