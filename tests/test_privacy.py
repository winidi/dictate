"""What the PC keeps of other devices (C2, C3): usage numbers always, their
text only while it asks (store_dictations "ask") and the device says yes
(store=1), the X-Brepper-Store header, /api/privacy, and the desktop's side
of the same flow (store_consent.py)."""
import io
import json
import logging
import time
import wave

import numpy as np
import pytest

import core
import history
import store_consent
from server import pool as pool_mod
from server import tokens as tokens_mod
from server.people import PeopleStore
from server.pool import RecognizerPool
from server.tokens import TokenStore
from server.usage import TOTAL, Usage

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

SAID = "Hallo Ben das bleibt unter uns"


class FakeRecognizer:
    def __init__(self, num_threads):
        pass

    def is_ready(self):
        return True

    def transcribe(self, audio):
        return SAID


def wav(seconds=2.0):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(np.zeros(int(16000 * seconds), dtype=np.int16).tobytes())
    return buf.getvalue()


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A server with two devices, Anna's phone and Ben's laptop, its history,
    usage and people files in tmp_path."""
    from fastapi.testclient import TestClient

    from server.app import create_app
    monkeypatch.setattr(pool_mod.local_stt, "LocalRecognizer", FakeRecognizer)
    store = TokenStore(tmp_path / "tokens.json")
    anna, ben = store.add("Anna", kind="phone"), store.add("Ben", kind="pc")
    people = PeopleStore(tmp_path / "people.json")
    cfg = dict(core.DEFAULT_CONFIG, vocabulary="", polish_enabled=False, history_days=30)
    app = create_app(cfg, store, RecognizerPool([2], min_free_mb=0), Usage(tmp_path / "usage.json"),
                     people=people, history_path=tmp_path / "history.jsonl")
    s = type("Server", (), {})()
    s.c, s.store, s.cfg, s.people, s.tmp = TestClient(app), store, cfg, people, tmp_path
    s.anna, s.ben = anna, ben
    s.history = tmp_path / "history.jsonl"
    return s


def dictate(s, token, **data):
    data.setdefault("response_format", "json")
    return s.c.post("/v1/audio/transcriptions", headers={"Authorization": f"Bearer {token}"},
                    files={"file": ("a.wav", wav(), "audio/wav")}, data=data)


def kept(s):
    return history.load({"history_days": -1}, path=s.history)


# --- C5 1-4: only "ask" plus store=1 keeps a dictation; the header always says which -----

def test_off_with_store_keeps_nothing(server):
    r = dictate(server, server.anna, store="1", app="com.whatsapp", mode="Email")
    assert r.status_code == 200 and r.json()["text"] == SAID
    assert r.headers["X-Brepper-Store"] == "off"
    assert kept(server) == [] and not server.history.exists()
    assert tokens_mod.store_status(server.store.entries()[0]) == "off"


def test_ask_without_store_keeps_nothing(server):
    server.store.set_store_dictations(server.anna, "ask")
    r = dictate(server, server.anna, app="com.whatsapp")
    assert r.status_code == 200 and r.headers["X-Brepper-Store"] == "ask"
    assert kept(server) == []


def test_ask_with_store_keeps_exactly_one_entry(server):
    server.store.set_store_dictations(server.anna, "ask")
    r = dictate(server, server.anna, store="1", app="com.whatsapp", mode="Email", title="Chat mit Ben")
    assert r.status_code == 200 and r.headers["X-Brepper-Store"] == "ask"
    got = kept(server)
    assert len(got) == 1
    e = got[0]
    assert (e["source"], e["device"], e["app"], e["mode"]) == ("phone", "Anna", "com.whatsapp", "Email")
    assert e["seconds"] == 2.0 and e["words"] == len(SAID.split()) and e["text"] == e["raw"] == SAID
    assert e["title"] == ""                       # the window title is not kept
    # another device that is "off" still keeps nothing, with store=1 or not
    assert dictate(server, server.ben, store="1").headers["X-Brepper-Store"] == "off"
    assert len(kept(server)) == 1


def test_a_desktop_client_is_kept_as_a_pc(server):
    server.store.set_store_dictations(server.ben, "ask")
    assert dictate(server, server.ben, store="1", client="desktop", app="notepad").status_code == 200
    e = kept(server)[0]
    assert (e["source"], e["device"], e["app"]) == ("pc", "Ben", "notepad")


def test_the_header_comes_with_errors_and_text_answers_too(server):
    server.store.set_store_dictations(server.anna, "ask")
    auth = {"Authorization": f"Bearer {server.anna}"}
    bad = server.c.post("/v1/audio/transcriptions", headers=auth, files={"file": ("a.wav", b"junk", "audio/wav")},
                        data={"store": "1"})
    assert bad.status_code == 400 and bad.headers["X-Brepper-Store"] == "ask"
    lang = dictate(server, server.anna, language="xx")
    assert lang.status_code == 400 and lang.headers["X-Brepper-Store"] == "ask"
    text = dictate(server, server.ben, response_format="text")
    assert text.text == SAID and text.headers["X-Brepper-Store"] == "off"
    assert kept(server) == []


def test_history_switched_off_on_the_pc_keeps_nothing_even_with_consent(server):
    server.cfg["history_days"] = 0
    server.store.set_store_dictations(server.anna, "ask")
    dictate(server, server.anna, store="1")
    assert not server.history.exists()


# --- C5 5: /api/privacy, the caller's values only ------------------------------------------

def test_privacy_answers_with_the_callers_own_values(server):
    server.store.set_store_dictations(server.anna, "ask")
    server.people.set("Anna", {"bot": "own", "url": "http://127.0.0.1:9/v1"})
    get = lambda t, **kw: server.c.get("/api/privacy", headers={"Authorization": f"Bearer {t}"}, **kw)
    assert get(server.anna).json() == {"usage_visible": True, "usage_per_person": True,
                                       "store_dictations": "ask", "bot_keeps_history": True}
    assert get(server.ben).json() == {"usage_visible": True, "usage_per_person": True,
                                      "store_dictations": "off", "bot_keeps_history": False}
    # nothing in the request picks another device: the token alone decides
    assert get(server.ben, params={"name": "Anna", "token": server.anna}).json()["store_dictations"] == "off"
    assert server.c.get("/api/privacy").status_code == 401
    assert server.c.get("/api/privacy", headers={"Authorization": "Bearer dk_nope"}).status_code == 401
    server.cfg["usage_per_person"] = False
    assert get(server.ben).json()["usage_per_person"] is False


def test_post_privacy_reports_the_answer_only_while_asked(server):
    post = lambda t, body: server.c.post("/api/privacy", headers={"Authorization": f"Bearer {t}"}, json=body)
    status = lambda: {e["name"]: tokens_mod.store_status(e) for e in server.store.entries()}
    r = post(server.anna, {"consent": True})              # "off": ignored, but 200
    assert r.status_code == 200 and r.json()["store_dictations"] == "off"
    assert status()["Anna"] == "off" and "store_consent" not in server.store.entries()[0]
    server.store.set_store_dictations(server.anna, "ask")
    assert status()["Anna"] == "asked"
    r = post(server.anna, {"consent": True})
    assert r.status_code == 200 and r.json() == {"usage_visible": True, "usage_per_person": True,
                                                 "store_dictations": "ask", "bot_keeps_history": False}
    assert status() == {"Anna": "allowed", "Ben": "off"}
    post(server.anna, {"consent": False})
    assert status()["Anna"] == "refused"
    assert post(server.anna, {"consent": "yes"}).status_code == 400
    assert post(server.anna, ["consent"]).status_code == 400
    assert server.c.post("/api/privacy", json={"consent": True}).status_code == 401


def test_the_status_follows_the_dictations_and_off_forgets_it(server):
    status = lambda: tokens_mod.store_status(next(e for e in server.store.entries() if e["name"] == "Anna"))
    server.store.set_store_dictations(server.anna, "ask")
    # The first dictation after the switch: the phone could not know yet.
    dictate(server, server.anna)
    assert status() == "asked"
    # Told now (that answer said "ask"): no store=1 is a no, store=1 a yes.
    dictate(server, server.anna)
    assert status() == "refused"
    dictate(server, server.anna, store="1")
    assert status() == "allowed"
    server.store.set_store_dictations(server.anna, "off")
    assert status() == "off"
    assert not {"store_consent", "store_told", "store_dictations"} & set(server.store.entries()[0])
    server.store.set_store_dictations(server.anna, "ask")
    assert status() == "asked"                    # a new request starts without an answer
    # /api/privacy also tells the device
    server.c.get("/api/privacy", headers={"Authorization": f"Bearer {server.anna}"})
    dictate(server, server.anna)
    assert status() == "refused"


def test_token_store_store_setting(tmp_path):
    store = TokenStore(tmp_path / "t.json")
    t = store.add("Anna")
    assert store.store_dictations(t) == "off" and store.store_dictations("dk_nope") == "off"
    with pytest.raises(ValueError):
        store.set_store_dictations(t, "always")
    assert store.set_store_dictations("dk_nope", "ask") is False
    store.note_store(t, consent=True)              # ignored while off
    assert "store_consent" not in store.entries()[0]
    assert store.set_store_dictations(t, "ask")
    store.note_store(t, consent=True)
    again = TokenStore(tmp_path / "t.json")       # written to the file
    assert again.store_dictations(t) == "ask" and tokens_mod.store_status(again.entries()[0]) == "allowed"


# --- C5 6: usage only as totals ---------------------------------------------------------------

def test_usage_per_person_false_keeps_only_totals(server):
    dictate(server, server.anna)                   # counted per person first
    assert set(json.loads((server.tmp / "usage.json").read_text())) == {"Anna"}
    server.cfg["usage_per_person"] = False
    dictate(server, server.anna)
    dictate(server, server.ben)
    raw = (server.tmp / "usage.json").read_text()
    data = json.loads(raw)
    assert set(data) == {TOTAL} and "Anna" not in raw and "Ben" not in raw
    (day, (count, seconds, words)), = data[TOTAL].items()
    assert (count, seconds, words) == (3, 6.0, 3 * len(SAID.split()))
    assert Usage(server.tmp / "usage.json").summary()[TOTAL]["dictations"] == 3


def test_usage_counts_words_and_folds_on_request(tmp_path):
    u = Usage(tmp_path / "u.json")
    now = time.time()
    u.record("Anna", 2.0, 10, now=now)
    u.record("Ben", 1.0, 4, now=now - 86400)
    s7 = u.summary(7, now=now)
    assert s7["Anna"]["words"] == 10 and s7["Ben"]["words"] == 4
    u.totals_only()
    data = json.loads((tmp_path / "u.json").read_text())
    assert set(data) == {TOTAL} and sum(v[2] for v in data[TOTAL].values()) == 14
    # another process (the desktop) changed the file: a running server reads it again
    other = Usage(tmp_path / "u.json")
    other.record("Ben", 1.0, 1, now=now, per_person=False)
    assert u.summary(now=now)[TOTAL]["dictations"] == 3


# --- C5 7: old lines still read ------------------------------------------------------------------

def test_old_usage_lines_with_two_values_still_read(tmp_path):
    today = time.strftime("%Y-%m-%d")
    (tmp_path / "u.json").write_text(json.dumps({"Anna": {today: [2, 7.5]}}))
    u = Usage(tmp_path / "u.json")
    assert u.summary()["Anna"] == {"dictations": 2, "seconds": 7.5, "words": 0, "last": today}
    u.record("Anna", 1.0, 3)
    assert json.loads((tmp_path / "u.json").read_text())["Anna"][today] == [3, 8.5, 3]


def test_old_history_lines_read_next_to_kept_ones(server):
    old = {"time": "2026-11-07T10:00:00+01:00", "app": "word", "title": "", "seconds": 3.0, "raw": "alt",
           "text": "Alte Zeile.", "words": 2, "provider": "parakeet_local", "mode": ""}
    server.history.write_text(json.dumps(old) + "\n", encoding="utf-8")
    server.store.set_store_dictations(server.anna, "ask")
    dictate(server, server.anna, store="1")
    got = kept(server)
    assert [history.source_of(e) for e in got] == ["pc", "phone"]
    assert history.stats(got, here="MYPC")["by_source"]["phone"]["dictations"] == 1


# --- C5 8: the log never holds the text ---------------------------------------------------------

def test_the_log_holds_no_text_also_while_asking(server):
    lines = []

    class Catch(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())
    h = Catch(level=logging.DEBUG)
    old_level = core.log.level
    core.log.addHandler(h)
    core.log.setLevel(logging.DEBUG)
    try:
        server.store.set_store_dictations(server.anna, "ask")
        dictate(server, server.anna, store="1", app="com.whatsapp", mode="Email")
        dictate(server, server.anna)
        server.c.post("/api/privacy", headers={"Authorization": f"Bearer {server.anna}"}, json={"consent": False})
        dictate(server, server.ben, store="1")
    finally:
        core.log.removeHandler(h)
        core.log.setLevel(old_level)
    assert lines and len(kept(server)) == 1
    for word in ("Hallo", "Ben das", "unter uns"):
        assert not any(word in line for line in lines), lines


# --- the desktop's side: store_consent.py --------------------------------------------------------

def desktop_cfg(token, **kw):
    return dict(core.DEFAULT_CONFIG, provider="dictate_server", server_url="http://ws:8000", server_token=token,
                vocabulary="", **kw)


def test_consent_state_changes():
    cfg = desktop_cfg("dk_a")
    assert store_consent.changed(cfg, "off") == "" and store_consent.changed(cfg, None) == ""
    assert store_consent.changed(cfg, "ask") == store_consent.ASKED
    assert not store_consent.wants_store(cfg)
    store_consent.remember(cfg, "ask", True)
    assert store_consent.wants_store(cfg) and store_consent.changed(cfg, "ask") == ""
    assert store_consent.changed(cfg, "off") == store_consent.STOPPED
    store_consent.remember(cfg, "off", True)        # off forgets the answer
    assert store_consent.known(cfg) == {"store": "off"} and not store_consent.wants_store(cfg)
    assert store_consent.changed(cfg, "ask") == store_consent.ASKED      # asks again
    store_consent.remember(cfg, "ask", False)
    assert not store_consent.wants_store(cfg) and store_consent.changed(cfg, "ask") == ""
    # another workstation (or another token) starts at no
    other = dict(cfg, server_token="dk_b")
    assert store_consent.known(other) == {} and not store_consent.wants_store(other)
    assert "dk_a" not in json.dumps(cfg["server_store"])       # the token itself is not repeated


def test_the_desktop_flow_against_the_server(server, monkeypatch):
    """Ben's laptop uses the PC as its workstation: nothing kept until he says
    yes in the dialog, then his dictations are, then the PC stops asking."""
    def post(url, files=None, data=None, json=None, headers=None, timeout=None):
        path = url.replace("http://ws:8000", "")
        r = server.c.post(path, files=files, data=data, json=json, headers=headers)
        r.raise_for_status = lambda: None
        return r

    def get(url, headers=None, timeout=None):
        return server.c.get(url.replace("http://ws:8000", ""), headers=headers)
    monkeypatch.setattr(core.requests, "post", post)
    monkeypatch.setattr(core.requests, "get", get)
    seen = []
    monkeypatch.setattr(store_consent, "listener", lambda kind, cfg, privacy: seen.append((kind, privacy)))
    monkeypatch.setattr(store_consent, "_pending", set())
    sent = []
    real_post = post

    def spy(url, files=None, data=None, json=None, headers=None, timeout=None):
        sent.append(dict(data or {}))
        return real_post(url, files=files, data=data, json=json, headers=headers, timeout=timeout)
    monkeypatch.setattr(core.requests, "post", spy)
    cfg = desktop_cfg(server.ben)
    audio = np.zeros(16000, dtype=np.int16)

    assert core.transcribe(audio, cfg, app="notepad", mode="Email") == SAID
    assert sent[-1]["client"] == "desktop" and "store" not in sent[-1] and "app" not in sent[-1]
    assert seen == []                               # "off" as known: nothing to ask

    server.store.set_store_dictations(server.ben, "ask")
    core.transcribe(audio, cfg, app="notepad")
    for _ in range(100):
        if seen:
            break
        time.sleep(0.02)
    assert seen and seen[0][0] == store_consent.ASKED and seen[0][1]["store_dictations"] == "ask"
    assert kept(server) == [] and "store" not in sent[-1]

    # Ben allows it (what the desktop does with the dialog's answer).
    store_consent.remember(cfg, "ask", True)
    store_consent.done(cfg)
    assert store_consent.report(cfg, True)
    assert tokens_mod.store_status(next(e for e in server.store.entries() if e["name"] == "Ben")) == "allowed"
    core.transcribe(audio, cfg, app="notepad", mode="Email")
    assert sent[-1]["store"] == "1" and sent[-1]["app"] == "notepad" and sent[-1]["mode"] == "Email"
    e, = kept(server)
    assert (e["source"], e["device"], e["app"], e["mode"]) == ("pc", "Ben", "notepad", "Email")
    # a question for a bot is never kept
    core.transcribe(audio, cfg, app="notepad", may_keep=False)
    assert "store" not in sent[-1] and len(kept(server)) == 1

    # The PC stops asking.
    server.store.set_store_dictations(server.ben, "off")
    seen.clear()
    core.transcribe(audio, cfg)
    for _ in range(100):
        if seen:
            break
        time.sleep(0.02)
    assert seen[0][0] == store_consent.STOPPED and seen[0][1]["store_dictations"] == "off"


def test_one_question_at_a_time(monkeypatch):
    cfg = desktop_cfg("dk_a")
    calls = []
    monkeypatch.setattr(store_consent, "_pending", set())
    monkeypatch.setattr(store_consent, "fetch", lambda c: None)
    monkeypatch.setattr(store_consent, "listener", lambda kind, c, privacy: calls.append((kind, privacy)))
    assert store_consent.observe(cfg, "ask") == store_consent.ASKED
    assert store_consent.observe(cfg, "ask") == store_consent.ASKED     # still open: no second dialog
    for _ in range(100):
        if calls:
            break
        time.sleep(0.02)
    time.sleep(0.05)
    assert calls == [(store_consent.ASKED, {"store_dictations": "ask"})]  # /api/privacy unreadable: the header
    store_consent.done(cfg)


def test_the_workstation_name_for_the_question():
    cfg = desktop_cfg("dk_a", link={"name": "Office PC", "token": "dk_a"})
    assert store_consent.workstation_name(cfg) == "Office PC"
    assert store_consent.workstation_name(desktop_cfg("dk_a")) == "ws"
    assert "Office PC" in store_consent.question("Office PC")
