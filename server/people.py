"""Which bot answers a person's "Ask your bot" when they use this workstation.

A person is a name in server-tokens.json: every device set up under the same
name (a PC and a phone) is that person. What their questions reach lives
here, in a JSON file next to the tokens, mode 600 (it holds bot keys):

    {"Anna": {"bot": "own", "url": "http://127.0.0.1:8642/p/anna/v1",
              "key": "...", "model": "", "label": "Hermes profile anna"}}

bot:
    "workstation"  the workstation's own bot (its bot_url / bot_key / bot_model):
                   the owner's devices, chosen as "mine" when set up
    "own"          url / key / model: any OpenAI-compatible chat endpoint (a
                   Hermes profile, another agent, a plain model server)
    "none"         no bot for this person

A person without an entry gets no bot. The workstation's bot knows its
owner (memory, calendar, mail), so nobody reaches it by a step left out:
only a device marked as the owner's does.

The workstation keeps every key; the devices only ever hold their own
token. Like the token file it is read again whenever it changed on disk, so
a change made in the desktop app counts at once in a running server.
"""
import json
import os
import threading
from pathlib import Path
from typing import Optional

import core

PEOPLE_PATH = core.CONFIG_DIR / "server-people.json"
BOT_WORKSTATION, BOT_OWN, BOT_NONE = "workstation", "own", "none"
BOT_CHOICES = (BOT_WORKSTATION, BOT_OWN, BOT_NONE)


class PeopleStore:
    def __init__(self, path: Path = PEOPLE_PATH):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._data: dict = {}
        self._stamp = None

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
            data = json.loads(self.path.read_text(encoding="utf-8")) if stamp else {}
        except (OSError, ValueError) as e:
            core.log.warning("people file unreadable (%s): nobody gets a bot until it is fixed", e)
            data = {}
        self._data = data if isinstance(data, dict) else {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self._data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.path)
        self._stamp = self._file_stamp()

    def get(self, name: str) -> dict:
        """The person's entry, {"bot": "none"} when there is none."""
        with self._lock:
            self._fresh()
            e = self._data.get(name)
            return dict(e) if isinstance(e, dict) and e.get("bot") in BOT_CHOICES else {"bot": BOT_NONE}

    def has(self, name: str) -> bool:
        """Whether name's bot was chosen at all."""
        with self._lock:
            self._fresh()
            return isinstance(self._data.get(name), dict)

    def set(self, name: str, entry: dict) -> None:
        bot = entry.get("bot")
        if bot not in BOT_CHOICES:
            raise ValueError(f"bot must be one of {BOT_CHOICES}")
        if bot == BOT_OWN and not (entry.get("url") or "").strip():
            raise ValueError("an own bot needs an address")
        keep = {"bot": bot}
        if bot == BOT_OWN:
            keep.update(url=entry["url"].strip().rstrip("/"), key=(entry.get("key") or "").strip(),
                        model=(entry.get("model") or "").strip(), label=(entry.get("label") or "").strip())
        with self._lock:
            self._fresh()
            self._data[name] = keep
            self._save()

    def rename(self, old: str, new: str) -> None:
        with self._lock:
            self._fresh()
            if old in self._data and old != new:
                self._data[new] = self._data.pop(old)
                self._save()

    def remove(self, name: str) -> None:
        with self._lock:
            self._fresh()
            if self._data.pop(name, None) is not None:
                self._save()

    def bot_for(self, name: str, cfg) -> Optional[dict]:
        """{"url", "key", "model"} of the bot that answers name, or None
        when they have none (switched off, or the workstation has none)."""
        e = self.get(name)
        if e["bot"] == BOT_NONE:
            return None
        if e["bot"] == BOT_OWN:
            return {"url": e["url"], "key": e.get("key", ""), "model": e.get("model", "")}
        url = (cfg.get("bot_url") or "").strip().rstrip("/")
        if not url:
            return None
        return {"url": url, "key": (cfg.get("bot_key") or "").strip(), "model": (cfg.get("bot_model") or "").strip()}
