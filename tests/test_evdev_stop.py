import time

import pytest

pytest.importorskip("grp", reason="the evdev listener is Linux only")

import evdev_listener  # noqa: E402


def test_stop_ends_the_reader_at_once(monkeypatch):
    lst = evdev_listener.Listener()
    monkeypatch.setattr(evdev_listener, "_find_keyboards", lambda: [])
    lst._devices = []
    import os
    import threading
    lst._stop_r, lst._stop_w = os.pipe()
    lst._thread = threading.Thread(target=lst._run, daemon=True)
    lst._thread.start()
    t = time.monotonic()
    lst.stop()
    assert not lst._thread.is_alive() and time.monotonic() - t < 0.5
