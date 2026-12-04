"""wm.py: which desktop backend is chosen, and what the X11 lookup reads."""
import math
import types

import pytest

import pie
import wm


@pytest.mark.parametrize("platform, env, expected", [
    ("win32", {}, "windows"),
    ("darwin", {}, "macos"),
    ("linux", {"XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, "x11"),
    ("linux", {"XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": "KDE"}, "x11"),
    ("linux", {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, "gnome-wayland"),
    ("linux", {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "GNOME"}, "gnome-wayland"),
    ("linux", {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "Unity"}, "gnome-wayland"),
    ("linux", {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "KDE"}, "kde-wayland"),
    ("linux", {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "Hyprland"}, "hyprland"),
    ("linux", {"XDG_SESSION_TYPE": "wayland", "HYPRLAND_INSTANCE_SIGNATURE": "abc"}, "hyprland"),
    ("linux", {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "niri"}, "niri"),
    ("linux", {"XDG_SESSION_TYPE": "wayland", "NIRI_SOCKET": "/run/user/1000/niri.sock"}, "niri"),
    ("linux", {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "sway"}, "sway"),
    ("linux", {"XDG_SESSION_TYPE": "wayland", "SWAYSOCK": "/run/user/1000/sway.sock"}, "sway"),
    ("linux", {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "COSMIC"}, "wayland"),
    # tty or unset: the displays decide.
    ("linux", {"XDG_SESSION_TYPE": "tty", "DISPLAY": ":0"}, "x11"),
    ("linux", {"WAYLAND_DISPLAY": "wayland-0", "XDG_CURRENT_DESKTOP": "GNOME"}, "gnome-wayland"),
    ("linux", {}, "none"),
])
def test_detect_picks_the_backend_for_the_session(platform, env, expected):
    assert wm.detect(env, platform) == expected


def test_backends_say_how_the_circle_is_drawn():
    kinds = {n: wm.make_backend(n).overlay_kind
             for n in ("windows", "macos", "x11", "gnome-wayland", "kde-wayland", "sway", "none")}
    assert kinds == {"windows": "qt", "macos": "qt", "x11": "qt", "gnome-wayland": "osd",
                     "kde-wayland": "none", "sway": "none", "none": "none"}
    assert wm.make_backend("hyprland").name == "hyprland"


def test_overlay_kind_matches_what_pie_does_today(monkeypatch):
    # Until the overlay moves behind the backend (step 4), both must agree.
    for platform, env in (("linux", {"XDG_SESSION_TYPE": "x11"}),
                          ("linux", {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "GNOME"}),
                          ("linux", {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "KDE"})):
        for k in ("XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP"):
            monkeypatch.delenv(k, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setattr(pie.core, "IS_LINUX", True)
        assert pie.use_overlay() == (wm.make_backend(wm.detect(env, platform)).overlay_kind == "qt")


def test_parse_xdotool_reads_title_program_and_pointer(tmp_path, monkeypatch):
    out = "Neues Dictate = mehr Power\n4242\nX=1636\nY=-20\nSCREEN=0\nWINDOW=65482968\n"
    info = wm.parse_xdotool(out)
    assert (info.window_title, info.pointer_x, info.pointer_y) == ("Neues Dictate = mehr Power", 1636, -20)
    # No such process: the program stays empty, nothing raises.
    assert wm.parse_xdotool("Title\n999999999\nX=1\nY=2\n").app_name == ""
    assert wm.parse_xdotool("") == wm.WMInfo()


@pytest.mark.skipif(not __import__("sys").platform.startswith("linux"), reason="reads /proc")
def test_program_name_is_not_cut_at_15_characters(tmp_path):
    import shutil
    import subprocess
    long_name = tmp_path / "a-program-with-a-long-name"
    long_name.symlink_to(shutil.which("sleep"))
    import time
    from pathlib import Path
    p = subprocess.Popen([str(long_name), "5"])
    try:
        # Right after the fork /proc still shows this Python until exec has run.
        deadline = time.monotonic() + 2
        while b"a-program" not in Path(f"/proc/{p.pid}/cmdline").read_bytes() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert wm.parse_xdotool(f"Title\n{p.pid}\n").app_name == "a-program-with-a-long-name"
    finally:
        p.kill()
        p.wait()


def test_get_info_never_raises():
    for name in ("windows", "x11", "gnome-wayland", "kde-wayland", "none", "macos"):
        assert isinstance(wm.make_backend(name).get_info(), wm.WMInfo)


def test_segment_for_splits_the_circle_clockwise_from_the_top():
    assert pie.segment_for(0, 0, 4) is None                       # dead zone
    assert pie.segment_for(0, -pie.DEAD_ZONE - 1, 4) == 0         # up
    assert pie.segment_for(pie.DEAD_ZONE + 1, 0, 4) == 1          # right
    assert pie.segment_for(0, pie.DEAD_ZONE + 1, 4) == 2          # down
    assert pie.segment_for(-pie.DEAD_ZONE - 1, 0, 4) == 3         # left
    assert pie.segment_for(100, -100, 8) == 1                     # up-right with eight places
    assert pie.segment_for(100, 0, 0) is None


def test_x11_reads_the_marked_text(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd[0])
        if cmd[0] == "xdotool":
            return types.SimpleNamespace(stdout="Seite - Google Chrome\n1\nX=5\nY=6\n", returncode=0)
        return types.SimpleNamespace(stdout="Preis 1.200 €".encode(), returncode=0)
    monkeypatch.setattr(wm.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(wm.subprocess, "run", fake_run)
    monkeypatch.setattr(wm, "selection_owner_pid", lambda: 1)      # the focused program (pid 1) owns it
    info = wm.X11Backend().get_info()
    assert (info.window_title, info.pointer_x, info.selection) == ("Seite - Google Chrome", 5, "Preis 1.200 €")
    assert calls == ["xdotool", "xclip"]
    # Nothing marked (xclip fails): empty, no error.
    monkeypatch.setattr(wm.subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(
        stdout="T\n1\n" if cmd[0] == "xdotool" else b"", returncode=0 if cmd[0] == "xdotool" else 1))
    assert wm.X11Backend().get_info().selection == ""


def test_ask_your_bot_can_always_be_placed_and_works_once_an_agent_is_set_up():
    import core
    base = dict(core.DEFAULT_CONFIG)
    ask = next(c for c in pie.catalog(base) if c["id"] == pie.ASK_ID)
    assert ask.get("setup")                              # offered for the circle, waiting for an agent
    assert pie.ASK_ID not in pie.slot_ids(base)          # not placed by default without one
    with_bot = dict(base, bot_url="http://127.0.0.1:8642/v1")
    assert not next(c for c in pie.catalog(with_bot) if c["id"] == pie.ASK_ID).get("setup")
    slots = pie.slot_ids(with_bot)
    assert slots[pie.LEFT] == pie.ASK_ID and slots[pie.BOTTOM] == pie.CLEAN_ID
    # A circle arranged by hand stays as it is.
    arranged = dict(with_bot, pie_slots=["mode:English", "", "builtin:clean", ""])
    assert pie.ASK_ID not in pie.slot_ids(arranged)
    # Placed without an agent: the place stays empty when dictating.
    gone = dict(base, pie_slots=["builtin:ask", "", "builtin:clean", ""])
    assert pie.ring(gone)[0] is None


def test_text_marked_in_another_program_stays_home(monkeypatch):
    # Marked in the terminal, asked in the browser: X11 still hands out the
    # terminal's marking, which must not travel with the question.
    def fake_run(cmd, **kw):
        if cmd[0] == "xdotool":
            return types.SimpleNamespace(stdout="Dashboard - lexoffice - Brave\n4242\nX=5\nY=6\n", returncode=0)
        raise AssertionError("the marked text must not even be read")
    monkeypatch.setattr(wm.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(wm.subprocess, "run", fake_run)
    monkeypatch.setattr(wm, "selection_owner_pid", lambda: 999)    # the terminal
    info = wm.X11Backend().get_info()
    assert info.window_title.startswith("Dashboard") and info.selection == ""
    monkeypatch.setattr(wm, "selection_owner_pid", lambda: None)   # owner unknown: also left out
    assert wm.X11Backend().get_info().selection == ""


def test_the_outer_arc_splits_its_segment_clockwise():
    far = pie.SUB_ZONE + 20
    # Four places; the left one (segment 3) spans 225..315 degrees, four pieces of 22.5.
    import math
    def vec(deg, r=far):
        return r * math.sin(math.radians(deg)), -r * math.cos(math.radians(deg))
    assert pie.sub_for(*vec(230), 4, 3, 4) == 0
    assert pie.sub_for(*vec(260), 4, 3, 4) == 1
    assert pie.sub_for(*vec(280), 4, 3, 4) == 2
    assert pie.sub_for(*vec(310), 4, 3, 4) == 3
    assert pie.sub_for(*vec(270, pie.SUB_ZONE - 5), 4, 3, 4) is None     # not far enough out
    assert pie.sub_for(*vec(0), 4, 3, 4) is None                          # not this segment
    # The top place (segment 0) wraps around 12 o'clock: 315..45 degrees.
    assert pie.sub_for(*vec(320), 4, 0, 4) == 0 and pie.sub_for(*vec(40), 4, 0, 4) == 3


def test_tracker_reports_the_arc_piece_and_arrow_keys_clear_it():
    changes = []
    t = pie.GestureTracker(changes.append)
    t.start(4, subs={3: 4})
    t.rel_move(-pie.SUB_ZONE - 30, 0)                     # straight left, far out: piece 1 or 2 of 4
    assert t.segment == 3 and t.sub in (1, 2)
    t.set_segment(0)
    assert t.segment == 0 and t.sub is None
    t.start(4)                                            # no arcs at all: never a piece
    t.rel_move(-400, 0)
    assert t.segment == 3 and t.sub is None


def test_a_scaled_windows_screen_keeps_a_still_mouse_in_the_centre(monkeypatch):
    """At 150 % Qt reports logical pixels, pynput physical ones: the origin
    and the moves must come from the same units, or a twitch picks a place."""
    changes = []
    t = pie.GestureTracker(changes.append)
    t.start(4, origin=(1500, 750), scale=1.5)            # physical, from GetCursorPos
    t.abs_move(1530, 765)                                # a twitch: 20 px on screen
    assert t.segment is None and not changes
    t.abs_move(1500, 750 + int(1.5 * (pie.DEAD_ZONE + 10)))
    assert t.segment == 2                                # down, as far as the circle shows
    monkeypatch.setattr(pie.sys, "platform", "linux")
    assert pie.pointer_origin(pie.QPoint(1000, 500)) == ((1000, 500), 1.0)


def test_x11_asks_browsers_for_their_address_only(monkeypatch):
    asked = []
    monkeypatch.setattr(wm.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(wm, "selection_owner_pid", lambda: None)
    monkeypatch.setattr(wm.a11y_url, "browser_url", lambda pid, title: asked.append((pid, title)) or ("https://x.org/", "document"))
    for program, expect in (("brave", True), ("thunderbird", False)):
        monkeypatch.setattr(wm, "program_name", lambda pid, p=program: p)
        monkeypatch.setattr(wm.subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(
            stdout="Seite\n4242\nX=1\nY=2\n", returncode=0))
        asked.clear()
        info = wm.X11Backend().get_info()
        assert bool(asked) is expect
        assert info.url == ("https://x.org/" if expect else "")


def test_text_marked_on_another_page_of_the_browser_stays_home(monkeypatch):
    # Marked on one page, asked on the next one in the same browser: X11
    # still hands out the old marking, the browser owns it all the same.
    def fake_run(cmd, **kw):
        if cmd[0] == "xdotool":
            return types.SimpleNamespace(stdout="Adidas Trainingshose – mydealz - Brave\n4242\nX=5\nY=6\n", returncode=0)
        return types.SimpleNamespace(stdout="Introduction to Claude Cowork".encode(), returncode=0)
    monkeypatch.setattr(wm.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(wm.subprocess, "run", fake_run)
    monkeypatch.setattr(wm, "program_name", lambda pid: "brave")
    monkeypatch.setattr(wm.a11y_url, "browser_url", lambda pid, title: ("", ""))
    monkeypatch.setattr(wm, "selection_owner_pid", lambda: 4242)
    monkeypatch.setattr(wm, "_marked_in", "Claude Cowork Kurs gratis – mydealz - Brave")
    assert wm.X11Backend().get_info().selection == ""
    # Marked on this very page: it goes along.
    monkeypatch.setattr(wm, "_marked_in", "Adidas Trainingshose – mydealz - Brave")
    assert wm.X11Backend().get_info().selection == "Introduction to Claude Cowork"
    # Not known where (the watch could not start): kept, as before.
    monkeypatch.setattr(wm, "_marked_in", None)
    assert wm.X11Backend().get_info().selection == "Introduction to Claude Cowork"


def test_six_and_eight_places_and_ask_on_two_of_them():
    import core
    base = dict(core.DEFAULT_CONFIG, bot_url="http://127.0.0.1:8642/v1")
    four = pie.slot_ids(base)
    assert len(four) == 4 and four[pie.LEFT] == pie.ASK_ID
    eight = dict(base, pie_count=8)
    ids = pie.slot_ids(eight)
    assert len(ids) == 8 and ids[4] == pie.CLEAN_ID and ids[6] == pie.ASK_ID and pie.ASK_NOPIC_ID not in ids
    assert [x for x in ids if x.startswith("mode:")] == ["mode:English", "mode:Email", "mode:Short message"]
    # Pictures on: with and without the picture on two places, the upper one with it.
    eight_pics = dict(eight, bot_send_screenshot=True)
    ids = pie.slot_ids(eight_pics)
    assert ids[6] == pie.ASK_ID and ids[5] == pie.ASK_NOPIC_ID
    ring = pie.ring(eight_pics)
    assert ring[6]["picture"] is True and ring[5]["picture"] is False and not ring[6].get("halves")
    assert pie.ASK_NOPIC_ID in pie.ASK_IDS
    six = pie.slot_ids(dict(eight_pics, pie_count=6))
    assert len(six) == 6 and six[3] == pie.CLEAN_ID and (six[5], six[4]) == (pie.ASK_ID, pie.ASK_NOPIC_ID)
    # Four places with pictures: one place in two halves, as before.
    ask4 = pie.ring(dict(base, bot_send_screenshot=True))[pie.LEFT]
    assert ask4.get("halves") and "picture" not in ask4
    # A saved circle of eight read as four keeps what it can; "without picture" goes.
    saved = dict(base, bot_send_screenshot=True, pie_slots=["a", "", "", "", "b", pie.ASK_NOPIC_ID, pie.ASK_ID, ""])
    assert pie.slot_ids(saved) == ["a", "b", "", pie.ASK_ID]


def test_fit_slots_moves_what_would_fall_off():
    assert pie.fit_slots(["a", "", "b", ""], 6) == ["a", "", "b", "", "", ""]
    assert pie.fit_slots(["a", "", "b", "", "c", "d"], 4) == ["a", "c", "b", "d"]
    assert pie.fit_slots(["a", "b", "c", "d", "e", ""], 4) == ["a", "b", "c", "d"]


def test_arcs_of_a_narrow_place_span_a_quarter_and_hold_the_place():
    assert pie.arc_span(4) == 90 and pie.arc_span(8) == 90 and pie.arc_span(3) == 120
    n, seg = 8, 6                         # the place at 9 o'clock, 45 degrees wide
    r = pie.SUB_ZONE + 10
    at = lambda deg: (r * math.sin(math.radians(deg)), -r * math.cos(math.radians(deg)))
    # Its arcs reach from 225 to 315 degrees: 4 pieces of 22.5 degrees.
    assert pie.sub_for(*at(230), n, seg, 4) == 0 and pie.sub_for(*at(310), n, seg, 4) == 3
    changes = []
    t = pie.GestureTracker(changes.append)
    t.start(n, origin=(0, 0), subs={seg: 4})
    t.abs_move(-100, 0)                   # into the place
    assert t.segment == seg
    x, y = at(305)                        # out past the circle, beyond the place but on its arcs
    t.abs_move(x, y)
    assert t.segment == seg and t.path == [3]
