"""win_uia.py on a real Windows desktop: marked text in another program's
edit field, and the address bar of a real browser window."""
import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not sys.platform.startswith("win"), reason="UI Automation is Windows")

FIELD = (
    "import time, ctypes\n"
    "from PyQt6.QtWidgets import QApplication, QLineEdit\n"
    "a = QApplication([])\n"
    "e = QLineEdit('keep this marked part')\n"
    "e.resize(320, 40); e.show(); e.activateWindow(); e.raise_(); e.setFocus()\n"
    "e.setSelection(10, 6)\n"
    "for _ in range(20): a.processEvents(); time.sleep(0.05)\n"
    "ctypes.windll.user32.SetForegroundWindow(int(e.winId()))\n"
    "print(int(e.winId()), flush=True)\n"
    "for _ in range(300): a.processEvents(); time.sleep(0.05)\n")


def _foreground():
    return int(ctypes.windll.user32.GetForegroundWindow() or 0)


def test_the_marked_text_of_another_programs_field():
    import win_uia
    proc = subprocess.Popen([sys.executable, "-c", FIELD], stdout=subprocess.PIPE, text=True,
                            env={**os.environ, "QT_QPA_PLATFORM": "windows"})
    try:
        hwnd = int(proc.stdout.readline())
        # Without the focus (a CI desktop may refuse to hand it over) the
        # selection is read from the field itself: the same COM calls.
        com = win_uia._Com(time.monotonic() + 5)
        try:
            root = com.obj(com.auto, win_uia.AUTO_ElementFromHandle, (ctypes.c_void_p, hwnd))
            tp = com.pattern(root, win_uia.UIA_TextPatternId, win_uia.IID_TextPattern)
            assert tp, "the field offers no text pattern"
            ranges = com.obj(tp, win_uia.TEXT_GetSelection)
            assert com.int(ranges, win_uia.RANGES_Length) == 1
            r = com.obj(ranges, win_uia.RANGES_GetElement, (ctypes.c_int, 0))
            assert com.text(r, win_uia.RANGE_GetText, (ctypes.c_int, 100)) == "marked"
            assert com.text(root, win_uia.EL_ClassName) == "QLineEdit"
        finally:
            com.close()
        if _foreground() == hwnd:
            found = win_uia.lookup(hwnd, proc.pid, want_url=False, deadline=3)
            assert found["marked"] == "marked"
            # Another program in front: its marked text is not taken.
            assert win_uia.lookup(hwnd, proc.pid + 1, want_url=False, deadline=3)["marked"] == ""
    finally:
        proc.kill()


EDGE = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe"


def _window_with_title(part):
    u = ctypes.windll.user32
    found = []
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def each(h, _):
        n = u.GetWindowTextLengthW(h)
        if n and u.IsWindowVisible(h):
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(h, buf, n + 1)
            if part in buf.value:
                found.append(h)
        return True
    u.EnumWindows(proto(each), None)
    return found[0] if found else None


@pytest.mark.skipif(not EDGE.exists(), reason="no Edge on this machine")
def test_the_address_bar_of_a_real_browser(tmp_path):
    import win_uia
    page = tmp_path / "page.html"
    page.write_text("<title>Brepper UIA test</title><p>Hello</p>", encoding="utf-8")
    proc = subprocess.Popen([str(EDGE), "--no-first-run", "--no-default-browser-check", "--new-window",
                             f"--user-data-dir={tmp_path / 'profile'}", page.as_uri()])
    try:
        hwnd, end = None, time.monotonic() + 30
        while hwnd is None and time.monotonic() < end:
            time.sleep(0.5)
            hwnd = _window_with_title("Brepper UIA test")
        assert hwnd, "Edge showed no window"
        url = ""
        for _ in range(10):       # the toolbar may still be building
            url = win_uia.lookup(hwnd, 0, want_url=True, deadline=3)["url"]
            if url:
                break
            time.sleep(0.5)
        assert "page.html" in url, url
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
