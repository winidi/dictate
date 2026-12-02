"""The address of the browser tab in front, read from the desktop's
accessibility layer (AT-SPI over D-Bus, Linux). Used as context for
"Ask your bot".

Two sources, in this order:
    document   the page's own address (Document "URI" in Chromium, "DocURL"
               in Firefox): full, but only there when the browser already
               builds its web accessibility tree
    addressbar the text of the address bar: shortened ("github.com/x/y"),
               skipped while it has the focus (then it holds what is typed)

Nothing here calls GetAttributes or GetRelationSet: in Chromium those switch
on web accessibility for the whole browser process until it restarts, which
costs CPU and memory in every tab. Debian/Ubuntu start every browser with
QT_ACCESSIBILITY=1 (at-spi2-core), so Chromium-based browsers answer without
any setting; Firefox needs accessibility.force_disabled = -1.

Every call has a short timeout and the whole lookup a deadline; any failure
gives ("", "") and a debug line, never an exception.
"""
import threading
import time

import core

BROWSERS = {"brave", "brave-browser", "chrome", "google-chrome", "chromium", "chromium-browser",
            "msedge", "microsoft-edge", "vivaldi", "vivaldi-bin", "opera", "firefox", "firefox-bin"}

ROOT = "/org/a11y/atspi/accessible/root"
ROLE_DOCUMENT_FRAME, ROLE_ENTRY, ROLE_DOCUMENT_WEB = 82, 79, 95
STATE_ACTIVE, STATE_FOCUSED, STATE_SHOWING = 1, 12, 25
CALL_MS = 50
DEADLINE = 0.12

_lock = threading.Lock()
_bus = None


def is_browser(app_name: str) -> bool:
    return (app_name or "").lower() in BROWSERS


def _qt():
    from PyQt6.QtCore import QMetaType
    from PyQt6.QtDBus import QDBus, QDBusArgument, QDBusConnection, QDBusMessage
    return QMetaType, QDBus, QDBusArgument, QDBusConnection, QDBusMessage


class _Deadline(Exception):
    pass


class _A11y:
    def __init__(self):
        QMetaType, QDBus, QDBusArgument, QDBusConnection, QDBusMessage = _qt()
        self.QDBus, self.QDBusArgument, self.QDBusMessage, self.QMetaType = QDBus, QDBusArgument, QDBusMessage, QMetaType
        rep = QDBusConnection.sessionBus().call(
            QDBusMessage.createMethodCall("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress"),
            QDBus.CallMode.Block, CALL_MS)
        if rep.type() != QDBusMessage.MessageType.ReplyMessage:
            raise RuntimeError("no accessibility bus")
        self.bus = QDBusConnection.connectToBus(rep.arguments()[0], "brepper-a11y")
        if not self.bus.isConnected():
            raise RuntimeError("accessibility bus not reachable")
        self.end = 0.0

    def call(self, dest, path, iface, method, *args):
        if time.monotonic() > self.end:
            raise _Deadline()
        m = self.QDBusMessage.createMethodCall(dest, path, iface, method)
        if args:
            m.setArguments(list(args))
        rep = self.bus.call(m, self.QDBus.CallMode.Block, CALL_MS)
        if rep.type() != self.QDBusMessage.MessageType.ReplyMessage:
            raise RuntimeError(f"{method}: {rep.errorMessage()}")
        return rep.arguments()

    def prop(self, dest, path, iface, name):
        return self.call(dest, path, "org.freedesktop.DBus.Properties", "Get", iface, name)[0]

    def state(self, dest, path):
        words = self.call(dest, path, "org.a11y.atspi.Accessible", "GetState")[0]
        return int(words[0]) & 0xFFFFFFFF | (int(words[1]) & 0xFFFFFFFF) << 32 if len(words) > 1 else int(words[0])

    def rule(self, states, roles):
        """An AT-SPI MatchRule (aiia{ss}iaiiasib): all states, any role."""
        I, S, B = (self.QMetaType.Type.Int.value, self.QMetaType.Type.QString.value,
                   self.QMetaType.Type.Bool.value)

        def bits(vals, words):
            w = [0] * words
            for v in vals:
                w[v // 32] |= 1 << (v % 32)
            return [x - 2**32 if x >= 2**31 else x for x in w]
        r = self.QDBusArgument()
        r.beginStructure()
        r.beginArray(self.QMetaType(I))
        for x in bits(states, 2):
            r.add(x, I)
        r.endArray()
        r.add(1, I)                                  # states: all of them
        r.beginMap(self.QMetaType(S), self.QMetaType(S))
        r.endMap()
        r.add(1, I)
        r.beginArray(self.QMetaType(I))
        for x in bits(roles, 4):
            r.add(x, I)
        r.endArray()
        r.add(2, I)                                  # roles: any of them
        r.beginArray(self.QMetaType(S))
        r.endArray()
        r.add(1, I)
        r.add(False, B)
        r.endStructure()
        return r

    def matches(self, dest, path, states, roles, count):
        sort = self.QDBusArgument()
        sort.add(1, self.QMetaType.Type.UInt.value)  # CANONICAL; 0 (INVALID) silently returns nothing
        return self.call(dest, path, "org.a11y.atspi.Collection", "GetMatches",
                         self.rule(states, roles), sort, count, True)[0]

    def app_for_pid(self, pid):
        # Match the bus names' process ids at the bus daemon: asking each
        # application for its name would wait on slow ones (LibreOffice: 360 ms).
        for bus_name, _ in self.call("org.a11y.atspi.Registry", ROOT, "org.a11y.atspi.Accessible", "GetChildren")[0]:
            try:
                if self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                             "GetConnectionUnixProcessID", bus_name)[0] == pid:
                    return bus_name
            except RuntimeError:
                continue
        return None

    def frame(self, app, title):
        frames = self.call(app, ROOT, "org.a11y.atspi.Accessible", "GetChildren")[0]
        for _, path in frames:          # the frame named like the X11 window, else the active one
            if title and self.prop(app, path, "org.a11y.atspi.Accessible", "Name") == title:
                return path
        for _, path in frames:
            if self.state(app, path) & (1 << STATE_ACTIVE):
                return path
        return None

    def url(self, pid, title):
        app = self.app_for_pid(pid)
        frame = self.frame(app, title) if app else None
        if not frame:
            return "", ""
        for dest, path in self.matches(app, frame, [STATE_SHOWING], [ROLE_DOCUMENT_WEB, ROLE_DOCUMENT_FRAME], 4):
            for key in ("URI", "DocURL"):
                try:
                    v = self.call(dest, path, "org.a11y.atspi.Document", "GetAttributeValue", key)[0]
                except RuntimeError:
                    v = ""
                if v:
                    return v, "document"
        for dest, path in self.matches(app, frame, [STATE_SHOWING], [ROLE_ENTRY], 3):
            if self.state(dest, path) & (1 << STATE_FOCUSED):
                return "", ""           # the user is typing in it: not an address yet
            n = self.prop(dest, path, "org.a11y.atspi.Text", "CharacterCount")
            text = self.call(dest, path, "org.a11y.atspi.Text", "GetText", 0, int(n))[0].strip()
            if text and " " not in text and "." in text:
                return text, "addressbar"
        return "", ""


def browser_url(pid, title="", deadline=DEADLINE):
    """(url, source) of the tab in front of the browser process pid, or
    ("", "")."""
    global _bus
    if not pid:
        return "", ""
    with _lock:
        try:
            if _bus is None:
                _bus = _A11y()
            _bus.end = time.monotonic() + deadline
            return _bus.url(int(pid), title)
        except _Deadline:
            core.log.debug("browser url: deadline passed")
        except Exception:
            core.log.debug("browser url lookup failed", exc_info=True)
            _bus = None              # reconnect next time
        return "", ""
