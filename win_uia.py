"""Windows: the browser address and the marked text, read through UI
Automation (the accessibility interface every Windows program answers). The
Windows side of what a11y_url.py and the X11 PRIMARY selection do on Linux;
context for "Ask your bot".

    browser_url(hwnd)     the text of the browser's address bar: Chromium
                          browsers (Chrome, Edge, Brave, Vivaldi, Opera) name it
                          by class "OmniboxViewViews", Firefox by the id
                          "urlbar-input". Shortened like the bar shows it
                          ("github.com/x/y"); skipped while it has the focus
                          (then it holds what is being typed). The web page
                          itself is never walked.
    selection(pid)        the text marked in the focused control, when that
                          control belongs to the program in front (pid) and
                          offers the text pattern (edit fields, Word, browsers)

No comtypes: the few COM calls go straight through the interfaces' tables
(UIAutomationClient.h), so nothing has to be generated in a frozen build.
Every lookup runs in its own thread with a deadline; a failure or a late
answer gives "" and a debug line, never an exception.
"""
import ctypes
import threading
import time

import core

DEADLINE = 0.5            # seconds for the whole lookup
MAX_NODES = 600           # elements visited looking for the address bar
MAX_SELECTION = 20_000

CLSID_CUIAutomation = "{FF48DBA4-60EF-4201-AA87-54103EEF594E}"
IID_IUIAutomation = "{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}"
IID_ValuePattern = "{A94CD8B1-0844-4CD6-9D2D-640537AB39E9}"
IID_TextPattern = "{32EBA289-3583-42C9-9C59-3B6D9A1E9B6A}"
UIA_ValuePatternId, UIA_TextPatternId = 10002, 10014
UIA_DocumentControlTypeId = 50030
OMNIBOX_CLASS, FIREFOX_URLBAR_ID = "OmniboxViewViews", "urlbar-input"

# Places in the interfaces' method tables (IUnknown takes 0-2).
AUTO_ElementFromHandle, AUTO_GetFocusedElement, AUTO_ControlViewWalker = 6, 8, 14
EL_GetCurrentPatternAs, EL_ProcessId, EL_ControlType = 14, 20, 21
EL_HasKeyboardFocus, EL_AutomationId, EL_ClassName = 26, 29, 30
WALK_FirstChild, WALK_NextSibling = 4, 6
VALUE_CurrentValue = 4
TEXT_GetSelection = 5
RANGES_Length, RANGES_GetElement = 3, 4
RANGE_GetText = 12


class _Late(Exception):
    pass


class GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort),
                ("d", ctypes.c_ubyte * 8)]


def _guid(text):
    g = GUID()
    hr = ctypes.windll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(g))
    if hr != 0:
        raise OSError(f"CLSIDFromString {hr:#x}")
    return g


class _Com:
    """One UI Automation client for one lookup, on the calling thread."""

    def __init__(self, end):
        self.end = end
        self.held = []                 # every pointer to release at the end
        self.ole = ctypes.windll.ole32
        self.oleaut = ctypes.windll.oleaut32
        self.oleaut.SysStringLen.restype = ctypes.c_uint
        self.oleaut.SysStringLen.argtypes = [ctypes.c_void_p]
        self.oleaut.SysFreeString.argtypes = [ctypes.c_void_p]
        hr = self.ole.CoInitializeEx(None, 0)          # COINIT_MULTITHREADED
        self.uninit = hr in (0, 1)                    # S_OK, S_FALSE
        out = ctypes.c_void_p()
        hr = self.ole.CoCreateInstance(ctypes.byref(_guid(CLSID_CUIAutomation)), None, 1,  # INPROC_SERVER
                                       ctypes.byref(_guid(IID_IUIAutomation)), ctypes.byref(out))
        if hr != 0 or not out.value:
            self.close()
            raise OSError(f"CoCreateInstance(CUIAutomation) {hr & 0xFFFFFFFF:#x}")
        self.auto = self._keep(out.value)

    def _keep(self, ptr):
        self.held.append(ptr)
        return ptr

    def call(self, ptr, index, *args):
        """Method index of the object at ptr; args are (ctype, value) pairs."""
        if time.monotonic() > self.end:
            raise _Late()
        table = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *(t for t, _ in args))
        hr = proto(table[index])(ptr, *(v for _, v in args))
        if hr < 0:
            raise OSError(f"method {index}: {hr & 0xFFFFFFFF:#x}")

    def obj(self, ptr, index, *args):
        """A method whose last argument hands back an object (None for none)."""
        out = ctypes.c_void_p()
        self.call(ptr, index, *args, (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(out)))
        return self._keep(out.value) if out.value else None

    def int(self, ptr, index, *args):
        out = ctypes.c_int()
        self.call(ptr, index, *args, (ctypes.POINTER(ctypes.c_int), ctypes.byref(out)))
        return out.value

    def text(self, ptr, index, *args):
        out = ctypes.c_void_p()
        self.call(ptr, index, *args, (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(out)))
        if not out.value:
            return ""
        try:
            return ctypes.wstring_at(out.value, self.oleaut.SysStringLen(out.value))
        finally:
            self.oleaut.SysFreeString(out.value)

    def pattern(self, element, pattern_id, iid):
        g = _guid(iid)
        return self.obj(element, EL_GetCurrentPatternAs, (ctypes.c_int, pattern_id),
                        (ctypes.POINTER(GUID), ctypes.byref(g)))

    def close(self):
        for ptr in reversed(self.held):
            try:
                table = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
                ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(ptr)   # Release
            except Exception:
                pass
        self.held = []
        if self.uninit:
            self.ole.CoUninitialize()
            self.uninit = False

    # --- the two lookups ---------------------------------------------------------
    def address_bar(self, hwnd):
        root = self.obj(self.auto, AUTO_ElementFromHandle, (ctypes.c_void_p, hwnd))
        walker = self.obj(self.auto, AUTO_ControlViewWalker)
        if not root or not walker:
            return ""
        queue, seen = [root], 0
        while queue and seen < MAX_NODES:
            el = queue.pop(0)
            seen += 1
            if self.text(el, EL_ClassName) == OMNIBOX_CLASS or self.text(el, EL_AutomationId) == FIREFOX_URLBAR_ID:
                if self.int(el, EL_HasKeyboardFocus):
                    return ""             # the user is typing in it: not an address yet
                value = self.pattern(el, UIA_ValuePatternId, IID_ValuePattern)
                text = self.text(value, VALUE_CurrentValue).strip() if value else ""
                return text if text and " " not in text and "." in text else ""
            if self.int(el, EL_ControlType) == UIA_DocumentControlTypeId:
                continue                  # the web page: never walked
            child = self.obj(walker, WALK_FirstChild, (ctypes.c_void_p, el))
            while child:
                queue.append(child)
                child = self.obj(walker, WALK_NextSibling, (ctypes.c_void_p, child))
        return ""

    def marked_text(self, pid):
        el = self.obj(self.auto, AUTO_GetFocusedElement)
        if not el or (pid and self.int(el, EL_ProcessId) != pid):
            return ""
        tp = self.pattern(el, UIA_TextPatternId, IID_TextPattern)
        if not tp:
            return ""
        ranges = self.obj(tp, TEXT_GetSelection)
        if not ranges:
            return ""
        parts = []
        for i in range(min(self.int(ranges, RANGES_Length), 20)):
            r = self.obj(ranges, RANGES_GetElement, (ctypes.c_int, i))
            if r:
                parts.append(self.text(r, RANGE_GetText, (ctypes.c_int, MAX_SELECTION)))
        return "\n".join(p for p in parts if p)[:MAX_SELECTION]


def lookup(hwnd, pid, want_url, deadline=DEADLINE):
    """(address bar text, marked text) for the window hwnd of process pid;
    "" for anything not found in time."""
    result = {"url": "", "marked": ""}
    end = time.monotonic() + deadline

    def work():
        com = None
        try:
            com = _Com(end)
            for key, fn in (("marked", lambda: com.marked_text(pid)),
                            ("url", lambda: com.address_bar(hwnd) if want_url else "")):
                try:
                    result[key] = fn()
                except _Late:
                    core.log.debug("windows ui automation: %s too late", key)
                    return
                except Exception:
                    core.log.debug("windows ui automation: %s failed", key, exc_info=True)
        except Exception:
            core.log.debug("windows ui automation failed", exc_info=True)
        finally:
            if com is not None:
                com.close()

    # Its own thread: a program that hangs can hold a UI Automation call for
    # seconds; the caller goes on with what came back in time.
    t = threading.Thread(target=work, name="uia", daemon=True)
    t.start()
    t.join(deadline + 0.1)
    return dict(result)
