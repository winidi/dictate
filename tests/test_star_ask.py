"""Asking once for a star (star_ask.py): when it comes up, that it comes up
once, what each answer does, and that a broken file never breaks anything."""
import json
from datetime import date

import pytest

import star_ask

D1, D2, D3 = date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "star_ask.json"


def test_not_on_the_first_day_however_much(path):
    assert not star_ask.count(5000, today=D1, path=path)
    assert star_ask.load(path) == {"words": 5000, "days": [D1.isoformat()], "state": ""}
    assert not star_ask.visible(path)


def test_not_before_the_words(path):
    assert not star_ask.count(400, today=D1, path=path)
    assert not star_ask.count(400, today=D2, path=path)      # two days, 800 words
    assert not star_ask.visible(path)
    assert star_ask.count(200, today=D2, path=path)          # 1000 on the second day
    assert star_ask.visible(path)


def test_comes_up_exactly_once(path):
    star_ask.count(999, today=D1, path=path)
    assert star_ask.count(1, today=D2, path=path)
    # Shown and not answered: no second "show", no counting, no writing.
    for _ in range(50):
        assert not star_ask.count(100, today=D3, path=path)
    assert star_ask.load(path)["words"] == 1000
    assert star_ask.visible(path)                              # still up after a restart


@pytest.mark.parametrize("choice", ["star", "no"])
def test_star_or_no_ends_it_for_good(path, choice):
    star_ask.count(600, today=D1, path=path)
    assert star_ask.count(600, today=D2, path=path)
    star_ask.answer(choice, path=path)
    assert star_ask.load(path)["state"] == star_ask.DONE
    assert not star_ask.visible(path)
    before = path.read_text()
    for _ in range(20):
        assert not star_ask.count(10000, today=D3, path=path)
    assert path.read_text() == before                          # done: nothing written any more


def test_later_asks_once_more_at_5000_and_then_never(path):
    star_ask.count(600, today=D1, path=path)
    assert star_ask.count(600, today=D2, path=path)            # 1200
    star_ask.answer("later", path=path)
    assert star_ask.load(path)["state"] == star_ask.LATER
    assert not star_ask.visible(path)
    assert not star_ask.count(3000, today=D3, path=path)       # 4200
    assert star_ask.count(800, today=D3, path=path)            # 5000: the second time
    assert star_ask.load(path)["state"] == star_ask.SHOWN_AGAIN
    star_ask.answer("later", path=path)                        # even "later" ends it now
    assert star_ask.load(path)["state"] == star_ask.DONE
    assert not star_ask.count(100000, today=D3, path=path)


def test_answer_without_the_line_up_changes_nothing(path):
    star_ask.count(100, today=D1, path=path)
    star_ask.answer("star", path=path)
    assert star_ask.load(path)["state"] == ""


@pytest.mark.parametrize("content", ["", "{", "[]", "null", '"x"', '{"words": "many", "days": 5, "state": "odd"}',
                                     '{"words": -40}'])
def test_broken_file_is_a_fresh_start(path, content):
    path.write_text(content)
    data = star_ask.load(path)
    assert data == {"words": 0, "days": [], "state": ""}
    assert not star_ask.count(10, today=D1, path=path)
    assert star_ask.load(path)["words"] == 10


def test_missing_folder_is_made(tmp_path):
    p = tmp_path / "a" / "b" / "star_ask.json"
    star_ask.count(5, today=D1, path=p)
    assert json.loads(p.read_text())["words"] == 5


def test_unwritable_file_never_shows_and_never_raises(path, monkeypatch):
    star_ask.count(999, today=D1, path=path)

    def fail(*a, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(star_ask, "_save", fail)
    assert not star_ask.count(10, today=D2, path=path)         # due, but not kept: not shown
    star_ask.answer("star", path=path)                         # no exception


def test_days_are_capped_and_odd_input_is_harmless(path):
    for d in (D1, D2, D3, D1):
        star_ask.count(0, today=d, path=path)
    assert star_ask.load(path)["days"] == [D1.isoformat(), D2.isoformat()]
    assert not star_ask.count(None, today=D3, path=path)
    assert not star_ask.count(-50, today=D3, path=path)
    assert star_ask.load(path)["words"] == 0
