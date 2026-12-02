import json
import time
from datetime import date, datetime, timedelta, timezone

import history

TZ = timezone(timedelta(hours=1))


def entry(day, text="eins zwei drei", seconds=6.0, app="firefox", hour=10):
    when = datetime(day.year, day.month, day.day, hour, 0, tzinfo=TZ)
    return history.make_entry(text, text.lower(), seconds, app=app, title="t", provider="parakeet_local", now=when)


def test_add_load_and_fields(tmp_path):
    path = tmp_path / "history.jsonl"
    cfg = {"history_days": 30}
    e = history.make_entry("Hallo Welt.", "hallo welt", 2.345, app="WhatsApp", title="Anna",
                           provider="dictate_server", mode="Email")
    history.add(cfg, e, path=path)
    history.add(cfg, history.make_entry("Zwei", "zwei", 1, app="x"), path=path)
    got = history.load(cfg, path=path)
    assert [x["text"] for x in got] == ["Hallo Welt.", "Zwei"]
    first = got[0]
    assert first["raw"] == "hallo welt" and first["words"] == 2 and first["seconds"] == 2.35
    assert (first["app"], first["title"], first["provider"], first["mode"]) == ("WhatsApp", "Anna", "dictate_server", "Email")
    assert datetime.fromisoformat(first["time"]).tzinfo is not None
    assert history.last(cfg, path=path)["text"] == "Zwei"
    # one JSON object per line, umlauts readable
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[0])["text"] == "Hallo Welt."


def test_retention_drops_old_entries_and_off_stores_nothing(tmp_path):
    path = tmp_path / "history.jsonl"
    now = time.time()
    old = history.make_entry("alt", "alt", 1, now=datetime.fromtimestamp(now - 40 * 86400).astimezone())
    new = history.make_entry("neu", "neu", 1)
    history.add({"history_days": -1}, old, path=path, now=now)
    history.add({"history_days": -1}, new, path=path, now=now)
    assert len(history.load({"history_days": -1}, path=path, now=now)) == 2       # forever keeps both
    assert [e["text"] for e in history.load({"history_days": 30}, path=path, now=now)] == ["neu"]
    assert len(path.read_text(encoding="utf-8").splitlines()) == 1                # pruned on disk
    history.add({"history_days": 0}, new, path=path)
    assert len(path.read_text(encoding="utf-8").splitlines()) == 1                # off: nothing added
    assert history.load({"history_days": 0}, path=path) == [] and not path.exists()   # off: deleted


def test_broken_lines_are_skipped(tmp_path):
    path = tmp_path / "history.jsonl"
    history.add({}, history.make_entry("gut", "gut", 1), path=path)
    with open(path, "a", encoding="utf-8") as f:
        f.write('{"time": "2026-11-07T10:00:00+01:00", "text": "abgeschn')
    assert [e["text"] for e in history.load({}, path=path)] == ["gut"]


def test_search_matches_written_raw_and_app_newest_first():
    entries = [history.make_entry("Termin am Montag", "termin am montag", 1, app="outlook"),
               history.make_entry("Kaffee holen", "äh kaffee holen", 1, app="whatsapp"),
               history.make_entry("Montag passt", "montag passt", 1, app="whatsapp")]
    assert [e["text"] for e in history.search(entries, "montag")] == ["Montag passt", "Termin am Montag"]
    assert [e["text"] for e in history.search(entries, "ÄH")] == ["Kaffee holen"]
    assert [e["text"] for e in history.search(entries, "whatsapp montag")] == ["Montag passt"]
    assert len(history.search(entries, "")) == 3


def test_stats_words_wpm_streaks_and_top_apps():
    today = date(2026, 11, 7)            # a Saturday; the week started Monday the 2nd
    d = lambda n: today - timedelta(days=n)
    entries = [
        entry(d(10), "a b c d", 12.0, app="word"),        # an older run of two days
        entry(d(9), "a b", 6.0, app="word"),
        entry(d(5), "a b c", 6.0, app="firefox"),          # Monday this week starts the current run
        entry(d(4), "a b c", 6.0, app="firefox"),
        entry(d(3), "a b c", 6.0, app="firefox"),
        entry(d(2), "a b c", 6.0, app="firefox"),
        entry(d(1), "a b c", 6.0, app="whatsapp"),
        entry(today, "a b c d e f", 12.0, app="whatsapp"),
    ]
    s = history.stats(entries, today=today)
    assert s["words"] == 4 + 2 + 3 * 5 + 6 == 27
    assert s["words_today"] == 6
    assert s["words_week"] == 3 * 5 + 6
    assert s["wpm"] == round(27 / (60 / 60))             # 60 s of audio in total
    assert (s["streak"], s["longest_streak"]) == (6, 6)
    assert s["top_apps"][0] == ("firefox", 12) and s["dictations"] == 8
    # nothing today yet: the run up to yesterday still counts
    assert history.stats(entries[:-1], today=today)["streak"] == 5
    # a gap ends it
    assert history.stats(entries[:-2], today=today)["streak"] == 0
    empty = {"dictations": 0, "words": 0, "seconds": 0.0}
    assert history.stats([], today=today) == {"dictations": 0, "words": 0, "words_today": 0, "words_week": 0,
                                              "wpm": 0, "streak": 0, "longest_streak": 0, "top_apps": [],
                                              "seconds": 0.0, "active_days": 0, "saved_seconds": 0,
                                              "by_source": {"pc": empty, "phone": empty}, "by_device": []}
    # the newer fields for the same entries
    assert s["seconds"] == 60.0 and s["active_days"] == 8
    assert s["saved_seconds"] == 0        # 40.5 s of typing against 60 s spoken: nothing saved
    assert s["by_source"]["pc"] == {"dictations": 8, "words": 27, "seconds": 60.0}
    assert s["by_device"] == [{"source": "pc", "device": history.computer_name(), "dictations": 8,
                               "words": 27, "seconds": 60.0}]


def test_source_and_device_and_the_split_by_them():
    today = date(2026, 11, 7)
    here = history.make_entry("eins zwei drei vier", "x", 3.0, now=datetime(2026, 11, 7, 9, tzinfo=TZ))
    assert (here["source"], here["device"]) == ("pc", history.computer_name())
    phone = history.make_entry("fünf sechs", "x", 2.0, app="com.whatsapp", source="phone", device="Anna",
                               now=datetime(2026, 11, 7, 10, tzinfo=TZ))
    laptop = history.make_entry("sieben", "x", 1.0, source="pc", device="Ben",
                                now=datetime(2026, 11, 6, 10, tzinfo=TZ))
    assert history.make_entry("x", "x", 1, source="tablet")["source"] == "pc"      # unknown -> this PC's
    s = history.stats([here, phone, laptop], today=today, here=history.computer_name())
    assert s["by_source"] == {"pc": {"dictations": 2, "words": 5, "seconds": 4.0},
                              "phone": {"dictations": 1, "words": 2, "seconds": 2.0}}
    assert [(d["source"], d["device"], d["words"]) for d in s["by_device"]] == [
        ("pc", history.computer_name(), 4), ("phone", "Anna", 2), ("pc", "Ben", 1)]
    assert s["words"] == 7 and s["active_days"] == 2
    assert s["saved_seconds"] == int(7 * 60 / 40 - 6.0)          # 10.5 s typing against 6 s spoken -> 4
    entries = [here, phone, laptop]
    me = history.computer_name()
    assert history.from_where(entries, history.FILTER_HERE, me) == [here]
    assert history.from_where(entries, history.FILTER_PHONES, me) == [phone]
    assert history.from_where(entries, history.FILTER_COMPUTERS, me) == [laptop]
    assert history.from_where(entries, history.FILTER_ALL, me) == entries


def test_old_lines_without_source_or_device_read_as_this_pcs(tmp_path):
    path = tmp_path / "history.jsonl"
    old = {"time": "2026-11-07T10:00:00+01:00", "app": "word", "title": "t", "seconds": 4.0, "raw": "alt",
           "text": "Alte Zeile hier.", "words": 3, "provider": "parakeet_local", "mode": ""}
    path.write_text(json.dumps(old) + "\n", encoding="utf-8")
    got = history.load({"history_days": -1}, path=path)
    assert got == [old]
    assert history.source_of(got[0]) == "pc" and history.device_of(got[0], "MYPC") == "MYPC"
    assert history.from_where(got, history.FILTER_HERE, "MYPC") == got
    s = history.stats(got, today=date(2026, 11, 7), here="MYPC")
    assert s["by_device"] == [{"source": "pc", "device": "MYPC", "dictations": 1, "words": 3, "seconds": 4.0}]
    assert s["words"] == 3 and s["dictations"] == 1
