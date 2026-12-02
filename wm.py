"""The desktop Dictate runs on: which window has the focus, where the pointer
is, and how the circle can be drawn there.

get_backend() looks once at the platform and the session (XDG_SESSION_TYPE,
XDG_CURRENT_DESKTOP and the compositors' own variables) and returns the one
backend for this desktop. Every backend answers get_info() with a WMInfo and
names in overlay_kind how the circle is shown:

    "qt"   PieOverlay, a Qt window at the pointer (Windows, macOS, X11)
    "osd"  no circle; GNOME Shell's own OSD names the mode (GNOME Wayland)
    "none" no circle and no OSD

Backends that cannot read the window yet return an empty WMInfo. Nothing
here raises: a failed lookup gives empty fields and a log line.

Portions adapted from Kando (MIT), Copyright (c) Simon Schneegans
(the choice of backend in src/main/backends/index.ts).
"""
import ctypes
import os
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, replace
from pathlib import Path

import a11y_url
import core

CALL_TIMEOUT = 0.15     # seconds for any call to another program
MAX_SELECTION = 20_000  # characters of marked text that are kept


@dataclass(frozen=True)
class WMInfo:
    app_name: str = ""            # "firefox", "notepad": program name or window class
    window_title: str = ""
    pointer_x: int | None = None
    pointer_y: int | None = None
    selection: str = ""           # text marked in that window, where the desktop tells
    url: str = ""                 # browsers: the address of the tab in front (a11y_url.py)
    url_source: str = ""          # "document" (full) or "addressbar" (shortened)


class Backend:
    name = "none"
    overlay_kind = "none"
    can_grab = False      # whether active_window_id() gives a window Qt can photograph

    def get_info(self, deep: bool = True) -> WMInfo:
        """deep: also the browser address and marked text, where reading
        them costs more than the window title (Windows)."""
        return WMInfo()

    def active_window_id(self):
        """Native id of the focused window (X11 window, Windows HWND) for
        QScreen.grabWindow, or None."""
        return None

    def active_title(self) -> str:
        """Title of the focused window, cheaply (no browser address, no
        marked text): a browser's tabs share one window, its title tells
        them apart."""
        return ""


class WindowsBackend(Backend):
    name = "windows"
    overlay_kind = "qt"
    can_grab = True

    def active_window_id(self):
        try:
            return int(ctypes.windll.user32.GetForegroundWindow()) or None
        except Exception:
            return None

    def active_title(self) -> str:
        try:
            u = ctypes.windll.user32
            h = u.GetForegroundWindow()
            n = u.GetWindowTextLengthW(h) + 1
            buf = ctypes.create_unicode_buffer(n)
            u.GetWindowTextW(h, buf, n)
            return buf.value
        except Exception:
            return ""

    def get_info(self, deep: bool = True) -> WMInfo:
        try:
            from ctypes import wintypes
            u = ctypes.windll.user32
            k = ctypes.windll.kernel32
            h = u.GetForegroundWindow()
            n = u.GetWindowTextLengthW(h) + 1
            buf = ctypes.create_unicode_buffer(n)
            u.GetWindowTextW(h, buf, n)
            pid = wintypes.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            exe = ""
            ph = k.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
            if ph:
                try:
                    pbuf = ctypes.create_unicode_buffer(1024)
                    size = wintypes.DWORD(1024)
                    if k.QueryFullProcessImageNameW(ph, 0, pbuf, ctypes.byref(size)):
                        exe = Path(pbuf.value).stem
                finally:
                    k.CloseHandle(ph)
            pt = wintypes.POINT()
            x = y = None
            if u.GetCursorPos(ctypes.byref(pt)):
                x, y = pt.x, pt.y
            info = WMInfo(exe, buf.value, x, y)
        except Exception:
            core.log.exception("window lookup failed (windows)")
            return WMInfo()
        if not deep:
            return info
        # UI Automation: asking a Chromium browser switches on its
        # accessibility for a while, so only when the bot gets the context.
        import win_uia
        found = win_uia.lookup(h, pid.value, a11y_url.is_browser(exe))
        return replace(info, selection=found["marked"], url=found["url"],
                       url_source="addressbar" if found["url"] else "")


def program_name(pid) -> str:
    """Name of the program a Linux process runs: the file name of its first
    argument, as /proc/<pid>/comm cuts names at 15 characters
    ("gnome-terminal-" for gnome-terminal-server)."""
    try:
        argv0 = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0", 1)[0].decode(errors="replace")
        if argv0:
            return Path(argv0).name
        return Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        return ""


def parse_xdotool(out: str) -> WMInfo:
    """Output of `xdotool getactivewindow getwindowname getwindowpid
    getmouselocation --shell`: title, pid, then X=, Y=, SCREEN=, WINDOW=."""
    lines = out.splitlines()
    values = {}
    while lines and "=" in lines[-1] and lines[-1].split("=", 1)[0] in ("X", "Y", "SCREEN", "WINDOW"):
        key, val = lines.pop().split("=", 1)
        values[key] = val
    title = lines[0] if lines else ""
    pid = lines[1].strip() if len(lines) > 1 else ""
    app = program_name(pid) if pid.isdigit() else ""
    x, y = values.get("X", ""), values.get("Y", "")
    return WMInfo(app, title,
                  int(x) if x.lstrip("-").isdigit() else None,
                  int(y) if y.lstrip("-").isdigit() else None)


class X11Backend(Backend):
    name = "x11"
    overlay_kind = "qt"
    can_grab = True

    def active_window_id(self):
        if not shutil.which("xdotool"):
            return None
        try:
            out = subprocess.run(["xdotool", "getactivewindow"], capture_output=True, text=True,
                                 timeout=CALL_TIMEOUT).stdout.strip()
            return int(out) if out.isdigit() else None
        except Exception:
            return None

    def active_title(self) -> str:
        if not shutil.which("xdotool"):
            return ""
        try:
            return subprocess.run(["xdotool", "getactivewindow", "getwindowname"], capture_output=True,
                                  text=True, timeout=CALL_TIMEOUT).stdout.strip()
        except Exception:
            return ""

    def get_info(self, deep: bool = True) -> WMInfo:
        if not shutil.which("xdotool"):
            return WMInfo()
        try:
            # One call for everything: about 2 ms.
            out = subprocess.run(
                ["xdotool", "getactivewindow", "getwindowname", "getwindowpid", "getmouselocation", "--shell"],
                capture_output=True, text=True, timeout=CALL_TIMEOUT).stdout
            info = parse_xdotool(out)
        except Exception:
            core.log.exception("window lookup failed (x11)")
            return WMInfo()
        pid = self._active_pid(out)
        url, source = ("", "")
        if a11y_url.is_browser(info.app_name):
            url, source = a11y_url.browser_url(pid, info.window_title)
        selection = self._primary_selection(pid)
        if selection and a11y_url.is_browser(info.app_name) and not marked_here(info.window_title):
            # Marked on another page or tab of the browser: X11 still hands it out.
            core.log.info("marked text left out: it was marked on another page (%d chars)", len(selection))
            selection = ""
        return replace(info, selection=selection, url=url, url_source=source)

    @staticmethod
    def _active_pid(out: str):
        lines = out.splitlines()
        return int(lines[1]) if len(lines) > 1 and lines[1].strip().isdigit() else None

    @staticmethod
    def _primary_selection(active_pid) -> str:
        """The X11 PRIMARY selection: what is marked right now, no copying
        needed. X11 keeps the last marking of any program, so text marked in
        a terminal would travel with a question asked in the browser; it is
        only kept when the program that owns it is the focused one."""
        if active_pid is None or selection_owner_pid() != active_pid:
            return ""
        if not shutil.which("xclip"):
            return ""
        try:
            r = subprocess.run(["xclip", "-o", "-selection", "primary"],
                               capture_output=True, timeout=CALL_TIMEOUT)
            return r.stdout.decode("utf-8", errors="replace")[:MAX_SELECTION] if r.returncode == 0 else ""
        except Exception:
            return ""


# X11 keeps a program's last marking until it marks something else, so text
# marked on one page of the browser is still "marked" on the next page or in
# another tab. watch_marking() notes the title of the window in front each
# time something is marked; None while nothing is known.
_marked_in = None
_watching = False


def marked_here(title: str) -> bool:
    """Whether the text marked now was marked in the window that has this
    title (the same page and tab of a browser). True when unknown."""
    return _marked_in is None or _marked_in.strip() == (title or "").strip()


def watch_marking():
    """X11: from now on note the title of the focused window whenever a
    program takes the PRIMARY selection (XFixes), in a thread of its own."""
    global _watching
    if _watching:
        return
    _watching = True
    threading.Thread(target=_watch_marking, name="marking", daemon=True).start()


def _watch_marking():
    global _marked_in
    try:
        from Xlib import X, Xatom, display
        from Xlib.ext import xfixes
        d = display.Display()
        if not d.has_extension("XFIXES"):
            return
        d.xfixes_query_version()
        root = d.screen().root
        d.xfixes_select_selection_input(root, Xatom.PRIMARY, xfixes.XFixesSetSelectionOwnerNotifyMask)
        active, name, utf8 = (d.intern_atom(n) for n in ("_NET_ACTIVE_WINDOW", "_NET_WM_NAME", "UTF8_STRING"))
    except Exception as e:  # noqa: BLE001 — marked text is then kept as before
        core.log.info("not watching where text is marked: %s", e)
        return
    while True:
        try:
            e = d.next_event()
        except Exception as err:  # noqa: BLE001 — the X connection is gone
            core.log.info("stopped watching where text is marked: %s", err)
            _marked_in = None
            return
        try:
            if (e.type, getattr(e, "sub_code", None)) != d.extension_event.SetSelectionOwnerNotify:
                continue
            prop = root.get_full_property(active, X.AnyPropertyType)
            win = d.create_resource_object("window", int(prop.value[0])) if prop and len(prop.value) else None
            title = ""
            if win is not None:
                got = win.get_full_property(name, utf8)
                title = got.value.decode("utf-8", "replace") if got else (win.get_wm_name() or "")
            _marked_in = title if isinstance(title, str) else str(title)
        except Exception:  # noqa: BLE001
            core.log.debug("marking watch", exc_info=True)
            _marked_in = None


def selection_owner_pid():
    """Process id of the program that owns the X11 PRIMARY selection, or
    None: from the owner window's _NET_WM_PID, else from the X server's own
    record of the client (XRes extension)."""
    try:
        from Xlib import X, Xatom, display
        d = display.Display()
        try:
            owner = d.get_selection_owner(Xatom.PRIMARY)
            if not owner or owner == X.NONE:
                return None
            prop = owner.get_full_property(d.intern_atom("_NET_WM_PID"), Xatom.CARDINAL)
            if prop and len(prop.value):
                return int(prop.value[0])
            if d.has_extension("X-Resource"):
                from Xlib.ext import res
                ids = d.res_query_client_ids([{"client": owner.id, "mask": res.LocalClientPIDMask}])
                for cid in ids.ids:
                    if cid.value:
                        return int(cid.value[0])
            return None
        finally:
            d.close()
    except Exception:
        core.log.debug("selection owner lookup failed", exc_info=True)
        return None


class MacBackend(Backend):
    name = "macos"
    overlay_kind = "qt"


class GnomeWaylandBackend(Backend):
    name = "gnome-wayland"
    overlay_kind = "osd"


class WaylandBackend(Backend):
    """A Wayland desktop without its own backend yet (KDE, Hyprland, niri,
    Sway, others). name says which one was found."""
    overlay_kind = "none"

    def __init__(self, name="wayland"):
        self.name = name


def detect(env=None, platform=None) -> str:
    """The name of the backend for this platform and session."""
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    if platform == "win32":
        return "windows"
    if platform == "darwin":
        return "macos"
    session = (env.get("XDG_SESSION_TYPE") or "").lower()
    desktops = [d for d in (env.get("XDG_CURRENT_DESKTOP") or "").lower().split(":") if d]
    if session not in ("x11", "wayland"):
        # tty or unset (started outside a desktop session): go by the displays.
        session = "wayland" if env.get("WAYLAND_DISPLAY") else "x11" if env.get("DISPLAY") else ""
    if session == "x11":
        return "x11"
    if session != "wayland":
        return "none"
    if "gnome" in desktops or "unity" in desktops:
        return "gnome-wayland"
    if "kde" in desktops:
        return "kde-wayland"
    if "hyprland" in desktops or env.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "hyprland"
    if "niri" in desktops or env.get("NIRI_SOCKET"):
        return "niri"
    if "sway" in desktops or env.get("SWAYSOCK"):
        return "sway"
    return "wayland"


_BACKENDS = {
    "windows": WindowsBackend,
    "macos": MacBackend,
    "x11": X11Backend,
    "gnome-wayland": GnomeWaylandBackend,
    "none": Backend,
}

_backend = None


def make_backend(name: str) -> Backend:
    cls = _BACKENDS.get(name)
    return cls() if cls else WaylandBackend(name)


def get_backend() -> Backend:
    """The backend for this desktop, chosen on the first call."""
    global _backend
    if _backend is None:
        _backend = make_backend(detect())
        core.log.info("desktop backend: %s (circle: %s)", _backend.name, _backend.overlay_kind)
        if _backend.name == "x11":
            watch_marking()
    return _backend
