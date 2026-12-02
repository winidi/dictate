"""Bearer tokens, one per person or device, in a JSON file next to the config.

{"dk_...": {"name": "anna", "created": "2026-11-03T17:00:00",
            "kind": "phone", "used": "2026-11-07T14:02:11"}}

Per token the owner may also ask to keep that device's dictations in this
PC's history (C3): "store_dictations" is "off" (the default, for every
device) or "ask". While it is "ask", "store_consent" holds the device's
answer (true / false; absent while there is none) and "store_told" that the
device has seen the request at least once. Switching back to "off" clears
both, so the next request asks again. store_status() turns this into what
the device list shows.

The file is written with mode 600. Tokens are compared in constant time.
"kind" marks tokens the desktop's "Connect phone" assistant made, "used" is
when the token last logged in (written at most every USED_EVERY_S, so the
assistant sees the first request at once without a write per dictation).

Several processes share the file (the desktop app, `python -m server token`,
a server started from the command line), so it is read again whenever it
changed on disk: a token added or removed elsewhere counts at once, without
restarting the server.
"""
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

import core

TOKENS_PATH = core.CONFIG_DIR / "server-tokens.json"
PREFIX = "dk_"
STORE_OFF, STORE_ASK = "off", "ask"
STORE_CHOICES = (STORE_OFF, STORE_ASK)
# store_status(): what the device list shows for a token
STATUS_OFF, STATUS_ASKED, STATUS_ALLOWED, STATUS_REFUSED = "off", "asked", "allowed", "refused"
USED_EVERY_S = 600
_TIME = "%Y-%m-%dT%H:%M:%S"


class TokenStore:
    def __init__(self, path: Path = TOKENS_PATH):
        self.path = Path(path)
        self._tokens: Dict[str, dict] = {}
        self._stamp = None
        self._lock = threading.RLock()
        self.reload()

    def _file_stamp(self):
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def reload(self) -> None:
        with self._lock:
            self._stamp = self._file_stamp()
            try:
                data = json.loads(self.path.read_text())
                self._tokens = data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                self._tokens = {}

    def _fresh(self) -> None:
        """Read the file again if another process changed it."""
        if self._file_stamp() != self._stamp:
            self.reload()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(self._tokens, indent=2))
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)
        self._stamp = self._file_stamp()

    def _find(self, token: Optional[str]) -> Optional[str]:
        if not token:
            return None
        found = None
        for t in self._tokens:
            if hmac.compare_digest(t, token):
                found = t
        return found

    def add(self, name: str, kind: str = "") -> str:
        """A new token for name; a name may own several (phone, laptop)."""
        name = name.strip()
        if not name:
            raise ValueError("a name is needed")
        with self._lock:
            self._fresh()
            token = PREFIX + secrets.token_urlsafe(24)
            entry = {"name": name, "created": time.strftime(_TIME)}
            if kind:
                entry["kind"] = kind
            self._tokens[token] = entry
            self._save()
            return token

    def remove(self, name: str) -> int:
        """Remove every token of name; returns how many went."""
        with self._lock:
            self._fresh()
            before = len(self._tokens)
            self._tokens = {t: v for t, v in self._tokens.items() if v.get("name") != name}
            self._save()
            return before - len(self._tokens)

    def rename(self, token: str, new_name: str) -> bool:
        new_name = new_name.strip()
        if not new_name:
            raise ValueError("a name is needed")
        with self._lock:
            self._fresh()
            t = self._find(token)
            if t is None:
                return False
            self._tokens[t]["name"] = new_name
            self._save()
            return True

    def settings(self, token: Optional[str]) -> dict:
        """Per-token settings (S.5): {"vocabulary": "...", "notes": "..."} or {}.
        Set with `python -m server token set <name> vocabulary|notes <text>`."""
        with self._lock:
            self._fresh()
            t = self._find(token)
            if t is None:
                return {}
            v = self._tokens[t]
            return {k: v[k] for k in ("vocabulary", "notes") if v.get(k)}

    def set_setting(self, name: str, key: str, value: str) -> int:
        """Sets vocabulary or notes on every token of name; returns how many."""
        if key not in ("vocabulary", "notes"):
            raise ValueError("key must be vocabulary or notes")
        with self._lock:
            self._fresh()
            n = 0
            for v in self._tokens.values():
                if v.get("name") == name:
                    if value:
                        v[key] = value
                    else:
                        v.pop(key, None)
                    n += 1
            if n:
                self._save()
            return n

    def store_dictations(self, token: Optional[str]) -> str:
        """"off" or "ask": whether this PC asks to keep the token's dictations."""
        with self._lock:
            self._fresh()
            t = self._find(token)
            return STORE_OFF if t is None else _store_value(self._tokens[t])

    def set_store_dictations(self, token: str, value: str) -> bool:
        """The owner's choice for one device; "off" forgets its answer."""
        if value not in STORE_CHOICES:
            raise ValueError("store_dictations must be off or ask")
        with self._lock:
            self._fresh()
            t = self._find(token)
            if t is None:
                return False
            v = self._tokens[t]
            if _store_value(v) == value:
                return True
            v.pop("store_consent", None)
            v.pop("store_told", None)
            if value == STORE_OFF:
                v.pop("store_dictations", None)
            else:
                v["store_dictations"] = value
            self._save()
            return True

    def note_store(self, token: Optional[str], consent: Optional[bool] = None, told: bool = False) -> None:
        """While the token's store_dictations is "ask": its answer (consent)
        and that it has seen the request (told). Ignored while "off";
        written only when something changed."""
        with self._lock:
            self._fresh()
            t = self._find(token)
            if t is None:
                return
            v = self._tokens[t]
            if _store_value(v) != STORE_ASK:
                return
            changed = False
            if consent is not None and v.get("store_consent") is not bool(consent):
                v["store_consent"] = bool(consent)
                changed = True
            if told and not v.get("store_told"):
                v["store_told"] = True
                changed = True
            if changed:
                try:
                    self._save()
                except OSError:
                    core.log.exception("could not note the device's answer")

    def store_told(self, token: Optional[str]) -> bool:
        with self._lock:
            self._fresh()
            t = self._find(token)
            return t is not None and bool(self._tokens[t].get("store_told"))

    def lookup(self, token: Optional[str]) -> Optional[str]:
        """The name a token belongs to, or None."""
        with self._lock:
            self._fresh()
            t = self._find(token)
            return None if t is None else self._tokens[t].get("name")

    def touch(self, token: Optional[str], now: Optional[float] = None) -> None:
        """Note that token just logged in (written at most every USED_EVERY_S)."""
        with self._lock:
            self._fresh()
            t = self._find(token)
            if t is None:
                return
            now = time.time() if now is None else now
            last = self._tokens[t].get("used")
            if last:
                try:
                    if 0 <= now - time.mktime(time.strptime(last, _TIME)) < USED_EVERY_S:
                        return
                except ValueError:
                    pass
            self._tokens[t]["used"] = time.strftime(_TIME, time.localtime(now))
            try:
                self._save()
            except OSError:
                pass

    def used(self, token: Optional[str]) -> Optional[str]:
        """When token last logged in, or None if it never did."""
        with self._lock:
            self._fresh()
            t = self._find(token)
            return None if t is None else self._tokens[t].get("used")

    def entries(self) -> List[dict]:
        """One dict per token: name, created, kind, used and the token itself."""
        with self._lock:
            self._fresh()
            return [dict(v, token=t) for t, v in self._tokens.items()]

    def names(self):
        with self._lock:
            self._fresh()
            out = {}
            for v in self._tokens.values():
                out[v.get("name", "?")] = out.get(v.get("name", "?"), 0) + 1
            return out

    def __len__(self):
        with self._lock:
            self._fresh()
            return len(self._tokens)


def _store_value(entry: dict) -> str:
    v = entry.get("store_dictations")
    return v if v in STORE_CHOICES else STORE_OFF


def store_status(entry: dict) -> str:
    """For the device list: "off", "asked" (no answer yet), "allowed" or
    "refused", from one token's entry (as entries() gives it)."""
    if _store_value(entry) == STORE_OFF:
        return STATUS_OFF
    consent = entry.get("store_consent")
    if consent is True:
        return STATUS_ALLOWED
    if consent is False:
        return STATUS_REFUSED
    return STATUS_ASKED
