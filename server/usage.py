"""Usage per token (S.6): dictations, seconds of audio and words per day,
numbers only, kept for 30 days in a JSON file next to the tokens.

{"anna": {"2026-11-05": [12, 48.5, 230], ...}, ...}   -> [count, seconds, words]

Lines written before words were counted hold [count, seconds] and read as
zero words. With cfg "usage_per_person" false the server keeps totals only:
every day sits under TOTAL instead of a name, and what was kept per person
until then is added to it, so the file holds no names at all (works
councils may count numbers per person as suited to monitoring).

The desktop app reads the file while the server writes it, so it is read
again whenever it changed on disk.
"""
import json
import os
import threading
import time
from pathlib import Path
from typing import Optional

import core

USAGE_PATH = core.CONFIG_DIR / "server-usage.json"
KEEP_DAYS = 30
TOTAL = "*"          # all people together, when usage is not kept per person


def per_person(cfg) -> bool:
    return cfg.get("usage_per_person", True) is not False


def _day(now: Optional[float]) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now if now is not None else time.time()))


def _values(v) -> list:
    """[count, seconds, words] from a day's entry, old two-value ones included."""
    try:
        count, secs = int(v[0]), float(v[1])
        words = int(v[2]) if len(v) > 2 else 0
    except (TypeError, ValueError, IndexError):
        return [0, 0.0, 0]
    return [count, secs, words]


class Usage:
    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path is not None else USAGE_PATH
        self._lock = threading.Lock()
        self._stamp = None
        self._data = {}
        self._fresh()

    def _file_stamp(self):
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _fresh(self) -> None:
        stamp = self._file_stamp()
        if stamp == self._stamp:
            return
        self._stamp = stamp
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        self._data = {n: per for n, per in data.items() if isinstance(per, dict)} if isinstance(data, dict) else {}

    def record(self, name: str, seconds: float, words: int = 0, now: float = None,
               per_person: bool = True) -> None:
        day = _day(now)
        with self._lock:
            self._fresh()
            if not per_person:
                self._fold()
                name = TOTAL
            per = self._data.setdefault(name, {})
            cnt, secs, wds = _values(per.get(day, [0, 0.0, 0]))
            per[day] = [cnt + 1, round(secs + seconds, 2), wds + int(words)]
            self._prune(now)
            self._save()

    def totals_only(self) -> None:
        """Adds every person's days to TOTAL and drops the names (the switch
        usage_per_person turned off)."""
        with self._lock:
            self._fresh()
            if any(n != TOTAL for n in self._data):
                self._fold()
                self._save()

    def _fold(self) -> None:
        total = self._data.get(TOTAL, {})
        for name in [n for n in self._data if n != TOTAL]:
            for day, v in self._data.pop(name).items():
                a, b = _values(total.get(day, [0, 0.0, 0])), _values(v)
                total[day] = [a[0] + b[0], round(a[1] + b[1], 2), a[2] + b[2]]
        if total:
            self._data[TOTAL] = total

    def _prune(self, now: float = None) -> None:
        cutoff = _day((now if now is not None else time.time()) - KEEP_DAYS * 86400)
        for name in list(self._data):
            self._data[name] = {d: v for d, v in self._data[name].items() if d >= cutoff}
            if not self._data[name]:
                del self._data[name]

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data))
            os.replace(tmp, self.path)
            self._stamp = self._file_stamp()
        except OSError:
            pass

    def summary(self, days: int = KEEP_DAYS, now: float = None) -> dict:
        """{name: {"dictations": n, "seconds": s, "words": w, "last": "YYYY-MM-DD"}}
        for the last `days` days; TOTAL stands for everybody when usage is
        not kept per person."""
        cutoff = _day((now if now is not None else time.time()) - days * 86400)
        out = {}
        with self._lock:
            self._fresh()
            for name, per in self._data.items():
                kept = [(d, _values(v)) for d, v in per.items() if d >= cutoff]
                c = sum(v[0] for _, v in kept)
                if c:
                    out[name] = {"dictations": c, "seconds": round(sum(v[1] for _, v in kept), 1),
                                 "words": sum(v[2] for _, v in kept), "last": max(d for d, _ in kept)}
        return out
