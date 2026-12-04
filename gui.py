#!/usr/bin/env python3
"""Dictate GUI — PyQt6 tray app for voice dictation (Linux, Windows, macOS)."""
import math
import os
import re
import struct
import subprocess
import sys
import threading
import time
from datetime import datetime

# pythonw.exe, which the Windows Start Menu shortcut uses, starts without a
# console: sys.stdout and sys.stderr are None, and anything that prints fails.
# The model downloads did ("'NoneType' object has no attribute 'write'" from
# huggingface_hub's progress bar, issue #20). Send such output nowhere instead.
for _stream in ("stdout", "stderr"):
    if getattr(sys, _stream) is None:
        setattr(sys, _stream, open(os.devnull, "w", encoding="utf-8"))

import numpy as np
from PyQt6 import sip
from PyQt6.QtCore import QBuffer, QIODevice, QPoint, QRect, Qt, QObject, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import (QAction, QColor, QCursor, QDesktopServices, QFont, QFontMetrics, QGuiApplication, QIcon,
                         QImage, QPainter, QPixmap)
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog,
    QDialogButtonBox, QDoubleSpinBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QRadioButton, QScrollArea, QSizePolicy, QSpinBox, QSystemTrayIcon, QTableWidget,
    QTableWidgetItem, QTabWidget, QTextBrowser, QTextEdit, QVBoxLayout, QWidget,
)
from pynput import keyboard, mouse

import answer
import bot
import device_link
import capslock
import conversations
import core
import history
import i18n
import phone_link
import pie
import polish
import star_ask
import store_consent
import theme
import updater
import wm
from i18n import tr

# Arrow keys choose a pie-menu mode while the hotkey is held.
ARROW_KEYS = {keyboard.Key.up: "up", keyboard.Key.down: "down",
              keyboard.Key.left: "left", keyboard.Key.right: "right"}

# Esc while a recording runs throws the recording away. On Windows the Esc
# then stops at Dictate's keyboard hook, so the program being dictated into
# does not also act on it (close a dialog, discard a draft). evdev and the
# X11/macOS pynput backends only listen: there the program gets it as well.
ESC = keyboard.Key.esc

# Keys that make no sense for "paste last" / "copy last" on their own:
# modifiers are half of every shortcut.
MODIFIER_KEYS = ("ctrl", "ctrl_l", "ctrl_r", "alt", "alt_l", "alt_r", "shift", "super", "caps_lock")

# Presses that never cancel a recording: Super and Shift. HP's Copilot key is
# a firmware macro that presses both before the key itself, and neither is a
# deliberate "other key" on its own. A letter, Ctrl+C or a mouse click still
# cancels as before. (Checked after the hotkey itself, so Shift and Super
# keep working as hotkeys.)
TOLERATED_KEYS = frozenset(core.KEY_MAP["super"]) | frozenset(core.KEY_MAP["shift"])

SILENT_PEAK = 300    # out of 32768; below this a recording is silence, speech is in the thousands
TOO_SHORT_S = 0.5    # a recording shorter than this cannot hold a word

PROGRESS_STEPS = 1000   # progress bar resolution (0.1 %)

PHONE_START_TRIES = 10  # automatic start of phone access: tries ...
PHONE_RETRY_S = 20      # ... this far apart, while Tailscale comes up after login


def _show_fraction(bar, fraction):
    """fraction 0..1 fills the bar; None makes it a busy indicator."""
    if fraction is None:
        bar.setRange(0, 0)
    else:
        bar.setRange(0, PROGRESS_STEPS)
        bar.setValue(int(fraction * PROGRESS_STEPS))


BTN_LEFT = 272     # evdev's code of the left mouse button
BTN_MIDDLE = 274   # evdev's code of the middle mouse button
MAX_SOURCES = 5    # windows one question can carry: the ones double-clicked while asking
STRIP_MARGIN = 40  # px around the strip of windows where the circle stays open


def is_left_click(k) -> bool:
    """The left mouse button, from pynput or from evdev."""
    return k == ("mouse", "left") or getattr(k, "code", None) == BTN_LEFT


def is_middle_click(k) -> bool:
    """The middle mouse button, from pynput or from evdev."""
    return k == ("mouse", "middle") or getattr(k, "code", None) == BTN_MIDDLE


def route_key(k, target_keys, recording, pie_active=False, paste_keys=(), copy_keys=()):
    """What a key press means to Dictate: "hotkey", "cancel" (Esc during a
    recording), "tolerated", "arrow" (pie-menu choice), "click" (the left
    button while the circle is open: another window, nothing cancelled),
    "add_window" (the middle button while the circle is open: one more
    window for the question), "paste_last",
    "copy_last" (only while nothing is recorded) or "other"."""
    if k in target_keys:
        return "hotkey"
    if k == ESC and recording:
        return "cancel"
    if k in TOLERATED_KEYS:
        return "tolerated"
    if pie_active and k in ARROW_KEYS:
        return "arrow"
    if pie_active and recording and is_left_click(k):
        return "click"
    if pie_active and recording and is_middle_click(k):
        return "add_window"
    if not recording and k in paste_keys:
        return "paste_last"
    if not recording and k in copy_keys:
        return "copy_last"
    return "other"


# Windows low-level keyboard hook values (KBDLLHOOKSTRUCT, window messages).
VK_ESCAPE = 0x1B
WM_KEYDOWN, WM_SYSKEYDOWN = 0x0100, 0x0104
LLKHF_INJECTED = 0x10


class PynputListener:
    """Global hotkey listener on pynput: a keyboard hook plus a mouse hook, so
    the thumb buttons work as hotkeys and any click while the hotkey is held
    cancels the recording, the same as with evdev. Windows uses low-level
    hooks here, macOS the event tap, X11 XRecord.

    swallow_esc() -> bool says whether an Esc belongs to Dictate right now
    (a recording runs). On Windows such an Esc is handed to on_press and
    kept from every other program; elsewhere it passes through as usual."""

    _BUTTONS = {
        getattr(mouse.Button, name): sentinel
        for name, sentinel in (
            ("x1", ("mouse", "x1")),
            ("x2", ("mouse", "x2")),
            ("button8", ("mouse", "x1")),   # X11 names for the same buttons
            ("button9", ("mouse", "x2")),
            ("left", ("mouse", "left")),
            ("right", ("mouse", "right")),
            ("middle", ("mouse", "middle")),
        )
        if getattr(mouse.Button, name, None) is not None
    }

    def __init__(self, on_press, on_release, on_move=None, swallow_esc=None):
        core.pin_mac_keyboard_layout()   # macOS: before pynput's thread asks for it (core.py)
        self.track_motion = False        # set while the hotkey is held
        self._on_press, self._on_release = on_press, on_release
        self._swallow_esc = swallow_esc
        self._esc_swallowed = False
        kw = {}
        # Only the real Windows backend knows the filter (the dummy one of
        # the tests refuses platform options).
        if swallow_esc is not None and keyboard.Listener.__module__.endswith("_win32"):
            kw["win32_event_filter"] = self._win32_filter
        self._kb = keyboard.Listener(on_press=on_press, on_release=on_release, **kw)
        self._kb.daemon = True
        self._suppress = getattr(self._kb, "suppress_event", None)

        def on_click(x, y, button, pressed):
            key = self._BUTTONS.get(button)
            if key is None:
                return
            cb = on_press if pressed else on_release
            cb(key)

        def on_mouse_move(x, y):
            if self.track_motion and on_move:
                on_move("abs", x, y)

        self._mouse = mouse.Listener(on_click=on_click, on_move=on_mouse_move)
        self._mouse.daemon = True

    def _win32_filter(self, msg, data):
        """Runs in the hook for every key. An Esc that cancels a recording
        (with its auto-repeats and its release) goes to our callbacks only;
        self._suppress raises, which makes the hook drop the event."""
        if data.vkCode != VK_ESCAPE or data.flags & LLKHF_INJECTED:
            return True
        if msg in (WM_KEYDOWN, WM_SYSKEYDOWN):
            if not self._esc_swallowed:
                if not self._swallow_esc():
                    return True
                self._esc_swallowed = True
                self._on_press(ESC)
        elif self._esc_swallowed:
            self._esc_swallowed = False
            self._on_release(ESC)
        else:
            return True
        self._suppress()
        return False

    def start(self):
        self._kb.start()
        self._mouse.start()

    def stop(self):
        for l in (self._kb, self._mouse):
            try:
                l.stop()
            except Exception:
                pass


def _make_listener(on_press, on_release, on_move=None, swallow_esc=None):
    """Linux: prefer evdev (works on Wayland+Xorg), fall back to pynput.
    Windows/macOS: pynput straight away, there is no /dev/input."""
    if core.IS_LINUX:
        try:
            import evdev_listener
            l = evdev_listener.Listener(on_press=on_press, on_release=on_release, on_move=on_move)
            l.start()
            core.log.info("keyboard listener: evdev")
            return l
        except Exception as e:
            core.log.warning("evdev unavailable (%s); falling back to pynput", e)
    l = PynputListener(on_press, on_release, on_move, swallow_esc)
    l.start()
    core.log.info("keyboard listener: pynput")
    return l


def grab_hwnd(hwnd):
    """Windows: a picture of a window as it is drawn, browsers included.
    Qt's grabWindow copies the window's device context, which is black for
    windows drawn by the graphics card (Chrome, Edge, Brave, Electron);
    PrintWindow with PW_RENDERFULLCONTENT asks the window to render itself.
    Returns a QImage, or None."""
    import ctypes
    from ctypes import wintypes
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    H = ctypes.c_void_p
    user32.GetDC.restype = H
    user32.GetDC.argtypes = [H]
    user32.ReleaseDC.argtypes = [H, H]
    user32.GetWindowRect.argtypes = [H, ctypes.POINTER(wintypes.RECT)]
    user32.PrintWindow.argtypes = [H, H, wintypes.UINT]
    gdi32.CreateCompatibleDC.restype = H
    gdi32.CreateCompatibleDC.argtypes = [H]
    gdi32.CreateCompatibleBitmap.restype = H
    gdi32.CreateCompatibleBitmap.argtypes = [H, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.restype = H
    gdi32.SelectObject.argtypes = [H, H]
    gdi32.DeleteObject.argtypes = [H]
    gdi32.DeleteDC.argtypes = [H]
    gdi32.GetDIBits.argtypes = [H, H, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    def failed(step):
        core.log.debug("window picture: %s failed (error %d)", step, ctypes.GetLastError())
        return None

    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return failed("GetWindowRect")
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w <= 0 or h <= 0 or w * h > 8000 * 8000:
        return failed(f"size {w}x{h}")
    screen_dc = user32.GetDC(None)
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bmp = gdi32.CreateCompatibleBitmap(screen_dc, w, h)
    old = gdi32.SelectObject(mem_dc, bmp)
    try:
        if not user32.PrintWindow(hwnd, mem_dc, 2):        # PW_RENDERFULLCONTENT
            return failed("PrintWindow")
        info = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=w, biHeight=-h, biPlanes=1,
                                biBitCount=32, biCompression=0)
        buf = ctypes.create_string_buffer(w * h * 4)
        if not gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(info), 0):
            return failed("GetDIBits")
        return QImage(buf.raw, w, h, w * 4, QImage.Format.Format_RGB32).copy()
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(None, screen_dc)


def task_question(task: str, words: str) -> str:
    """What an agent gets for a mode of the user's own: its instructions,
    then the words as spoken. Without instructions, just the words."""
    task = (task or "").strip()
    return f"{task}\n\n{words}" if task else words


def jpeg_of(image, max_side=1600, quality=80) -> bytes:
    """A window picture for the bot: at most max_side pixels on the long
    side (enough to read text, small enough to send fast), as JPEG.
    QImage work, so safe off the GUI thread."""
    if image is None or image.isNull():
        return b""
    if max(image.width(), image.height()) > max_side:
        image = image.scaled(max_side, max_side, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    image.convertToFormat(QImage.Format.Format_RGB888).save(buf, "JPEG", quality)
    return bytes(buf.data())


class Bridge(QObject):
    hotkey_press = pyqtSignal()
    hotkey_release = pyqtSignal()
    other_press = pyqtSignal()
    click = pyqtSignal()                     # the left button while the circle is open
    add_window = pyqtSignal()                # the middle button while the circle is open
    transcribed = pyqtSignal(str, str, str)   # final text, raw transcript, mode name
    polishing = pyqtSignal()
    mode_changed = pyqtSignal(object)         # pie segment index or None
    error = pyqtSignal(str)
    notify = pyqtSignal(str, str, int)   # msg, urgency, timeout_ms
    capslock_done = pyqtSignal(bool, str)   # managed flag, message: result of the worker thread
    cancel = pyqtSignal()                   # Esc during a recording
    paste_last = pyqtSignal()
    copy_last = pyqtSignal()
    history_changed = pyqtSignal()
    phone_done = pyqtSignal(object)         # phone_link.Result of the automatic start
    link_done = pyqtSignal(object)          # the workstation link at start: base address or an Exception
    ask_bot = pyqtSignal(str, str, bool, str, str, str)   # question, thinking level ("" = setting), picture, "bot" / "claude" / "pi", Claude's model ("" = setting), the mode's instructions ("" for Ask your bot)
    update_checked = pyqtSignal(object, str, bool)   # updater.Update or None, error, asked by the user
    update_done = pyqtSignal(object, str)   # restart command (list) or None, error
    store_request = pyqtSignal(str, object, object)   # store_consent.ASKED / STOPPED, cfg, /api/privacy


class ForeignFocus:
    """Windows: remembers the last foreground window of another program (not
    Dictate, not the taskbar), so "paste last" from the tray menu or the
    history window can give it the focus back before pasting. Elsewhere it
    does nothing: hiding Dictate's window hands the focus back by itself."""

    SHELL_CLASSES = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow",
                     "TopLevelWindowForOverflowXamlIsland"}

    def __init__(self, parent):
        self.hwnd = None
        if core.IS_WINDOWS:
            self._timer = QTimer(parent)
            self._timer.setInterval(400)
            self._timer.timeout.connect(self._poll)
            self._timer.start()

    def _poll(self):
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        h = u.GetForegroundWindow()
        if not h or h == self.hwnd:
            return
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value == os.getpid():
            return
        cls = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, cls, 64)
        if cls.value not in self.SHELL_CLASSES:
            self.hwnd = h

    def restore(self):
        if core.IS_WINDOWS and self.hwnd:
            import ctypes
            u = ctypes.windll.user32
            if u.IsWindow(self.hwnd):
                u.SetForegroundWindow(self.hwnd)


class SettingsDialog(QDialog):
    # Bridge signals for the background download threads.
    _dl_status = pyqtSignal(str)
    _dl_fraction = pyqtSignal(object)   # 0..1, or None while the total is unknown
    _dl_done = pyqtSignal(bool, str)
    _pl_status = pyqtSignal(str)
    _pl_fraction = pyqtSignal(object)
    _pl_done = pyqtSignal(bool, str)
    # A model source works (test passed, download finished): its settings and
    # the written-text switch, saved at once without waiting for Save.
    polish_source_ready = pyqtSignal(dict)
    bot_ready = pyqtSignal(dict)        # bot settings that passed the connection test

    POLISH_SOURCE_KEYS = ("polish_enabled", "polish_backend", "polish_external_url",
                          "polish_external_model", "polish_external_key",
                          "polish_model", "polish_device")

    TAB_GENERAL, TAB_CIRCLE, TAB_POLISH, TAB_BOT, TAB_ADVANCED = range(5)

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Brepper Dictate — Settings"))
        self.setMinimumWidth(640)
        self.cfg = dict(cfg)
        self._pl_user_toggled = False   # the user clicked the written-text switch in this dialog
        self.link_code = ""             # a workstation code pasted into a field of this dialog

        # Five pages: what everybody sets once (General), the circle, written
        # text, the bot, and the knobs only some people need (Advanced).
        self.form = QFormLayout()        # General
        self.adv_form = QFormLayout()    # Advanced
        for f in (self.form, self.adv_form):
            f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._build_general_rows()
        self._build_advanced_rows()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr("Save"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.buttons = buttons

        self.tabs = QTabWidget()
        self.tabs.addTab(self._scroll(self._build_general_page()), tr("General"))
        self.tabs.addTab(self._scroll(self._build_circle_page()), tr("Circle"))
        self.tabs.addTab(self._scroll(self._build_polish_page()), tr("Written text"))
        self.tabs.addTab(self._scroll(self._build_bot_page()), tr("Bot"))
        self.tabs.addTab(self._scroll(self._build_advanced_page()), tr("Advanced"))

        self.tabs.currentChanged.connect(self._on_tab)
        self._refresh_ask_wait()
        # A button on a page is as wide as its words, not as the page (theme: pills).
        for b in self.tabs.findChildren(QPushButton):
            b.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        layout.addWidget(buttons)
        self._layout = layout
        self.guided_steps = []
        self.want_link = False
        screen = self.screen().availableGeometry() if self.screen() else None
        self.resize(700, min(780, screen.height() - 60) if screen else 780)

        # Wire the download-worker bridges, then sync UI to current provider.
        self._dl_status.connect(self.local_status_label.setText)
        self._dl_fraction.connect(lambda f: _show_fraction(self.local_progress, f))
        self._dl_done.connect(self._on_download_done)
        self._pl_status.connect(self.pl_status_label.setText)
        self._pl_fraction.connect(lambda f: _show_fraction(self.pl_progress, f))
        self._pl_done.connect(self._on_polish_download_done)
        self.refresh_model_box(self.cfg.get("model", core.DEFAULT_MODEL))
        self.on_provider_changed()
        self._update_capslock_row()
        self._refresh_polish_status()

    # ------------------------------------------------------------------ guided set-up
    STEP_TEXTS = {
        TAB_GENERAL: ("Your key and speech recognition",
                      "Pick the key you hold while you speak. \"Local\" understands German offline on this "
                      "computer: download the model once (about 640 MB) and nothing leaves the machine."),
        TAB_POLISH: ("Written text (optional)",
                     "A language model turns the dictation into tidy text or an email. If one already runs "
                     "here (Ollama, LM Studio, llama-server …), choose \"A server that is already running\", "
                     "enter its address and test it. Otherwise just go on with Next; you can add it later."),
        TAB_BOT: ("Your bot (optional)",
                  "If you run your own assistant (Hermes, Open WebUI, Ollama …), enter its address and "
                  "test it: \"Ask your bot\" then appears in the circle. Otherwise just go on with Next."),
        TAB_CIRCLE: ("All set",
                     "Hold the hotkey and speak; let go and the text appears where the cursor is. Move the "
                     "mouse while holding to pick a place of the circle. Everything here can be changed "
                     "later under Settings."),
    }

    # After the first dictation worked: the agent, written text, the circle.
    EXTRA_STEP_TEXTS = {
        TAB_BOT: ("Talk to your agent (optional)",
                  "\"Ask your bot\" in the circle sends what you say, with the windows you double-click, to "
                  "your own agent. Brepper has looked for agents on this computer: pick one with \"Use it\", "
                  "or install Claude Code. Several at once is fine: the circle then lets you pick. "
                  "Nothing to use? Just go on with Next."),
        TAB_POLISH: ("Written text (optional)",
                     "Email, English, short message and your own modes need a small language model. "
                     "Brepper can download one (Gemma 4) or use the Ollama or LM Studio you already run. "
                     "Without one, the text stays as spoken: just go on with Next."),
        TAB_CIRCLE: ("Your circle",
                     "Pick how many places the circle has (4, 6 or 8) and drag entries onto them. "
                     "\"Ask your bot\" goes on the left by itself once an agent is set up. "
                     "Everything here can be changed later under Settings > Circle."),
    }

    def start_guided(self, extras=False):
        """First start: the pages one after the other, with Back and Next,
        instead of tabs. Tests and downloads save as they do in Settings;
        Finish saves the rest. extras: only the agent, written text and the
        circle, for after the first dictation worked."""
        self._step_texts = self.EXTRA_STEP_TEXTS if extras else self.STEP_TEXTS
        self.guided_steps = ([self.TAB_BOT, self.TAB_POLISH, self.TAB_CIRCLE] if extras else
                             [self.TAB_GENERAL, self.TAB_POLISH, self.TAB_BOT, self.TAB_CIRCLE])
        self.setWindowTitle(tr("Brepper Dictate — Set up"))
        self.tabs.tabBar().hide()
        self.circle_intro.hide()        # the step says it already
        if extras:
            self.bot_intro.hide()
        self.step_title = QLabel()
        self.step_title.setStyleSheet(theme.heading_css(theme.TYPE["title"]))
        self.step_intro = self._note("", muted=False)
        self._layout.insertWidget(0, self.step_title)
        self._layout.insertWidget(1, self.step_intro)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).hide()
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Set up later"))
        self.back_btn = self.buttons.addButton(tr("Back"), QDialogButtonBox.ButtonRole.ActionRole)
        self.next_btn = self.buttons.addButton(tr("Next"), QDialogButtonBox.ButtonRole.ActionRole)
        self.next_btn.setDefault(True)
        self.back_btn.clicked.connect(lambda: self._go(self._step - 1))
        self.next_btn.clicked.connect(self._next)
        self._go(0)

    def _go(self, step):
        self._step = max(0, min(step, len(self.guided_steps) - 1))
        tab = self.guided_steps[self._step]
        self.tabs.setCurrentIndex(tab)
        title, intro = getattr(self, "_step_texts", self.STEP_TEXTS)[tab]
        self.step_title.setText(tr("Step {n} of {total} · {title}", n=self._step + 1,
                                   total=len(self.guided_steps), title=tr(title)))
        self.step_intro.setText(tr(intro))
        self.back_btn.setEnabled(self._step > 0)
        last = self._step == len(self.guided_steps) - 1
        # Always "Next": optional steps say in their text that Next is fine
        # with nothing entered ("Skip" next to "Set up later" was confusing).
        self.next_btn.setText(tr("Finish") if last else tr("Next"))

    def _next(self):
        if self._step == len(self.guided_steps) - 1:
            self.accept()
        else:
            if self.guided_steps[self._step + 1] == self.TAB_CIRCLE:
                # The circle as it will be, with the bot entered one step before.
                self.pl_ring.cfg = {**self.pl_ring.cfg, **self._bot_cfg()}
                self.pl_ring.set_modes(list(self._modes))
            self._go(self._step + 1)

    # ------------------------------------------------------------------ layout helpers
    @staticmethod
    def _scroll(page):
        """Every page scrolls on its own, so the dialog fits small screens."""
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(page)
        return area

    @staticmethod
    def _section(form, text):
        lbl = QLabel(text)
        lbl.setObjectName("section")
        form.addRow(lbl)
        return lbl

    @staticmethod
    def _note(text, muted=True):
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        if muted:
            lbl.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        return lbl

    def _show(self, widget, on):
        """Show or hide a form row (field and label), whichever page it is on."""
        for f in (self.form, self.adv_form, getattr(self, "pl_form", None), getattr(self, "entry_form", None)):
            if f is not None and f.getWidgetPosition(widget)[0] >= 0:
                f.setRowVisible(widget, on)
                return

    # ------------------------------------------------------------------ General
    def _build_general_rows(self):
        cfg = self.cfg
        self.lang_box = QComboBox()
        for code, label in i18n.LANGUAGES:
            self.lang_box.addItem(label, code)
        i = self.lang_box.findData(cfg.get("ui_language", "auto"))
        self.lang_box.setCurrentIndex(max(i, 0))
        self.form.addRow(tr("Language:"), self.lang_box)

        self._section(self.form, tr("Dictation"))
        self.key_box = QComboBox()
        for k in core.KEY_MAP:
            if not core.IS_LINUX and k in core.EVDEV_ONLY_KEYS:
                continue
            self.key_box.addItem(k.upper().replace("_", " "), k)
        i = self.key_box.findData(cfg.get("key", core.DEFAULT_CONFIG["key"]))
        self.key_box.setCurrentIndex(max(i, 0))
        self.form.addRow(tr("Hotkey:"), self.key_box)

        # Only offered with Caps Lock as hotkey: otherwise every press would
        # also toggle Caps Lock and the typed text would come out in capitals.
        self.capslock_box = QCheckBox(tr("Disable the Caps Lock function (use the key only for dictation)"))
        self.capslock_box.setChecked(bool(cfg.get("disable_capslock", True)))
        if capslock.is_available():
            self.capslock_box.setToolTip(tr(
                "While Dictate runs, the Caps Lock function is switched off in the desktop\n"
                "(GNOME keyboard option caps:none), after turning Caps Lock itself off so it\n"
                "cannot stay on. Only with direct access to the input devices (group 'input');\n"
                "until then Caps Lock keeps working. Closing Dictate gives the function back."
            ))
        else:
            self.capslock_box.setEnabled(False)
            self.capslock_box.setToolTip(tr("Needs GNOME (the gsettings tool) to change the desktop setting."))
        self.form.addRow("", self.capslock_box)
        self.key_box.currentIndexChanged.connect(self._update_capslock_row)

        self.mode_box = QComboBox()
        self.mode_box.addItem(tr("Push-to-talk (hold key)"), "ptt")
        self.mode_box.addItem(tr("Toggle (tap to start, tap to stop)"), "toggle")
        i = self.mode_box.findData(cfg.get("mode", "ptt"))
        self.mode_box.setCurrentIndex(max(i, 0))
        self.form.addRow(tr("Mode:"), self.mode_box)

        self._section(self.form, tr("Speech recognition"))
        self.provider_box = QComboBox()
        # The offline model first, the cloud and server providers follow as "Optional".
        for pid, pdef in sorted(core.PROVIDERS.items(), key=lambda kv: not kv[1].get("is_local")):
            label = tr(pdef["label"]) if pdef.get("is_local") else tr("Optional: {label}", label=tr(pdef["label"]))
            self.provider_box.addItem(label, pid)
        i = self.provider_box.findData(cfg.get("provider", core.FRESH_PROVIDER))
        self.provider_box.setCurrentIndex(max(i, 0))
        self.provider_box.currentIndexChanged.connect(self.on_provider_changed)
        self.form.addRow(tr("Provider:"), self.provider_box)

        # --- API key row (hidden when a local provider is selected) ---
        self.api_key_edit = QLineEdit()
        # A code from the workstation's "Connect devices" pasted here (or into
        # the server address) means "use that workstation": take it there.
        self.api_key_edit.textChanged.connect(self._maybe_link_code)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        show_btn = QPushButton(tr("show"))
        show_btn.setCheckable(True)
        show_btn.toggled.connect(
            lambda on: self.api_key_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
            )
        )
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.api_key_edit)
        row.addWidget(show_btn)
        self.api_key_wrap = QWidget()
        self.api_key_wrap.setLayout(row)
        self.api_key_label = QLabel()
        self.form.addRow(self.api_key_label, self.api_key_wrap)

        # --- Server URL row (shown only for the Dictate server provider) ---
        self.server_url_edit = QLineEdit(cfg.get("server_url", core.DEFAULT_CONFIG["server_url"]))
        self.server_url_edit.textChanged.connect(self._maybe_link_code)
        self.server_url_edit.setPlaceholderText("http://dictate-server:8000")
        self.server_url_edit.setToolTip(tr(
            "Base URL of a Dictate server (server/ in the repository) on your own PC\n"
            "or VPS, usually reached over Tailscale/Headscale: http://<name or IP>:8000.\n"
            "The token comes from `dictate-server add <name>` on that machine."
        ))
        self.form.addRow(tr("Server URL:"), self.server_url_edit)

        # Per-provider key cache — only providers that actually take a key.
        self._keys = {
            pid: cfg.get(pdef["key_field"], "")
            for pid, pdef in core.PROVIDERS.items()
            if pdef.get("key_field")
        }

        self.model_box = QComboBox()
        self.form.addRow(tr("Model:"), self.model_box)
        # A local model of its own: whether it is there, and its download button.
        self.model_box.currentIndexChanged.connect(
            lambda _: self._refresh_local_status() if core.PROVIDERS[self.provider_box.currentData()].get("is_local")
            else None)

        # --- Local-STT panel (shown only when a local provider is selected) ---
        self.local_status_label = QLabel()
        self.local_status_label.setWordWrap(True)
        self.form.addRow(tr("Local model:"), self.local_status_label)
        self.local_download_btn = QPushButton()
        self.local_download_btn.clicked.connect(self.on_download_model)
        self.form.addRow("", self.local_download_btn)
        self.local_progress = QProgressBar()
        self.local_progress.setRange(0, PROGRESS_STEPS)
        self.form.addRow("", self.local_progress)
        self._downloading_local = False

        self.test_btn = QPushButton(tr("Test API key"))
        self.test_btn.clicked.connect(self.on_test)
        self.form.addRow("", self.test_btn)

        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setOpenExternalLinks(True)
        self.hint.setStyleSheet(f"color: {theme.TEXT_MUTED}; padding: 2px 0 6px 0;")

        self.vocab_edit = QPlainTextEdit(cfg.get("vocabulary", "") or "")
        self.vocab_edit.setPlaceholderText(tr("Jane Doe\nParakeet\nPost Gres -> PostgreSQL"))
        self.vocab_edit.setToolTip(tr(
            "A term is sent to Groq and OpenAI as the Whisper prompt (the local model\n"
            "has none) and given to the written-text model as its word list.\n"
            "\"Wrong -> Right\" is replaced in every transcript, whole words, any case,\n"
            "also offline. \"#\" starts a comment."
        ))
        self.vocab_edit.setFixedHeight(96)

        self.history_box = QComboBox()
        for d in history.RETENTION_CHOICES:
            label = (tr("Off — store nothing (deletes the history)") if d == 0
                     else tr("Keep everything") if d < 0 else tr("{n} days", n=d))
            self.history_box.addItem(label, d)
        i = self.history_box.findData(history.days(cfg))
        self.history_box.setCurrentIndex(i if i >= 0 else self.history_box.findData(history.DEFAULT_DAYS))
        self.history_box.setToolTip(tr(
            "Every dictation is kept on this computer: time, program, the text as spoken\n"
            "and as written, for search, copying and statistics. Nothing leaves the machine."
        ))

    def _build_general_page(self):
        page = QWidget()
        v = QVBoxLayout(page)
        # First, so the set-up on first start shows it without scrolling.
        f0 = QFormLayout()
        f0.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._section(f0, tr("Workstation"))
        link = self.cfg.get("link") or {}
        if link:
            used = [name for key, name in (("stt", tr("speech recognition")), ("polish", tr("written text")),
                                           ("bot", tr("bot"))) if link.get(key)]
            status = tr("This computer uses {name}: {parts}.", name=link.get("name") or tr("a workstation"),
                        parts=", ".join(used) or tr("nothing"))
        else:
            status = tr("Another PC with Dictate that is always on can do the work for this one: speech "
                        "recognition, written text and the bot.")
        f0.addRow(self._note(status))
        self.link_btn = QPushButton(tr("Use a workstation…"))
        self.link_btn.clicked.connect(self._want_link)
        f0.addRow("", self.link_btn)
        v.addLayout(f0)
        v.addLayout(self.form)
        v.addWidget(self.hint)
        f2 = QFormLayout()
        f2.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._section(f2, tr("Names and terms"))
        f2.addRow(self._note(tr("One per line (optional). Fixes words the recognizer spells by sound. "
                                "\"Wrong -> Right\" replaces a word in every transcript.")))
        f2.addRow(self.vocab_edit)
        self._section(f2, tr("History"))
        f2.addRow(tr("Keep history:"), self.history_box)
        v.addLayout(f2)
        v.addStretch()
        return page

    # ------------------------------------------------------------------ Advanced
    def _build_advanced_rows(self):
        import os as _os
        cfg = self.cfg
        cpu_max = max(1, _os.cpu_count() or 1)
        f = self.adv_form

        self._section(f, tr("Dictation"))
        self.threshold_box = QDoubleSpinBox()
        self.threshold_box.setRange(0.0, 5.0)
        self.threshold_box.setSingleStep(0.1)
        self.threshold_box.setDecimals(1)
        self.threshold_box.setSuffix(" s")
        self.threshold_box.setValue(float(cfg.get("threshold", 0.0)))
        self.threshold_box.setToolTip(tr(
            "Recording starts immediately on press; release sends for transcription.\n"
            "If you release before this duration, the recording is discarded. 0 =\n"
            "always send. Recommended ~2.0s when bound to Ctrl/Alt/Shift so brief\n"
            "taps and shortcuts don't transcribe."
        ))
        f.addRow(tr("Min hold to send:"), self.threshold_box)

        # Single keys for the last dictation; the hotkey system knows no combos.
        self.paste_key_box = self._key_choice(cfg.get("paste_last_key", ""))
        self.paste_key_box.setToolTip(tr("Inserts the last dictation again where the cursor is.\n"
                                         "The program you type into receives this key as well."))
        f.addRow(tr("Paste last dictation:"), self.paste_key_box)
        self.copy_key_box = self._key_choice(cfg.get("copy_last_key", ""))
        self.copy_key_box.setToolTip(tr("Copies the last dictation to the clipboard.\n"
                                        "The program you type into receives this key as well."))
        f.addRow(tr("Copy last dictation:"), self.copy_key_box)

        self._section(f, tr("Speech recognition"))
        self.local_threads_box = QSpinBox()
        self.local_threads_box.setRange(1, cpu_max)
        self.local_threads_box.setValue(int(cfg.get("local_stt_num_threads", min(4, cpu_max))))
        self.local_threads_box.setToolTip(tr(
            "sherpa-onnx CPU thread count. 4 = best latency/resource balance on\n"
            "this system; more brings little. Changing this rebuilds the recognizer."
        ))
        f.addRow(tr("CPU threads:"), self.local_threads_box)
        self.adv_stt_none = self._note(tr("Nothing to set for this provider."))
        f.addRow(self.adv_stt_none)

        self._section(f, tr("Written text"))
        self.pl_timeout_box = QDoubleSpinBox()
        self.pl_timeout_box.setRange(1.0, 60.0)
        self.pl_timeout_box.setSingleStep(1.0)
        self.pl_timeout_box.setDecimals(0)
        self.pl_timeout_box.setSuffix(" s")
        self.pl_timeout_box.setValue(float(cfg.get("polish_timeout", polish.DEFAULT_TIMEOUT)))
        self.pl_timeout_box.setToolTip(tr("If the model takes longer than this, the raw transcript is typed."))
        f.addRow(tr("Give up after:"), self.pl_timeout_box)

        self.pl_threads_box = QSpinBox()
        self.pl_threads_box.setRange(1, cpu_max)
        self.pl_threads_box.setValue(int(cfg.get("polish_threads", polish.DEFAULT_THREADS)))
        self.pl_threads_box.setToolTip(tr("CPU threads for llama-server. Only matters when running on the CPU."))
        f.addRow(tr("CPU threads:"), self.pl_threads_box)

        self.pl_profiles_edit = QPlainTextEdit(self._profiles_to_text(cfg))
        self.pl_profiles_edit.setFixedHeight(110)
        self.pl_profiles_edit.setToolTip(tr(
            "The word on the left is looked for in the title and program name of the\n"
            "window that will receive the text (case does not matter). The first\n"
            "match wins. On GNOME Wayland the window title is not available, so\n"
            "the default line is used there."
        ))
        f.addRow(self._note(tr("Per window — one line each, \"word in window title = instructions\"; "
                               "\"* = ...\" is the default:"), muted=False))
        f.addRow(self.pl_profiles_edit)

        self._section(f, tr("Updates"))
        self.update_feed_edit = QLineEdit(cfg.get("update_feed") or "")
        self.update_feed_edit.setPlaceholderText(tr("brepper.com (leave empty)"))
        self.update_feed_edit.setToolTip(tr(
            "Where Dictate looks for updates. Leave empty for the releases on brepper.com.\n"
            "Developers can enter a local folder with test builds (file:///...)."))
        f.addRow(tr("Update source:"), self.update_feed_edit)

    def _build_advanced_page(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.addWidget(self._note(tr("Settings most people never need to change.")))
        v.addLayout(self.adv_form)
        v.addStretch()
        v.addWidget(self._about_label())
        return page

    @staticmethod
    def _about_label():
        """Who made it and under which license: the AGPL's Appropriate Legal
        Notices. A version changed by someone else says "Based on Brepper by
        Dirk Winiecki" here instead (LICENSE, additional terms)."""
        repo = "https://github.com/winidi/brepper-dictate"

        def link(url, text):
            return f'<a href="{url}" style="color: {theme.SIGNAL}; text-decoration: none;">{text}</a>'
        label = QLabel(
            f"Brepper {updater.current_version()} · " + tr("by Dirk Winiecki") + " · "
            + link("https://brepper.com", "brepper.com") + "<br>"
            + tr("Free software under the GNU AGPL 3.0, without any warranty.") + " "
            + link(repo, tr("Source code")) + " · " + link(f"{repo}/blob/main/LICENSE", tr("License")) + " · "
            + link(f"{repo}/blob/main/LICENSE-ADDITIONAL-TERMS", tr("Additional terms")) + " · "
            + link(f"{repo}/blob/main/THIRD_PARTY_LICENSES.md", tr("Third-party licenses")))
        label.setObjectName("aboutLabel")
        label.setWordWrap(True)
        label.setOpenExternalLinks(True)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setStyleSheet(theme.caption_css())
        return label

    def _want_link(self):
        """Saves what is in the dialog and opens "Use a workstation" next."""
        self.want_link = True
        self.accept()

    def _maybe_link_code(self, text):
        text = (text or "").strip()
        if not text.lower().startswith("dictate://") or self.link_code:
            return
        self.link_code = text
        for edit in (self.api_key_edit, self.server_url_edit):      # not saved as a key or address
            if edit.text().strip() == text:
                edit.blockSignals(True)
                edit.setText(self.cfg.get("server_url", "") if edit is self.server_url_edit else "")
                edit.blockSignals(False)
        QTimer.singleShot(0, self._want_link)

    def _update_capslock_row(self):
        self._show(self.capslock_box, self.key_box.currentData() == "caps_lock")

    @staticmethod
    def _key_choice(current):
        box = QComboBox()
        box.addItem(tr("None"), "")
        for k in core.KEY_MAP:
            if k in MODIFIER_KEYS or (not core.IS_LINUX and k in core.EVDEV_ONLY_KEYS):
                continue
            box.addItem(k.upper().replace("_", " "), k)
        box.setCurrentIndex(max(box.findData(current or ""), 0))
        return box

    # ------------------------------------------------------------------ Bot
    def _build_bot_page(self):
        page = QWidget()
        v = QVBoxLayout(page)
        self.bot_intro = intro = self._note(tr(
            "Optional: \"Ask your bot\" in the circle sends a spoken question, together with the "
            "program and window title you were in and any marked text, to your own assistant "
            "and shows the answer at the pointer. Any service with an OpenAI-compatible chat API "
            "works: Hermes, Open WebUI, LiteLLM, LM Studio, Ollama, n8n. Without a URL there is "
            "no bot and nothing is sent."))
        v.addWidget(intro)
        f = QFormLayout()
        f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._build_agent_finder(f)
        self._section(f, tr("Connection"))
        self.bot_url = QLineEdit(self.cfg.get("bot_url") or "")
        self.bot_url.setPlaceholderText("http://127.0.0.1:8642/v1")
        self.bot_url.setToolTip(tr(
            "Base URL of the chat API, usually ending in /v1.\n"
            "Hermes: http://127.0.0.1:8642/v1   Ollama: http://127.0.0.1:11434/v1\n"
            "Your question and the window context go to this address."))
        f.addRow(tr("Bot URL:"), self.bot_url)
        self.bot_model = QLineEdit(self.cfg.get("bot_model") or "")
        self.bot_model.setPlaceholderText(tr("leave empty if the service has only one"))
        f.addRow(tr("Model name:"), self.bot_model)
        self.bot_key = QLineEdit(self.cfg.get("bot_key") or "")
        self.bot_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.bot_key.setPlaceholderText(tr("optional"))
        f.addRow(tr("API key:"), self.bot_key)
        self.bot_test_btn = QPushButton(tr("Test connection"))
        self.bot_test_btn.clicked.connect(self.on_test_bot)
        f.addRow("", self.bot_test_btn)
        # The same model can write the text of the circle's modes too.
        self.bot_for_polish = QCheckBox(tr("Also use this model for written text (Email, English, Verbatim …)"))
        self.bot_for_polish.setToolTip(tr(
            "The modes of the circle then go to the same server as \"Ask your bot\";\n"
            "nothing has to be downloaded. Off: only \"Ask your bot\" uses it.\n"
            "Hermes is an agent: written text through it is slower than through a plain model server."))
        self._bot_polish_touched = False
        self._bot_polish_linked = False
        self.bot_for_polish.clicked.connect(self._bot_polish_clicked)
        f.addRow(self.bot_for_polish)
        self._sync_bot_polish()                  # as saved: shown, ticked only if it already is so
        for w in (self.bot_url, self.bot_model, self.bot_key):
            w.textChanged.connect(lambda _=None: self._sync_bot_polish(default=True))
        # Written text set up on its own page: the box steps aside.
        self.pl_enabled.toggled.connect(self._polish_switched)
        self.pl_backend_box.currentIndexChanged.connect(lambda _=0: self._unlink_bot_polish())
        self.pl_ext_url.textEdited.connect(lambda _="": self._unlink_bot_polish())
        self._section(f, tr("What the bot gets"))
        self.bot_context = QCheckBox(tr("Send the window with the question (program, title, browser address, marked text)"))
        self.bot_context.setChecked(bool(self.cfg.get("bot_send_context", True)))
        f.addRow(self.bot_context)
        self.bot_screenshot = QCheckBox(tr("Also send a picture of the window (the bot needs a model that reads images)"))
        self.bot_screenshot.setToolTip(tr(
            "Taken when the hotkey goes down, sent only with \"Ask your bot\".\n"
            "Whatever the window shows goes to the bot address above.\n"
            "Hermes: set model.supports_vision: true, otherwise every picture is\n"
            "first described in text, which takes many seconds (see README)."))
        self.bot_screenshot.setChecked(bool(self.cfg.get("bot_send_screenshot", False)))
        f.addRow(self.bot_screenshot)
        self.bot_reasoning = QComboBox()
        for level, label in (("", tr("as the service is set up")), ("none", tr("off — fastest")),
                             ("low", tr("short")), ("medium", tr("normal")), ("high", tr("thorough"))):
            self.bot_reasoning.addItem(label, level)
        self.bot_reasoning.setCurrentIndex(max(self.bot_reasoning.findData(self.cfg.get("bot_reasoning", "none")), 0))
        self.bot_reasoning.setToolTip(tr(
            "How long the bot thinks before it answers, unless you pick it in the circle:\n"
            "move past \"Ask your bot\" into the outer arc. Off answers fastest."))
        f.addRow(tr("Thinking:"), self.bot_reasoning)
        import claude_code
        self._section(f, tr("Claude Code on this computer"))
        self.claude_enabled = QCheckBox(tr("Claude Code in \"Ask your bot\": your own Claude Code, with your Claude login"))
        self.claude_enabled.setChecked(bool(self.cfg.get("claude_code_enabled")))
        self.claude_enabled.setEnabled(bool(claude_code.program()) or self.claude_enabled.isChecked())
        self.claude_enabled.setToolTip(tr(
            "A second bot next to the one above, for when you want it: Brepper starts the program\n"
            "claude on this computer for each question, with your own login (Pro, Max). It gets\n"
            "the same window context, web search, and the tools in {file}.\n"
            "It shows in \"Ask your bot\" in the circle.", file=str(claude_code.MCP_FILE)))
        f.addRow(self.claude_enabled)
        self.claude_own = QCheckBox(tr("Use my own Claude setup: my connectors (e.g. Gmail), skills and settings"))
        self.claude_own.setChecked(claude_code.own_setup(self.cfg))
        self.claude_own.setToolTip(tr(
            "Claude then brings what you set up for it: the connectors you added at claude.ai\n"
            "(Gmail, Calendar, Drive …), your own MCP servers and skills. So \"answer this email\"\n"
            "can draft the answer. It answers a little slower, as it has more to read.\n"
            "Each tool asks once in the answer window (Allow once / Always allow). It still\n"
            "cannot change files or run programs on this computer."))
        f.addRow(self.claude_own)
        self.claude_effort = self._thinking_box(
            (("", tr("as set up in Claude Code")), ("low", tr("short")), ("medium", tr("normal")),
             ("high", tr("thorough")), ("max", tr("maximum"))),
            self.cfg.get("claude_code_effort", ""),
            tr("How long Claude thinks before it answers, unless you pick it in the circle."))
        f.addRow(tr("Thinking:"), self.claude_effort)
        self._claude_forget = False
        allowed = claude_code.allowed_always(self.cfg)
        if allowed:
            self.claude_forget_btn = QPushButton(tr("Forget the tools allowed for good ({n})", n=len(allowed)))
            self.claude_forget_btn.setToolTip("\n".join(claude_code.tool_label(n) for n in allowed))
            self.claude_forget_btn.clicked.connect(self._forget_claude_tools)
            f.addRow(self.claude_forget_btn)
        import pi_agent
        self._section(f, tr("Pi on this computer"))
        self.pi_enabled = QCheckBox(tr("Pi in \"Ask your bot\": your own Pi (pi.dev), with the model you set up for it"))
        self.pi_enabled.setChecked(bool(self.cfg.get("pi_enabled")))
        self.pi_enabled.setEnabled(bool(pi_agent.program()) or self.pi_enabled.isChecked())
        self.pi_enabled.setToolTip(tr(
            "Brepper starts the program pi on this computer for each question, with the model\n"
            "you set up in Pi (a subscription, an API key or a model on this computer). It gets\n"
            "the same window context. It shows in \"Ask your bot\" in the circle."))
        f.addRow(self.pi_enabled)
        self.pi_own = QCheckBox(tr("Use my own Pi setup: my extensions, skills and MCP servers"))
        self.pi_own.setChecked(pi_agent.own_setup(self.cfg))
        self.pi_own.setToolTip(tr(
            "Pi then brings what you set up for it, so it can reach your mail or calendar.\n"
            "Pi does not ask before it uses a tool. It still cannot change files or run\n"
            "programs on this computer."))
        f.addRow(self.pi_own)
        self.pi_model = QLineEdit(self.cfg.get("pi_model") or "")
        self.pi_model.setPlaceholderText(tr("empty = Pi's default model"))
        self.pi_model.setToolTip(tr("A model as Pi names it, e.g. anthropic/claude-sonnet-5-5 or local/qwen3.8-27b "
                                    "(pi --list-models)."))
        f.addRow(tr("Pi model:"), self.pi_model)
        self.pi_thinking = self._thinking_box(
            (("", tr("as set up in Pi")), ("none", tr("off — fastest")), ("low", tr("short")),
             ("medium", tr("normal")), ("high", tr("thorough"))),
            self.cfg.get("pi_thinking", ""),
            tr("How long Pi thinks before it answers, unless you pick it in the circle."))
        f.addRow(tr("Thinking:"), self.pi_thinking)
        if not pi_agent.program():
            f.addRow(self._note(tr("Pi is not installed on this computer. Install it from pi.dev, set up a model "
                                   "once by typing pi in a terminal, then open these settings again.")))
        for w in (self.bot_context, self.bot_screenshot, self.claude_enabled, self.claude_own, self.pi_enabled,
                  self.pi_own):
            w.setMinimumWidth(0)
            w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        v.addLayout(f)
        v.addStretch()
        return page

    # ------------------------------------------------------------------ agents found here
    def _build_agent_finder(self, f):
        """On top of the Bot page: what runs on this computer, one click to
        use it; Claude Code with its install command when it is missing."""
        import agent_finder
        self._section(f, tr("On this computer"))
        self.finder_status = self._note(tr("Looking for agents on this computer…"))
        f.addRow(self.finder_status)
        self.finder_box = QVBoxLayout()
        self.finder_box.setContentsMargins(0, 0, 0, 0)
        holder = QWidget()
        holder.setLayout(self.finder_box)
        f.addRow(holder)
        # Claude Code missing: how to get it, right here.
        self.claude_install_row = QWidget()
        inst = QVBoxLayout(self.claude_install_row)
        inst.setContentsMargins(0, 0, 0, 0)
        inst.addWidget(self._note(tr(
            "Claude Code is not installed yet. To use it, paste this into {shell}, then type claude there "
            "once to sign in with your Claude account:", shell=agent_finder.claude_install_shell()), muted=False))
        line = QHBoxLayout()
        self.claude_install_cmd = QLineEdit(agent_finder.claude_install_command())
        self.claude_install_cmd.setReadOnly(True)
        line.addWidget(self.claude_install_cmd, 1)
        copy = QPushButton(tr("Copy"))
        copy.clicked.connect(lambda: (QApplication.clipboard().setText(self.claude_install_cmd.text()),
                                      copy.setText(tr("Copied"))))
        line.addWidget(copy)
        inst.addLayout(line)
        self.claude_install_row.hide()
        f.addRow(self.claude_install_row)
        again = QPushButton(tr("Look again"))
        again.clicked.connect(self._find_agents)
        f.addRow("", again)
        # The look runs in a thread; the dialog picks its result up itself, so
        # a thread that ends after the dialog closed touches nothing.
        self._found = None
        self._found_timer = QTimer(self)
        self._found_timer.setInterval(100)
        self._found_timer.timeout.connect(self._poll_agents)
        QTimer.singleShot(0, self._find_agents)

    def _find_agents(self):
        import agent_finder
        self.finder_status.setText(tr("Looking for agents on this computer…"))

        box = {}
        self._found = box

        def work():
            try:
                box["found"] = agent_finder.scan()
            except Exception:  # noqa: BLE001 — a failed look finds nothing
                core.log.exception("looking for agents failed")
                box["found"] = {"claude": "", "pi": "", "servers": []}
        threading.Thread(target=work, name="find-agents", daemon=True).start()
        self._found_timer.start()

    def _poll_agents(self):
        if self._found is not None and "found" in self._found:
            self._found_timer.stop()
            self._on_agents_found(self._found.pop("found"))

    def _on_agents_found(self, found):
        while self.finder_box.count():
            item = self.finder_box.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        rows = 0
        for name, there, box in (("Claude Code", found.get("claude"), self.claude_enabled),
                                 ("Pi", found.get("pi"), self.pi_enabled)):
            if not there:
                continue
            box.setEnabled(True)
            rows += 1
            self.finder_box.addWidget(self._found_row(
                tr("{name} is installed.", name=name),
                tr("Use it") if not box.isChecked() else "", lambda b=box: b.setChecked(True)))
        for srv in found.get("servers") or []:
            rows += 1
            if not srv.get("ok"):
                text = tr("{name} runs at {url}, but wants a key: enter it below.", name=srv["name"], url=srv["url"])
            else:
                text = tr("{name} runs at {url}.", name=srv["name"], url=srv["url"])
            in_use = self.bot_url.text().strip().rstrip("/") == srv["url"]
            self.finder_box.addWidget(self._found_row(
                text, "" if in_use else tr("Use it"), lambda s=srv: self._use_server(s)))
        self.claude_install_row.setVisible(not found.get("claude"))
        self.finder_status.setText(tr("Found here:") if rows else tr(
            "No agent found on this computer. Enter one below, or install Claude Code."))

    def _found_row(self, text, button, action):
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self._note(text, muted=False), 1)
        if button:
            b = QPushButton(button)
            b.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            b.clicked.connect(lambda _=False: action())        # clicked passes "checked": not for action
            b.clicked.connect(lambda _=False: (b.setText(tr("In use")), b.setEnabled(False)))
            h.addWidget(b)
        return row

    def _use_server(self, srv):
        """A server found here becomes the bot: address, its key (Hermes'
        own), its model when it has just one."""
        self.bot_url.setText(srv["url"])
        if srv.get("key"):
            self.bot_key.setText(srv["key"])
        if srv.get("model") and not self.bot_model.text().strip():
            self.bot_model.setText(srv["model"])

    def _polish_is_bot(self) -> bool:
        """Written text goes to the bot's server (or was linked to it here)."""
        return self._bot_polish_linked or (
            self.pl_enabled.isChecked() and self.pl_backend_box.currentData() == "external"
            and self.pl_ext_url.text().strip().rstrip("/") == self.bot_url.text().strip().rstrip("/"))

    def _sync_bot_polish(self, default=False):
        """Offer the bot's model for written text while there is a bot and
        written text has no model of its own. default (a new bot address
        was entered): tick it, except for Hermes (an agent, slow for this),
        until the user clicked the box."""
        url = self.bot_url.text().strip()
        own = self.pl_enabled.isChecked() and not self._polish_is_bot()
        self.bot_for_polish.setVisible(bool(url) and not own)
        if not url and self._bot_polish_linked:
            self._apply_bot_polish(False)         # the bot is gone, and its written text with it
        if not url or own:
            self._bot_polish_linked = False
            self.bot_for_polish.setChecked(False)
            return
        if self._polish_is_bot():
            self._apply_bot_polish(True)          # model and key in step with the bot
        elif default and not self._bot_polish_touched:
            self._apply_bot_polish(not (":8642" in url or "hermes" in url.lower()))
        else:
            self.bot_for_polish.setChecked(False)

    def _polish_switched(self, on):
        if not on and self._bot_polish_linked:     # switched off on its own page: not back on
            self._bot_polish_linked = False
            self._bot_polish_touched = True
        self._sync_bot_polish()

    def _unlink_bot_polish(self):
        """The user changed written text's model on its own page."""
        if self._bot_polish_linked:
            self._bot_polish_linked = False
            self._bot_polish_touched = True
        self._sync_bot_polish()

    def _bot_polish_clicked(self, on):
        self._bot_polish_touched = True
        self._apply_bot_polish(on)

    def _apply_bot_polish(self, on):
        """Written text through the bot's server (on), or no longer (off)."""
        was = self._polish_is_bot()
        self._bot_polish_linked = on
        self.bot_for_polish.setChecked(on)
        if on:
            self.pl_backend_box.blockSignals(True)
            self.pl_backend_box.setCurrentIndex(self.pl_backend_box.findData("external"))
            self.pl_backend_box.blockSignals(False)
            for field, value in ((self.pl_ext_url, self.bot_url.text().strip()),
                                 (self.pl_ext_model, self.bot_model.text().strip()),
                                 (self.pl_ext_key, self.bot_key.text().strip())):
                if field.text() != value:
                    field.blockSignals(True)
                    field.setText(value)
                    field.blockSignals(False)
        if on or was:
            self.pl_enabled.blockSignals(True)     # no "download a model?" question: the source is known
            self.pl_enabled.setChecked(on)
            self.pl_enabled.blockSignals(False)
        self._refresh_polish_status()

    @staticmethod
    def _thinking_box(choices, current, tip):
        box = QComboBox()
        for level, label in choices:
            box.addItem(label, level)
        box.setCurrentIndex(max(box.findData(current), 0))
        box.setToolTip(tip)
        return box

    # ------------------------------------------------------------------ one entry of the circle
    _BUILTIN_INFO = {
        pie.CLEAN_ID: "Tidies what you said into written text (punctuation, no filler words), with the "
                      "written-text model.",
        pie.ASK_ID: "Asks your agent: what you say, with the windows you double-click. The answer shows in a "
                    "window at the pointer. Set up agents on the Bot page.",
        pie.ASK_NOPIC_ID: "Asks your agent without a picture of the window: for \"put this on my list\" and "
                          "the like.",
    }

    def _show_entry(self, entry_id):
        """The entry clicked on the circle editor: what it does; for a mode
        its name, instructions, where its words go and what comes back."""
        self._entry = entry_id
        self.entry_box.show()
        self._refresh_place_note()
        mode = self._mode_of(entry_id)
        widgets = (self.entry_name, self.entry_instr, self.entry_target, self.entry_output, self.entry_delete)
        if mode is None:
            name = next((e["name"] for e in pie.catalog({**self.pl_ring.cfg}, self._modes) if e["id"] == entry_id), "")
            self.entry_title.setText(name)
            if entry_id.startswith("builtin:lang:"):
                info = tr("Translates what you said into {language}, with the written-text model.", language=name)
            else:
                info = tr(self._BUILTIN_INFO.get(entry_id, "")) if self._BUILTIN_INFO.get(entry_id) else ""
            self.entry_info.setText(info)
            self.entry_info.show()
            for w in widgets:
                self._show(w, False)
            return
        self.entry_info.hide()
        for w in widgets:
            self._show(w, True)
        self.entry_title.setText(mode["name"])
        defaults = {m["instructions"] for m in pie.DEFAULT_MODES}
        for w in (self.entry_name, self.entry_instr, self.entry_target, self.entry_output):
            w.blockSignals(True)
        self.entry_name.setText(mode["name"])
        instr = mode.get("instructions", "")
        self.entry_instr.setPlainText(tr(instr) if instr in defaults else instr)
        self._fill_targets(mode.get("target") or "")
        self.entry_output.setCurrentIndex(max(self.entry_output.findData(mode.get("output") or pie.OUT_WINDOW), 0))
        for w in (self.entry_name, self.entry_instr, self.entry_target, self.entry_output):
            w.blockSignals(False)
        self._show(self.entry_output, bool(mode.get("target")))

    def _refresh_place_note(self):
        if hasattr(self, "entry_place_note"):
            self._show(self.entry_place_note, bool(self._entry) and self._entry not in self.pl_ring.slots)

    def _fill_targets(self, current):
        """Where a mode's words can go: the written-text model, each agent,
        or picked on the circle. An agent not set up yet says so."""
        names = {b.split(":", 1)[1] for b, _, _ in pie.agents({**self.pl_ring.cfg, **self._bot_cfg()})}
        self.entry_target.clear()
        self.entry_target.addItem(tr("Written-text model"), "")
        for key, label in (("bot", tr("Your bot (Hermes, Ollama …)")), ("claude", "Claude Code"), ("pi", "Pi")):
            self.entry_target.addItem(label if key in names else tr("{agent} (not set up)", agent=label), key)
        self.entry_target.addItem(tr("Choose on the circle, like \"Ask your bot\""), "choose")
        self.entry_target.setCurrentIndex(max(self.entry_target.findData(current), 0))

    def _mode_of(self, entry_id):
        if not entry_id.startswith("mode:"):
            return None
        return next((m for m in self._modes if pie.mode_id(m["name"]) == entry_id), None)

    def _entry_edited(self):
        mode = self._mode_of(self._entry)
        if mode is None:
            return
        back = {tr(m["instructions"]): m["instructions"] for m in pie.DEFAULT_MODES}
        text = self.entry_instr.toPlainText().strip()
        mode["instructions"] = back.get(text, text)
        mode["target"] = self.entry_target.currentData() or ""
        mode["output"] = self.entry_output.currentData() or pie.OUT_WINDOW
        if not mode["target"]:
            mode.pop("target", None)
            mode.pop("output", None)
        self._show(self.entry_output, bool(mode.get("target")))
        self.pl_ring.set_modes(list(self._modes))

    def _unique_name(self, name, mode=None):
        taken = {m["name"] for m in self._modes if m is not mode}
        base, n = name, 2
        while name in taken:
            name, n = f"{base} {n}", n + 1
        return name

    def _entry_renamed(self):
        mode = self._mode_of(self._entry)
        name = self.entry_name.text().strip()
        if mode is None or not name or name == mode["name"]:
            if mode is not None:
                self.entry_name.setText(mode["name"])
            return
        old_id, name = self._entry, self._unique_name(name, mode)
        mode["name"] = name
        self.entry_name.setText(name)
        self._entry = pie.mode_id(name)
        self.pl_ring.rename(old_id, self._entry)
        self.pl_ring.set_modes(list(self._modes))
        self.entry_title.setText(name)

    def _new_mode(self):
        name = self._unique_name(tr("My entry"))
        self._modes.append({"name": name, "instructions": ""})
        self.pl_ring.set_modes(list(self._modes))
        self.pl_ring.place(pie.mode_id(name))
        self._show_entry(pie.mode_id(name))
        self.pl_ring.selected = self._entry
        self.pl_ring.update()
        self.entry_name.setFocus()
        self.entry_name.selectAll()

    def _delete_mode(self):
        mode = self._mode_of(self._entry)
        if mode is None:
            return
        self._modes.remove(mode)
        self.pl_ring.rename(self._entry, "")
        self.pl_ring.set_modes(list(self._modes))
        self._entry = ""
        self.entry_box.hide()

    def _refresh_ask_wait(self):
        if hasattr(self, "ask_wait_row"):
            self.ask_wait_row.setVisible(self.pl_ring.waiting_ask())

    def _on_tab(self, index):
        """Back on the circle: it shows the agents as the Bot page has them now."""
        if index == self.TAB_CIRCLE and hasattr(self, "bot_url"):
            self.pl_ring.cfg = {**self.pl_ring.cfg, **self._bot_cfg()}
            self.pl_ring.set_modes(list(self._modes))

    def _bot_cfg(self):
        return {"bot_url": self.bot_url.text().strip(), "bot_key": self.bot_key.text().strip(),
                "bot_model": self.bot_model.text().strip(), "bot_send_context": self.bot_context.isChecked(),
                "bot_send_screenshot": self.bot_screenshot.isChecked(),
                "bot_reasoning": self.bot_reasoning.currentData(),
                "claude_code_enabled": self.claude_enabled.isChecked(),
                "claude_code_own_setup": self.claude_own.isChecked(),
                "pi_enabled": self.pi_enabled.isChecked(), "pi_own_setup": self.pi_own.isChecked(),
                "pi_model": self.pi_model.text().strip(),
                "claude_code_effort": self.claude_effort.currentData(),
                "pi_thinking": self.pi_thinking.currentData(),
                **({"claude_code_allowed_tools": []} if self._claude_forget else {})}

    def _forget_claude_tools(self):
        self._claude_forget = True
        self.claude_forget_btn.setEnabled(False)
        self.claude_forget_btn.setText(tr("Forgotten when you save"))

    def on_test_bot(self):
        self.bot_test_btn.setEnabled(False)
        self.bot_test_btn.setText(tr("Testing..."))
        QApplication.processEvents()
        c = self._bot_cfg()
        ok, msg = bot.test_connection(c["bot_url"], c["bot_key"], c["bot_model"])
        self.bot_test_btn.setEnabled(True)
        self.bot_test_btn.setText(tr("Test connection"))
        if ok:
            # Like the written-text source: a working bot is saved at once.
            self.bot_ready.emit(c)
            msg += "\n\n" + tr("Saved.")
        (QMessageBox.information if ok else QMessageBox.warning)(self, core.APP_NAME, msg)

    # ------------------------------------------------------------------ Circle
    def _build_circle_page(self):
        page = QWidget()
        v = QVBoxLayout(page)
        self.circle_intro = self._note(tr(
            "Hold the hotkey and move the mouse towards a place of the circle (or tap an arrow key); "
            "let go to write there. Without a move the dictation is typed as spoken."))
        v.addWidget(self.circle_intro)
        self.circle_off_note = self._note(tr(
            "The modes need a language model: set one up under \"Written text\". Until then "
            "the circle shows only \"Ask your bot\", if a bot is set up."), muted=False)
        self.circle_off_note.setStyleSheet(f"color: {theme.WARN};")
        v.addWidget(self.circle_off_note)
        count_row = QHBoxLayout()
        count_row.addWidget(QLabel(tr("Places:")))
        self.pie_count_box = QComboBox()
        for n in pie.COUNTS:
            self.pie_count_box.addItem(tr("{n} places", n=n), n)
        self.pie_count_box.setCurrentIndex(max(self.pie_count_box.findData(pie.place_count(self.cfg)), 0))
        count_row.addWidget(self.pie_count_box)
        count_row.addStretch(1)
        v.addLayout(count_row)
        self.pl_ring = pie.RingEditor(self.cfg)
        self.pie_count_box.currentIndexChanged.connect(
            lambda _: self.pl_ring.set_count(self.pie_count_box.currentData()))
        v.addWidget(self.pl_ring)
        # "Ask your bot" placed, but no agent yet: say so, one click to the Bot page.
        self.ask_wait_row = QWidget()
        wait = QHBoxLayout(self.ask_wait_row)
        wait.setContentsMargins(0, 0, 0, 0)
        self.ask_wait_note = self._note(tr("\"Ask your bot\" shows in the circle once an agent is set up: "
                                           "Hermes, Claude Code, Pi or any OpenAI-compatible server."), muted=False)
        self.ask_wait_note.setStyleSheet(f"color: {theme.WARN};")
        wait.addWidget(self.ask_wait_note, 1)
        ask_setup = QPushButton(tr("Set up an agent"))
        ask_setup.clicked.connect(lambda: self.tabs.setCurrentIndex(self.TAB_BOT))
        wait.addWidget(ask_setup, 0, Qt.AlignmentFlag.AlignTop)
        v.addWidget(self.ask_wait_row)
        self.pl_ring.changed.connect(self._refresh_ask_wait)
        row = QHBoxLayout()
        row.addWidget(self._note(tr("Drag an entry onto a place of the circle. Drag it off the circle to empty the place.")), 1)
        ring_reset = QPushButton(tr("Reset the circle"))
        ring_reset.clicked.connect(self.pl_ring.reset)
        row.addWidget(ring_reset, 0, Qt.AlignmentFlag.AlignTop)
        v.addLayout(row)

        # The entry clicked: what it does, and for a mode its name, its
        # instructions, where its words go and what comes back.
        self._modes = [dict(m) for m in pie.modes_for(self.cfg)]
        self._entry = ""                        # id of the entry shown
        add_row = QHBoxLayout()
        add_row.addWidget(self._note(tr("Click an entry to see what it does. Your own entries can go "
                                        "to the written-text model or to one of your agents.")), 1)
        add_btn = QPushButton(tr("+ Own entry"))
        add_btn.clicked.connect(self._new_mode)
        add_row.addWidget(add_btn, 0, Qt.AlignmentFlag.AlignTop)
        v.addLayout(add_row)
        self.entry_box = QWidget()
        self.entry_form = ef = QFormLayout(self.entry_box)
        ef.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        ef.setContentsMargins(0, 0, 0, 0)
        self.entry_title = self._section(ef, "")
        self.entry_place_note = self._note(tr("Not on the circle yet: drag it onto a place above, or choose "
                                              "more places."), muted=False)
        self.entry_place_note.setStyleSheet(f"color: {theme.WARN};")
        ef.addRow(self.entry_place_note)
        self.entry_info = self._note("", muted=False)
        ef.addRow(self.entry_info)
        self.entry_name = QLineEdit()
        self.entry_name.editingFinished.connect(self._entry_renamed)
        ef.addRow(tr("Name:"), self.entry_name)
        self.entry_instr = QPlainTextEdit()
        self.entry_instr.setFixedHeight(110)
        self.entry_instr.setPlaceholderText(tr("What should happen to your words? E.g. \"Rewrite this as a formal "
                                               "letter.\" or \"Put this on my to-do list.\""))
        self.entry_instr.textChanged.connect(self._entry_edited)
        ef.addRow(tr("Instructions:"), self.entry_instr)
        self.entry_target = QComboBox()
        self.entry_target.currentIndexChanged.connect(lambda _: self._entry_edited())
        ef.addRow(tr("Goes to:"), self.entry_target)
        self.entry_output = QComboBox()
        self.entry_output.addItem(tr("Answer window (Insert, follow-ups)"), pie.OUT_WINDOW)
        self.entry_output.addItem(tr("Typed straight in where the cursor is"), pie.OUT_TYPE)
        self.entry_output.currentIndexChanged.connect(lambda _: self._entry_edited())
        ef.addRow(tr("Answer:"), self.entry_output)
        self.entry_delete = QPushButton(tr("Remove this entry"))
        self.entry_delete.clicked.connect(self._delete_mode)
        ef.addRow("", self.entry_delete)
        self.entry_box.hide()
        v.addWidget(self.entry_box)
        self.pl_ring.picked.connect(self._show_entry)
        self.pl_ring.changed.connect(self._refresh_place_note)
        v.addStretch()
        return page

    # ------------------------------------------------------------------ Written text
    def _build_polish_page(self):
        page = QWidget()
        v = QVBoxLayout(page)
        f = QFormLayout()
        f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        cfg = self.cfg

        self.pl_enabled = QCheckBox(tr("Written text through the modes of the circle"))
        self.pl_enabled.setChecked(bool(cfg.get("polish_enabled", False)))
        self.pl_enabled.toggled.connect(self.on_polish_toggled)
        self.pl_enabled.toggled.connect(lambda on: self.circle_off_note.setVisible(not on))
        self.pl_enabled.setToolTip(tr(
            "Optional. A local Gemma 4 model (llama.cpp) removes filler words and\n"
            "false starts, fixes punctuation and spelling, and keeps your wording.\n"
            "If the model is slow or missing, the raw transcript is typed instead."
        ))
        f.addRow(self.pl_enabled)
        f.addRow(self._note(tr("A language model turns the dictation into tidy text, an email or a short "
                               "message, depending on where you move in the circle. Without a mode the "
                               "dictation is typed as spoken.")))
        self.pl_form = f

        self._section(f, tr("Language model"))
        self.pl_backend_box = QComboBox()
        self.pl_backend_box.addItem(tr("Built-in — Dictate downloads llama.cpp and a Gemma 4 model"), "builtin")
        self.pl_backend_box.addItem(tr("A server that is already running (Ollama, LM Studio, llama-server, vLLM …)"), "external")
        i = self.pl_backend_box.findData(cfg.get("polish_backend", "builtin"))
        self.pl_backend_box.setCurrentIndex(max(i, 0))
        self.pl_backend_box.currentIndexChanged.connect(self._refresh_polish_status)
        self.pl_backend_box.setMinimumContentsLength(20)
        self.pl_backend_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        f.addRow(tr("Model source:"), self.pl_backend_box)

        self.pl_ext_url = QLineEdit(cfg.get("polish_external_url") or core.DEFAULT_CONFIG["polish_external_url"])
        self.pl_ext_url.setPlaceholderText("http://127.0.0.1:11434/v1")
        self.pl_ext_url.setToolTip(tr(
            "Base URL of an OpenAI-compatible server, usually ending in /v1.\n"
            "Ollama: http://127.0.0.1:11434/v1   LM Studio: http://127.0.0.1:1234/v1\n"
            "llama-server: http://127.0.0.1:8080/v1   vLLM: http://host:8000/v1\n"
            "Text leaves this machine only if the URL points to another one."
        ))
        f.addRow(tr("Server URL:"), self.pl_ext_url)
        self.pl_ext_model = QLineEdit(cfg.get("polish_external_model") or "")
        self.pl_ext_model.setPlaceholderText(tr("e.g. gemma4:e2b — leave empty if the server serves one model"))
        f.addRow(tr("Model name:"), self.pl_ext_model)
        self.pl_ext_key = QLineEdit(cfg.get("polish_external_key") or "")
        self.pl_ext_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.pl_ext_key.setPlaceholderText(tr("optional"))
        f.addRow(tr("API key:"), self.pl_ext_key)
        self.pl_ext_test_btn = QPushButton(tr("Test connection"))
        self.pl_ext_test_btn.clicked.connect(self.on_test_external)
        f.addRow("", self.pl_ext_test_btn)

        self.pl_model_box = QComboBox()
        for mid, m in polish.MODELS.items():
            self.pl_model_box.addItem(tr(m["label"]), mid)
        i = self.pl_model_box.findData(cfg.get("polish_model", polish.DEFAULT_MODEL))
        self.pl_model_box.setCurrentIndex(max(i, 0))
        self.pl_model_box.currentIndexChanged.connect(self._refresh_polish_status)
        f.addRow(tr("Model:"), self.pl_model_box)

        self.pl_device_box = QComboBox()
        for did, label in polish.devices():
            self.pl_device_box.addItem(tr(label), did)
        i = self.pl_device_box.findData(cfg.get("polish_device", "auto"))
        self.pl_device_box.setCurrentIndex(max(i, 0))
        self.pl_device_box.currentIndexChanged.connect(self._refresh_polish_status)
        self.pl_device_box.setToolTip(tr(
            "Where llama.cpp runs the model.\n"
            "GPU: much faster, usually well under a second per dictation; the model\n"
            "    stays in VRAM (about 2.5 GB for E2B) while Dictate runs.\n"
            "CPU: works on any machine, but slower — expect a second or more per\n"
            "    dictation and several seconds for a long one, depending on the CPU.\n"
            "    Raise \"Give up after\" accordingly.\n"
            "Auto picks the NVIDIA build when an NVIDIA driver is present, else CPU.\n"
            "Changing this downloads the matching llama.cpp build (CUDA ~1.3 GB,\n"
            "Vulkan ~150 MB, CPU ~30 MB) and restarts the model."
        ))
        f.addRow(tr("Run on:"), self.pl_device_box)

        self.pl_status_label = QLabel()
        self.pl_status_label.setWordWrap(True)
        f.addRow(tr("Runtime + model:"), self.pl_status_label)
        self.pl_download_btn = QPushButton(tr("Download"))
        self.pl_download_btn.clicked.connect(self.on_download_polish)
        f.addRow("", self.pl_download_btn)
        self.pl_progress = QProgressBar()
        self.pl_progress.setRange(0, PROGRESS_STEPS)
        f.addRow("", self.pl_progress)
        self._downloading_polish = False

        self._section(f, tr("Your style"))
        f.addRow(self._note(tr("How you write — paste a few of your own texts (optional):"), muted=False))
        self.pl_style_edit = QPlainTextEdit(cfg.get("polish_style", "") or "")
        self.pl_style_edit.setPlaceholderText(tr("Your own messages, posts or mails. The model matches this voice."))
        self.pl_style_edit.setFixedHeight(110)
        f.addRow(self.pl_style_edit)

        f.addRow(self._note(tr("Email signature (optional) — added word for word below the email. "
                               "Leave empty if your mail program adds one:"), muted=False))
        self.pl_signature_edit = QPlainTextEdit(cfg.get("polish_signature", "") or "")
        self.pl_signature_edit.setPlaceholderText(tr("Best regards\nYour name"))
        self.pl_signature_edit.setToolTip(tr(
            "Added to every mode with {signature} in its instructions, like the Email mode."
        ))
        self.pl_signature_edit.setFixedHeight(70)
        f.addRow(self.pl_signature_edit)
        v.addLayout(f)
        v.addStretch()
        return page

    @staticmethod
    def _modes_from_text(text):
        """Modes as typed. The examples are shown in the interface language
        but kept in the wording the model was tested with."""
        back = {tr(m["instructions"]): m["instructions"] for m in pie.DEFAULT_MODES}
        modes = []
        for line in text.splitlines():
            if "=" in line:
                name, instr = line.split("=", 1)
                if name.strip():
                    instr = instr.strip()
                    modes.append({"name": name.strip(), "instructions": back.get(instr, instr)})
        return modes

    @staticmethod
    def _modes_to_text(cfg):
        defaults = {m["instructions"] for m in pie.DEFAULT_MODES}
        return "\n".join(f"{m.get('name', '')} = "
                         f"{tr(m['instructions']) if m.get('instructions') in defaults else m.get('instructions', '')}"
                         for m in pie.modes_for(cfg))

    @staticmethod
    def _profiles_to_text(cfg):
        profiles = cfg.get("polish_profiles")
        if profiles is None:
            profiles = polish.DEFAULT_PROFILES
        lines = [f"{p.get('match', '')} = {p.get('instructions', '')}" for p in profiles]
        lines.append("* = " + (cfg.get("polish_default_instructions") or polish.DEFAULT_INSTRUCTIONS))
        return "\n".join(lines)

    def _polish_cfg(self):
        """The polishing part of the config as currently shown in the dialog."""
        profiles, default = [], ""
        for line in self.pl_profiles_edit.toPlainText().splitlines():
            if "=" not in line:
                continue
            m, instr = line.split("=", 1)
            m, instr = m.strip(), instr.strip()
            if m == "*":
                default = instr
            elif m:
                profiles.append({"match": m, "instructions": instr})
        modes = list(self._modes)
        if self.cfg.get("polish_modes") is None and modes == pie.modes_for({}):
            modes = None        # still the examples: keep following them
        return {
            "ui_language":     self.lang_box.currentData(),
            "polish_modes":    modes,
            "pie_slots":       self.pl_ring.slot_ids(),
            "pie_count":       self.pl_ring.count(),
            "polish_enabled":  self.pl_enabled.isChecked(),
            "polish_backend":  self.pl_backend_box.currentData(),
            "polish_external_url":   self.pl_ext_url.text().strip(),
            "polish_external_model": self.pl_ext_model.text().strip(),
            "polish_external_key":   self.pl_ext_key.text().strip(),
            "polish_model":    self.pl_model_box.currentData(),
            "polish_device":   self.pl_device_box.currentData(),
            "polish_threads":  int(self.pl_threads_box.value()),
            "polish_timeout":  float(self.pl_timeout_box.value()),
            "polish_style":    self.pl_style_edit.toPlainText().strip(),
            "polish_signature": self.pl_signature_edit.toPlainText().strip(),
            "polish_default_instructions": default,
            "polish_profiles": profiles,
        }

    def on_test_external(self):
        self.pl_ext_test_btn.setEnabled(False)
        self.pl_ext_test_btn.setText(tr("Testing..."))
        QApplication.processEvents()
        ok, msg = polish.test_external(self.pl_ext_url.text(), self.pl_ext_key.text(), self.pl_ext_model.text())
        self.pl_ext_test_btn.setEnabled(True)
        self.pl_ext_test_btn.setText(tr("Test connection"))
        if ok:
            if self._switch_polish_on():
                msg += "\n\n" + tr("Written text is now switched on and saved. Hold the hotkey to see the circle.")
            self._save_polish_source()
        (QMessageBox.information if ok else QMessageBox.warning)(self, core.APP_NAME, msg)

    def _save_polish_source(self):
        pc = self._polish_cfg()
        self.polish_source_ready.emit({k: pc[k] for k in self.POLISH_SOURCE_KEYS})

    def _switch_polish_on(self):
        """A model source was just set up (server answered, download finished):
        switch written text on, unless the user turned it off in this dialog.
        Returns True when it changed the switch."""
        if self.pl_enabled.isChecked() or self._pl_user_toggled:
            return False
        self.pl_enabled.blockSignals(True)
        self.pl_enabled.setChecked(True)
        self.pl_enabled.blockSignals(False)
        self.circle_off_note.setVisible(False)
        return True

    def _refresh_polish_status(self):
        ext = self.pl_backend_box.currentData() == "external"
        self.circle_off_note.setVisible(not self.pl_enabled.isChecked())
        for w in (self.pl_ext_url, self.pl_ext_model, self.pl_ext_key, self.pl_ext_test_btn):
            self._show(w, ext)
        for w in (self.pl_model_box, self.pl_device_box, self.pl_threads_box,
                  self.pl_status_label, self.pl_download_btn):
            self._show(w, not ext)
        self._show(self.pl_progress, not ext and self._downloading_polish)
        if ext:
            return
        if not polish.supported():
            self.pl_status_label.setText(tr("Not available on this platform."))
            self.pl_download_btn.setEnabled(False)
            return
        pc = self._polish_cfg()
        if polish.installed(pc):
            self.pl_status_label.setText(tr("Installed and ready (llama.cpp {build}, {device}).",
                                            build=polish.LLAMA_BUILD, device=polish.resolve_device(pc["polish_device"])))
            self.pl_download_btn.setText(tr("Re-download"))
        else:
            need = polish.download_size_mb(pc)
            free = polish.free_space_mb()
            self.pl_status_label.setText(tr("Not installed. Download is about {need} GB; {free} GB free on disk.",
                                            need=f"{need / 1000:.1f}", free=f"{free / 1000:.1f}"))
            self.pl_download_btn.setText(tr("Download (~{need} GB)", need=f"{need / 1000:.1f}"))
        self.pl_download_btn.setEnabled(True)

    def _ask_model_source(self):
        """Nothing is installed and the user just switched polishing on. Most
        people already run a model somewhere; ask before fetching gigabytes.
        Returns 'external', 'download' or 'cancel'."""
        pc = self._polish_cfg()
        need = polish.download_size_mb(pc) / 1000
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr("Brepper Dictate — written text"))
        box.setText(tr("Written text needs a language model."))
        box.setInformativeText(tr(
            "Do you already run one (Ollama, LM Studio, llama-server, vLLM …)? Then Dictate "
            "only sends requests to it and downloads nothing.\n\n"
            "Otherwise Dictate can download llama.cpp and Gemma 4 (about {need} GB) into "
            "{dir}. Nothing is downloaded until you confirm.",
            need=f"{need:.1f}", dir=polish.RUNTIME_DIR.parent))
        b_ext = box.addButton(tr("Use my running server"), QMessageBox.ButtonRole.AcceptRole)
        b_dl = box.addButton(tr("Download Gemma 4 ({need} GB)", need=f"{need:.1f}"), QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is b_ext:
            return "external"
        if box.clickedButton() is b_dl:
            return "download"
        return "cancel"

    def on_polish_toggled(self, on):
        self._pl_user_toggled = True
        if not on or polish.installed(self._polish_cfg()):
            return
        choice = self._ask_model_source()
        if choice == "external":
            self.pl_backend_box.setCurrentIndex(self.pl_backend_box.findData("external"))
            self.pl_ext_url.setFocus()
        elif choice == "download":
            self.pl_backend_box.setCurrentIndex(self.pl_backend_box.findData("builtin"))
            self._start_polish_download()
        else:
            self.pl_enabled.blockSignals(True)
            self.pl_enabled.setChecked(False)
            self.pl_enabled.blockSignals(False)

    def on_download_polish(self):
        pc = self._polish_cfg()
        need = polish.download_size_mb(pc)
        free = polish.free_space_mb()
        if need:
            ok = QMessageBox.question(
                self, tr("Brepper Dictate — download"),
                tr("Download about {need} GB (llama.cpp {build} for {device} and {model}) into\n"
                   "{dir}?\n\n{free} GB free on that disk.",
                   need=f"{need / 1000:.1f}", build=polish.LLAMA_BUILD,
                   device=polish.resolve_device(pc["polish_device"]),
                   model=polish.MODELS[pc["polish_model"]]["label"].split(" (")[0],
                   dir=polish.RUNTIME_DIR.parent, free=f"{free / 1000:.1f}"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ok != QMessageBox.StandardButton.Yes:
                return
        self._start_polish_download()

    def _start_polish_download(self):
        self.pl_download_btn.setEnabled(False)
        self.pl_download_btn.setText(tr("Downloading..."))
        self.pl_status_label.setText(tr("Starting download..."))
        self._downloading_polish = True
        _show_fraction(self.pl_progress, None)   # busy until the first byte count arrives
        self._show(self.pl_progress, True)
        pc = self._polish_cfg()
        threading.Thread(target=self._polish_download_worker, args=(pc,), daemon=True).start()

    def _polish_download_worker(self, pc):
        try:
            polish.download_all(pc, progress_cb=lambda m: self._pl_status.emit(m),
                                fraction_cb=lambda f: self._pl_fraction.emit(f))
            self._pl_done.emit(True, tr("Installed."))
        except Exception as e:
            self._pl_done.emit(False, tr("Download failed: {err}", err=e))

    def _on_polish_download_done(self, ok, msg):
        self._downloading_polish = False
        self._show(self.pl_progress, False)
        self.pl_status_label.setText(msg)
        self.pl_download_btn.setEnabled(True)
        self.pl_download_btn.setText(tr("Re-download") if ok else tr("Retry download"))
        if ok:
            self._switch_polish_on()
            self._save_polish_source()

    def on_provider_changed(self):
        # Persist edits to the previously-shown provider's key (if any) before
        # swapping the display to the newly selected provider.
        prev = getattr(self, "_shown_provider", None)
        if prev is not None and prev in self._keys:
            self._keys[prev] = self.api_key_edit.text().strip()

        pid = self.provider_box.currentData()
        pdef = core.PROVIDERS[pid]
        self._shown_provider = pid
        is_local = pdef.get("is_local", False)

        # HTTP-provider widgets
        if not is_local:
            self.api_key_label.setText(tr("{label} API key:", label=tr(pdef["label"])))
            self.api_key_edit.setText(self._keys.get(pid, ""))
            self.api_key_edit.setPlaceholderText(f"{pdef['key_prefix']}...")

        # Toggle row visibility. QFormLayout.setRowVisible(widget, bool) hides
        # both the field and its label.
        self._show(self.api_key_wrap, not is_local)
        self._show(self.server_url_edit, pid == "dictate_server")
        self._show(self.model_box, len(pdef["models"]) > 1 or not is_local)
        self._show(self.test_btn, not is_local)
        self._show(self.local_status_label, is_local)
        self._show(self.local_download_btn, is_local)
        self._show(self.local_progress, is_local and self._downloading_local)
        self._show(self.local_threads_box, is_local)
        self._show(self.adv_stt_none, not is_local)

        # Hint text at the bottom of the dialog.
        if is_local:
            self.hint.setText(tr(
                "Runs entirely offline on your CPU. Models: parakeet-primeline (German) or NVIDIA "
                "Parakeet TDT 0.6B v3 (25 languages, it finds the language itself), each ~650 MB, "
                "CC-BY-4.0. Attribution: primeline · NVIDIA · "
                "<a href='https://github.com/k2-fsa/sherpa-onnx'>k2-fsa/sherpa-onnx</a>."
            ))
        elif pid == "openai":
            self.hint.setText(tr(
                "OpenAI key: <a href='https://platform.openai.com/api-keys'>platform.openai.com/api-keys</a>."
            ))
        else:
            self.hint.setText(tr(
                "Get a free Groq API key at <a href='https://console.groq.com'>console.groq.com</a>."
            ))

        # The saved model while the saved provider is shown; another provider starts on its default.
        self.refresh_model_box(self.cfg.get("model") if pid == self.cfg.get("provider") else pdef["default_model"])
        if is_local:
            self._refresh_local_status()

    def _refresh_local_status(self):
        try:
            import local_stt
            installed = local_stt.model_installed(self.model_box.currentData() or "")
        except ImportError:
            self.local_status_label.setText(tr(
                "sherpa-onnx not installed — run: pip install sherpa-onnx huggingface_hub"
            ))
            self.local_download_btn.setEnabled(False)
            self.local_download_btn.setText(tr("Download model (~640 MB)"))
            return
        if installed:
            self.local_status_label.setText(tr("Installed and ready."))
            self.local_download_btn.setEnabled(True)
            self.local_download_btn.setText(tr("Re-download model"))
        else:
            self.local_status_label.setText(tr("Not installed."))
            self.local_download_btn.setEnabled(True)
            self.local_download_btn.setText(tr("Download model (~640 MB)"))

    def on_download_model(self):
        self._dl_model = self.model_box.currentData() or ""
        self.local_download_btn.setEnabled(False)
        self.local_download_btn.setText(tr("Downloading..."))
        self.local_status_label.setText(tr("Starting download..."))
        self._downloading_local = True
        _show_fraction(self.local_progress, None)   # busy until the first byte count arrives
        self._show(self.local_progress, True)
        threading.Thread(target=self._download_worker, daemon=True).start()

    def _download_worker(self):
        try:
            import local_stt
            local_stt.download_model(progress_cb=lambda m: self._dl_status.emit(m),
                                     fraction_cb=lambda f: self._dl_fraction.emit(f), model=self._dl_model)
            self._dl_done.emit(True, tr("Installed."))
        except Exception as e:
            self._dl_done.emit(False, tr("Download failed: {err}", err=e))

    def _on_download_done(self, ok, msg):
        self._downloading_local = False
        self._show(self.local_progress, False)
        self.local_status_label.setText(msg)
        self.local_download_btn.setEnabled(True)
        self.local_download_btn.setText(tr("Re-download model") if ok else tr("Retry download"))

    def refresh_model_box(self, preferred_model):
        pid = self.provider_box.currentData()
        pdef = core.PROVIDERS[pid]
        self.model_box.blockSignals(True)
        self.model_box.clear()
        for label, mid in pdef["models"]:
            self.model_box.addItem(tr(label), mid)
        i = self.model_box.findData(preferred_model)
        if i < 0:
            i = self.model_box.findData(pdef["default_model"])
        self.model_box.setCurrentIndex(max(i, 0))
        self.model_box.blockSignals(False)

    def on_test(self):
        key = self.api_key_edit.text().strip()
        if not key:
            QMessageBox.warning(self, core.APP_NAME, tr("Enter an API key first."))
            return
        self.test_btn.setEnabled(False)
        self.test_btn.setText(tr("Testing..."))
        QApplication.processEvents()
        ok = core.test_api_key(key, self.provider_box.currentData(),
                               cfg={"server_url": self.server_url_edit.text().strip()})
        self.test_btn.setEnabled(True)
        self.test_btn.setText(tr("Test API key"))
        if ok:
            QMessageBox.information(self, core.APP_NAME, tr("API key works."))
        else:
            QMessageBox.warning(self, core.APP_NAME, tr("API key rejected."))

    def values(self):
        # Sync current field back into the per-provider cache first, but only
        # if the shown provider actually has a key_field (local providers don't).
        pid = self.provider_box.currentData()
        if pid in self._keys:
            self._keys[pid] = self.api_key_edit.text().strip()
        hotkey = self.key_box.currentData()
        # The dictation hotkey wins; the same key cannot do two things.
        paste_key = self.paste_key_box.currentData()
        copy_key = self.copy_key_box.currentData()
        # A model source set up in this dialog (new backend or new server URL)
        # switches written text on, as a successful test or download does.
        pc = self._polish_cfg()
        old_source = (self.cfg.get("polish_backend", "builtin"), (self.cfg.get("polish_external_url") or "").strip())
        new_source = (pc["polish_backend"], pc["polish_external_url"])
        if new_source != old_source and polish.installed(pc):
            self._switch_polish_on()
            pc["polish_enabled"] = self.pl_enabled.isChecked()
        return {
            "paste_last_key":        "" if paste_key == hotkey else paste_key,
            "copy_last_key":         "" if copy_key in (hotkey, paste_key) else copy_key,
            "history_days":          int(self.history_box.currentData()),
            "update_feed":           self.update_feed_edit.text().strip(),
            "provider":              pid,
            "api_key":               self._keys.get("groq", ""),
            "openai_api_key":        self._keys.get("openai", ""),
            "mode":                  self.mode_box.currentData(),
            "key":                   self.key_box.currentData(),
            "disable_capslock":      self.capslock_box.isChecked(),
            "model":                 self.model_box.currentData(),
            "threshold":             float(self.threshold_box.value()),
            "vocabulary":            self.vocab_edit.toPlainText().strip(),
            "local_stt_num_threads": int(self.local_threads_box.value()),
            "server_url":            self.server_url_edit.text().strip() or core.DEFAULT_CONFIG["server_url"],
            "server_token":          self._keys.get("dictate_server", ""),
            **pc,
            **self._bot_cfg(),
        }


def make_tray_icon():
    """The same mark as on the desktop and in the start menu, so Brepper is
    found at once among the tray icons. macOS keeps the plain microphone:
    its menu bar draws every icon in one colour."""
    if sys.platform == "darwin":
        return make_mic_icon()
    return make_app_icon()


def make_mic_icon(color="#2b2b2b", size=64):
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 64, size / 64)
    _paint_mic(p, color)
    p.end()
    return QIcon(pix)


def _paint_mic(p, color):
    """The microphone on a 64 x 64 grid."""
    p.setBrush(QColor(color))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(22, 8, 20, 32, 10, 10)
    p.setPen(QColor(color))
    p.setBrush(Qt.GlobalColor.transparent)
    pen = p.pen()
    pen.setWidth(4)
    p.setPen(pen)
    p.drawArc(16, 28, 32, 24, 0, -180 * 16)
    p.drawLine(32, 50, 32, 58)
    p.drawLine(22, 58, 42, 58)


APP_ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)


def _app_icon_pixmap(size):
    """The application icon: the Brepper Dictate mark, a signal-green disc with
    four voice bars on an ink rounded square (the same mark as the phone app)."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 64, size / 64)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(theme.INK))
    p.drawRoundedRect(0, 0, 64, 64, 14, 14)
    p.setBrush(QColor(theme.SIGNAL))
    p.drawEllipse(9, 9, 46, 46)
    p.setBrush(QColor(theme.INK))
    for x, top, height in ((19, 27, 10), (26, 20, 24), (33, 24, 16), (40, 28, 8)):
        p.drawRoundedRect(x, top, 5, height, 2.5, 2.5)
    p.end()
    return pix


def make_app_icon():
    icon = QIcon()
    for size in APP_ICON_SIZES:
        icon.addPixmap(_app_icon_pixmap(size))
    return icon


def write_app_icon(path):
    """Write the application icon as a Windows .ico holding every size, so
    small places get a sharp picture instead of a scaled-down 256 px one."""
    images = []
    for size in APP_ICON_SIZES:
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        if not _app_icon_pixmap(size).save(buf, "PNG"):
            raise RuntimeError(f"could not draw the {size} px icon")
        images.append((size, bytes(buf.data())))
    offset = 6 + 16 * len(images)
    header = struct.pack("<HHH", 0, 1, len(images))
    for size, png in images:
        header += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
    with open(path, "wb") as f:
        f.write(header + b"".join(png for _, png in images))


INFO_SEPARATOR = "   ·   "
STATUS_STYLES = {
    "ready":        (theme.SURFACE, theme.TEXT),
    "recording":    (theme.SIGNAL, theme.INK),
    "transcribing": (theme.WARN_SOFT, theme.WARN),
    "error":        (theme.ERROR_SOFT, theme.ERROR),
}


HISTORY_ROWS_MAX = 1000    # newest matches shown; the search reaches the rest


def _number(n):
    """12345 -> "12,345" (English) or "12.345" (German)."""
    s = f"{n:,}"
    return s.replace(",", ".") if i18n.language() == "de" else s


class StatusLabel(QLabel):
    """The big status of the main window, on one line: a long text (a mode
    with its pieces, an error) gets a smaller font, down to the lead size,
    then ends in "…", the whole of it in the tooltip. It never widens the
    window, which grew to fit such a text and stayed that wide."""

    def __init__(self, text=""):
        super().__init__()
        self._full, self._frame = "", ""
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.set_status(text, "")

    def text(self):
        return self._full

    def set_status(self, text, frame_css):
        """text, and the style besides the font (padding, colours, border)."""
        self._full, self._frame = text, frame_css
        self.setToolTip("")
        self._fit()

    def _pad(self):
        m = re.search(r"padding:\s*(\d+)px", self._frame)
        return (int(m.group(1)) if m else 0) + 1          # and the border

    def _font(self, size):
        font = QFont(self.font())
        family = theme.heading_family()
        if family:
            font.setFamily(family)
        font.setPixelSize(size)
        font.setWeight(QFont.Weight.Bold)
        return font

    def _fit(self):
        room = self.width() - 2 * self._pad()
        size, text = theme.TYPE["display"], self._full
        if room > 0:
            while size > theme.TYPE["lead"] and QFontMetrics(self._font(size)).horizontalAdvance(text) > room:
                size -= 1
            metrics = QFontMetrics(self._font(size))
            if metrics.horizontalAdvance(text) > room:
                text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, room)
                self.setToolTip(self._full)
        css = f"{theme.heading_css(size, 700)} {self._frame}"
        if css != self.styleSheet():         # a new style sheet lays the label out anew
            self.setStyleSheet(css)
        # As high as with the big font, so the window below does not jump.
        self.setFixedHeight(QFontMetrics(self._font(theme.TYPE["display"])).height() + 2 * self._pad())
        super().setText(text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


class HistoryWindow(QWidget):
    """The dictation history with search, and the statistics drawn from it."""

    def __init__(self, main):
        super().__init__(None, Qt.WindowType.Window)
        self.main = main
        self.entries = []
        self.shown = []
        self.here = history.computer_name()
        self.setWindowTitle(tr("Brepper Dictate — History"))
        self.setWindowIcon(make_app_icon())
        self.resize(780, 560)

        page = QWidget()
        v = QVBoxLayout(page)
        self.off_note = QLabel(tr("The history is switched off in Settings; nothing is stored."))
        self.off_note.setStyleSheet(f"color: {theme.ERROR};")
        v.addWidget(self.off_note)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search in text, as spoken, program ..."))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._fill)
        self.origin = QComboBox()
        for label, which in ((tr("All"), history.FILTER_ALL), (tr("This PC"), history.FILTER_HERE),
                             (tr("Phones"), history.FILTER_PHONES),
                             (tr("Other computers"), history.FILTER_COMPUTERS)):
            self.origin.addItem(label, which)
        self.origin.setToolTip(tr("Dictations of phones and other computers are kept here only when you "
                                  "asked for it in \"Connect devices\" and the person agreed on their device."))
        self.origin.currentIndexChanged.connect(self._fill)
        row = QHBoxLayout()
        row.addWidget(self.search, 1)
        row.addWidget(self.origin)
        v.addLayout(row)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([tr("Time"), tr("From"), tr("Program"), tr("Words"), tr("Text")])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        head = self.table.horizontalHeader()
        for col in range(4):
            head.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._show_selected)
        v.addWidget(self.table, 3)
        self.meta = QLabel()
        self.meta.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        v.addWidget(self.meta)
        texts = QHBoxLayout()
        self.written = QPlainTextEdit()
        self.spoken = QPlainTextEdit()
        for label, box in ((tr("Written text"), self.written), (tr("As spoken"), self.spoken)):
            col = QVBoxLayout()
            col.addWidget(QLabel(label))
            box.setReadOnly(True)
            col.addWidget(box)
            texts.addLayout(col)
        v.addLayout(texts, 2)
        buttons = QHBoxLayout()
        self.copy_btn = QPushButton(tr("Copy written text"))
        self.copy_btn.clicked.connect(lambda: self._selected_do(lambda e: self.main.copy_last(e["text"])))
        self.copy_raw_btn = QPushButton(tr("Copy as spoken"))
        self.copy_raw_btn.setToolTip(tr("The transcript before the written-text model changed it."))
        self.copy_raw_btn.clicked.connect(lambda: self._selected_do(lambda e: self.main.copy_last(e["raw"])))
        self.insert_btn = QPushButton(tr("Insert again"))
        self.insert_btn.setToolTip(tr("Hides this window and inserts the written text where the cursor was."))
        self.insert_btn.clicked.connect(self._insert_again)
        self.clear_btn = QPushButton(tr("Delete history"))
        self.clear_btn.clicked.connect(self._clear)
        for b in (self.copy_btn, self.copy_raw_btn, self.insert_btn):
            buttons.addWidget(b)
        buttons.addStretch()
        buttons.addWidget(self.clear_btn)
        v.addLayout(buttons)

        self.tabs = QTabWidget()
        self.tabs.addTab(page, tr("History"))
        self.tabs.addTab(self._build_talks_page(), tr("Conversations"))
        self.tabs.addTab(self._build_stats_page(), tr("Statistics"))
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)

    # --- the conversations with a bot (conversations.py) ----------------------------

    def _build_talks_page(self):
        self.talks, self.talks_shown = [], []
        page = QWidget()
        v = QVBoxLayout(page)
        self.talk_search = QLineEdit()
        self.talk_search.setPlaceholderText(tr("Search in questions and answers ..."))
        self.talk_search.setClearButtonEnabled(True)
        self.talk_search.textChanged.connect(self._fill_talks)
        v.addWidget(self.talk_search)
        self.talk_table = QTableWidget(0, 4)
        self.talk_table.setHorizontalHeaderLabels([tr("Time"), tr("Bot"), tr("Program"), tr("Question")])
        self.talk_table.verticalHeader().setVisible(False)
        self.talk_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.talk_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.talk_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        head = self.talk_table.horizontalHeader()
        for col in range(3):
            head.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.talk_table.itemSelectionChanged.connect(self._show_talk)
        self.talk_table.doubleClicked.connect(lambda _: self._open_talk())
        v.addWidget(self.talk_table, 2)
        self.talk_meta = QLabel()
        self.talk_meta.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        self.talk_meta.setWordWrap(True)
        v.addWidget(self.talk_meta)
        self.talk_view = QTextBrowser()
        self.talk_view.setOpenExternalLinks(True)
        v.addWidget(self.talk_view, 3)
        buttons = QHBoxLayout()
        self.talk_open_btn = QPushButton(tr("Open in Brepper"))
        self.talk_open_btn.setDefault(True)
        self.talk_open_btn.setToolTip(tr("Opens the conversation in an answer window; a follow-up carries it on."))
        self.talk_open_btn.clicked.connect(self._open_talk)
        self.talk_term_btn = QPushButton(tr("Continue in terminal"))
        self.talk_term_btn.setToolTip(tr("Opens this conversation in a terminal, with everything said so far."))
        self.talk_term_btn.clicked.connect(self._talk_in_terminal)
        self.talk_del_btn = QPushButton(tr("Delete"))
        self.talk_del_btn.clicked.connect(self._delete_talk)
        self.talk_clear_btn = QPushButton(tr("Delete all conversations"))
        self.talk_clear_btn.clicked.connect(self._clear_talks)
        for b in (self.talk_open_btn, self.talk_term_btn, self.talk_del_btn):
            buttons.addWidget(b)
        buttons.addStretch()
        buttons.addWidget(self.talk_clear_btn)
        v.addLayout(buttons)
        return page

    @staticmethod
    def _bot_label(e) -> str:
        kind = (e.get("resume") or {}).get("kind", "")
        return {"claude": "Claude", "pi": "Pi"}.get(e.get("backend"), "Hermes" if kind == "hermes" else tr("Bot"))

    def _refresh_talks(self):
        try:
            self.talks = conversations.load(self.main.cfg)
        except Exception as e:
            core.log.exception("could not read the conversations")
            self.talks = []
            self.talk_meta.setText(tr("Could not read the conversations: {err}", err=e))
        self._fill_talks()

    def _fill_talks(self):
        self.talks_shown = conversations.search(self.talks, self.talk_search.text())[:HISTORY_ROWS_MAX]
        self.talk_table.setRowCount(len(self.talks_shown))
        for row, e in enumerate(self.talks_shown):
            app, _ = answer.window_heading(wm.WMInfo(app_name=e.get("app") or "", window_title=e.get("title") or ""))
            cells = ((e.get("updated") or "")[:16].replace("T", " "), self._bot_label(e), app,
                     " ".join((e.get("question") or "").split())[:200])
            for col, value in enumerate(cells):
                self.talk_table.setItem(row, col, QTableWidgetItem(value))
        if self.talks_shown:
            self.talk_table.selectRow(0)
        self._show_talk()

    def _talk(self):
        rows = self.talk_table.selectionModel().selectedRows() if self.talk_table.selectionModel() else []
        return self.talks_shown[rows[0].row()] if rows and rows[0].row() < len(self.talks_shown) else None

    def _show_talk(self):
        e = self._talk()
        self.talk_open_btn.setEnabled(e is not None)
        self.talk_del_btn.setEnabled(e is not None)
        self.talk_term_btn.setEnabled(bool(e and e.get("resume")))
        self.talk_clear_btn.setEnabled(bool(self.talks))
        if e is None:
            self.talk_view.clear()
            self.talk_meta.setText(
                tr("The history is switched off in Settings; conversations are not kept either.")
                if not history.enabled(self.main.cfg) else
                tr("No conversations yet. Each one with \"Ask a bot\" is kept here.") if not self.talks else "")
            return
        app, title = answer.window_heading(wm.WMInfo(app_name=e.get("app") or "", window_title=e.get("title") or "",
                                                     url=e.get("url") or ""))
        parts = [(e.get("started") or "")[:16].replace("T", " "), self._bot_label(e)]
        if e.get("model"):
            parts.append(e["model"])
        if app or title:
            parts.append(" — ".join(x for x in (app, title) if x))
        turns = int(e.get("turns") or 1)
        parts.append(tr("1 question") if turns == 1 else tr("{n} questions", n=turns))
        self.talk_meta.setText(" · ".join(parts))
        question = "**" + answer._md_escape(e.get("question") or "") + "**\n\n"
        self.talk_view.setMarkdown(question + (e.get("prefix") or "") + (e.get("text") or ""))
        answer.style_links(self.talk_view.document())

    def _open_talk(self):
        e = self._talk()
        if e is not None:
            self.main.open_conversation(e)

    def _talk_in_terminal(self):
        e = self._talk()
        if e is not None and e.get("resume"):
            note = self.main.open_in_terminal(e["resume"])
            if note:
                self.talk_meta.setText(note)

    def _delete_talk(self):
        e = self._talk()
        if e is not None:
            conversations.delete(e.get("id"))
            self._refresh_talks()

    def _clear_talks(self):
        ok = QMessageBox.question(self, tr("Brepper Dictate — History"),
                                  tr("Delete all conversations with the bot on this computer?"),
                                  QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                  QMessageBox.StandardButton.No)
        if ok == QMessageBox.StandardButton.Yes:
            conversations.clear()
            self._refresh_talks()

    def _build_stats_page(self):
        page = QWidget()
        f = QFormLayout(page)
        self.stat_labels = {}
        for key, label in (("words", tr("Words in total:")), ("words_today", tr("Words today:")),
                           ("words_week", tr("Words this week:")), ("wpm", tr("Words per minute:")),
                           ("streak", tr("Days in a row:")), ("longest_streak", tr("Longest run of days:")),
                           ("dictations", tr("Dictations:")), ("seconds", tr("Minutes spoken:")),
                           ("active_days", tr("Active days:")), ("saved_seconds", tr("Time saved:")),
                           ("top_apps", tr("Top programs:")), ("by_source", tr("Computers and phones:")),
                           ("by_device", tr("By device:"))):
            lbl = QLabel()
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.stat_labels[key] = lbl
            f.addRow(label, lbl)
        self.stats_note = QLabel()
        self.stats_note.setWordWrap(True)
        self.stats_note.setStyleSheet(f"color: {theme.TEXT_MUTED}; padding-top: 12px;")
        f.addRow(self.stats_note)
        return page

    def refresh(self):
        try:
            self.entries = history.load(self.main.cfg)
        except Exception as e:
            core.log.exception("could not read the history")
            self.entries = []
            self.meta.setText(tr("Could not read the history: {err}", err=e))
        self.off_note.setVisible(not history.enabled(self.main.cfg))
        self._fill()
        self._fill_stats()
        self._refresh_talks()

    def _origin_label(self, e) -> str:
        """The device a line came from; this PC under its own word."""
        device = history.device_of(e, self.here)
        if history.source_of(e) == history.SOURCE_PC and device == self.here:
            return tr("This PC")
        return device or (tr("Phone") if history.source_of(e) == history.SOURCE_PHONE else tr("Computer"))

    def _fill(self):
        which = self.origin.currentData() or history.FILTER_ALL
        mine = history.from_where(self.entries, which, self.here)
        self.shown = history.search(mine, self.search.text())[:HISTORY_ROWS_MAX]
        self.table.setRowCount(len(self.shown))
        for row, e in enumerate(self.shown):
            when = e["time"][:16].replace("T", " ")
            cells = (when, self._origin_label(e), e.get("app") or "", _number(int(e.get("words") or 0)),
                     " ".join((e.get("text") or "").split())[:200])
            for col, value in enumerate(cells):
                item = QTableWidgetItem(value)
                if col == 1:
                    phone = history.source_of(e) == history.SOURCE_PHONE
                    item.setIcon(theme.icon("phone" if phone else "pc"))
                    item.setToolTip(tr("Dictated on a phone") if phone else tr("Dictated on a computer"))
                if col == 3:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(row, col, item)
        if self.shown:
            self.table.selectRow(0)
        self._show_selected()

    def _selected(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        return self.shown[rows[0].row()] if rows and rows[0].row() < len(self.shown) else None

    def _show_selected(self):
        e = self._selected()
        for b in (self.copy_btn, self.copy_raw_btn, self.insert_btn):
            b.setEnabled(e is not None)
        if e is None:
            self.written.clear()
            self.spoken.clear()
            self.meta.setText(tr("No dictations yet.") if not self.entries else "")
            return
        self.written.setPlainText(e.get("text") or "")
        self.spoken.setPlainText(e.get("raw") or "")
        parts = [e["time"][:19].replace("T", " "), self._origin_label(e)]
        if e.get("app") or e.get("title"):
            parts.append(" — ".join(x for x in (e.get("app"), e.get("title")) if x))
        parts.append(tr("{secs} s audio", secs=f"{float(e.get('seconds') or 0):.1f}"))
        parts.append(tr("{n} words", n=_number(int(e.get("words") or 0))))
        if e.get("provider"):
            parts.append(e["provider"])
        if e.get("mode"):
            parts.append(tr("mode {name}", name=e["mode"]))
        self.meta.setText(" · ".join(parts))

    def _selected_do(self, fn):
        e = self._selected()
        if e is not None:
            fn(e)

    def _insert_again(self):
        e = self._selected()
        if e is None:
            return
        self.hide()
        self.main.paste_last(refocus=True, text=e.get("text") or "")

    def _clear(self):
        ok = QMessageBox.question(self, tr("Brepper Dictate — History"), tr("Delete the whole history on this computer?"),
                                  QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                  QMessageBox.StandardButton.No)
        if ok == QMessageBox.StandardButton.Yes:
            history.clear()
            self.refresh()

    def _fill_stats(self):
        s = history.stats(self.entries, here=self.here)
        lab = self.stat_labels
        for key in ("words", "words_today", "words_week", "wpm", "dictations"):
            lab[key].setText(_number(s[key]))
        lab["streak"].setText(tr("{n} days", n=s["streak"]))
        lab["longest_streak"].setText(tr("{n} days", n=s["longest_streak"]))
        lab["top_apps"].setText("\n".join(f"{app or tr('(unknown)')}: {_number(n)}" for app, n in s["top_apps"])
                                or "—")
        lab["seconds"].setText(_number(round(s["seconds"] / 60)))
        lab["active_days"].setText(_number(s["active_days"]))
        lab["saved_seconds"].setText(tr("about {n} min (typing at {wpm} words a minute)",
                                        n=_number(s["saved_seconds"] // 60), wpm=history.TYPING_WPM))
        src = s["by_source"]
        lab["by_source"].setText("\n".join(
            tr("{device}: {words} words, {minutes} min", device=label, words=_number(src[key]["words"]),
               minutes=_number(round(src[key]["seconds"] / 60)))
            for key, label in ((history.SOURCE_PC, tr("Computers")), (history.SOURCE_PHONE, tr("Phones")))))
        lab["by_device"].setText("\n".join(
            tr("{device}: {words} words, {minutes} min", device=self._origin_label(d),
               words=_number(d["words"]), minutes=_number(round(d["seconds"] / 60)))
            for d in s["by_device"]) or "—")
        keep = history.days(self.main.cfg)
        self.stats_note.setText(
            tr("Counted from the history on this computer, so from the last {n} days.", n=keep) if keep > 0
            else tr("Counted from the history on this computer.") if keep < 0
            else tr("The history is switched off, so there is nothing to count."))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(core.APP_NAME)
        self.resize(500, 380)
        self.setWindowIcon(make_app_icon())

        self.cfg = core.load_config()
        self._select_local_model()
        self.recorder = core.Recorder()
        self.bridge = Bridge()
        self.bridge.hotkey_press.connect(self.on_press)
        self.bridge.ask_bot.connect(self.on_ask_bot)
        self.bridge.hotkey_release.connect(self.on_release)
        self.bridge.other_press.connect(self.on_other_press)
        self.bridge.click.connect(self.on_click)
        self.bridge.add_window.connect(self.on_add_window)
        self.bridge.transcribed.connect(self.on_transcribed)
        self.bridge.polishing.connect(lambda: self.set_status("transcribing", tr("Polishing...")))
        self.bridge.mode_changed.connect(self.on_mode_changed)
        self.bridge.error.connect(self.on_error)
        self.bridge.notify.connect(self.on_notify)
        self.bridge.capslock_done.connect(self._on_capslock_done)
        self.bridge.cancel.connect(self.cancel_recording)
        self.bridge.paste_last.connect(lambda: self.paste_last())
        self.bridge.copy_last.connect(lambda: self.copy_last())
        self.bridge.history_changed.connect(self._on_history_changed)
        self.bridge.phone_done.connect(self._on_phone_autostart)
        self.bridge.store_request.connect(self._on_store_request)
        # The workstation asks to keep this PC's dictations (store_consent.py).
        store_consent.listener = lambda kind, cfg, privacy: self.bridge.store_request.emit(kind, cfg, privacy)
        self._store_box = None
        self._capslock_lock = threading.Lock()   # one desktop change at a time
        self.focus = ForeignFocus(self)
        self._history_win = None
        # Phone access (phone_link.py): the server runs in this process and
        # outlives the "Connect phone" window.
        self.phone = phone_link.PhoneAccess(self.cfg)
        self._phone_dlg = None
        # Using a workstation (device_link.py): its network client lives as long as Dictate.
        self.link = device_link.Link(self.cfg)
        self.bridge.link_done.connect(self._on_link_started)
        QApplication.instance().aboutToQuit.connect(self.link.stop)
        self.last_text = ""
        try:
            self.last_text = (history.last(self.cfg) or {}).get("text", "")
        except Exception:
            core.log.exception("could not read the history")
        # Pie menu: the tracker runs on listener threads, the overlay on this one.
        self.tracker = pie.GestureTracker(lambda seg: self.bridge.mode_changed.emit(seg))
        self._pie = None
        self._pie_modes = []
        # Clicking while the circle is open folds it into a pill (pie.PillOverlay);
        # a click on a place of the circle picks that mode for the release.
        self._pill = None
        self._pie_open = False         # the circle is shown (or, without an overlay, the gesture runs)
        self._pie_reopened = False     # opened again from the pill: leaving it folds it back
        self._pie_lock = None          # (segment, path, half) picked by a click on the circle
        self._pill_hover_since = 0.0
        # The window context read when the hotkey went down (wm.WMInfo), before
        # the circle or anything else can move the focus. Filled by a thread.
        self.context = wm.WMInfo()
        self._context_thread = None
        self.context_image = None    # QImage of the focused window at the hotkey press (bot_send_screenshot)
        # Windows clicked while the circle is open, each {"wid", "info", "image", "thread"}:
        # one question can carry several (on_click).
        self.sources = []
        self._press_wid = None
        self._press_title = ""
        self._shots = {}             # text -> paths of window pictures typed after it (terminal)
        self._clicks = 0
        self._last_click = 0.0           # when the last left click came (double click)
        self._strip = None           # sources.SourceStrip: the windows gathered, above the circle
        self._strip_key = None
        self._answers = []           # open answer.AnswerWindow, one per question
        self._answer_target = None   # the answer window that had the focus when the hotkey went down
        self._ask_thread = None
        self._pie_timer = QTimer(self)
        self._pie_timer.setInterval(16)
        self._pie_timer.timeout.connect(self._pie_tick)
        self.key_held = False
        self.combo = False
        self.recording_active = False
        self.listener = None
        self._target_keys = set()
        self._last_other = None

        self.press_time = 0.0

        central = QWidget()
        self.setCentralWidget(central)
        v = QVBoxLayout(central)
        sp = theme.SPACE
        v.setContentsMargins(sp["xl"], sp["l"] + 2, sp["xl"], sp["xl"])
        v.setSpacing(sp["m"])

        header = QHBoxLayout()
        header.setSpacing(sp["s"])
        dot = QLabel()
        dot.setFixedSize(10, 10)
        dot.setStyleSheet(f"background: {theme.SIGNAL}; border-radius: 5px;")   # the brand's dot, as on the site
        header.addWidget(dot)
        header.addSpacing(2)
        title = QLabel("Brepper Dictate")
        title.setStyleSheet(theme.heading_css(theme.TYPE["title"], 700))
        header.addWidget(title)
        header.addStretch()
        self.phone_btn = QPushButton(tr("Connect devices"))
        self.phone_btn.clicked.connect(lambda: self.open_phone())
        header.addWidget(self.phone_btn)
        self.history_btn = QPushButton(tr("History"))
        self.history_btn.clicked.connect(lambda: self.open_history())
        header.addWidget(self.history_btn)
        self.settings_btn = QPushButton(tr("Settings"))
        self.settings_btn.clicked.connect(lambda: self.open_settings())
        header.addWidget(self.settings_btn)
        self.update_btn = QPushButton()
        self.update_btn.setDefault(True)          # the green button of the look "Tinte"
        self.update_btn.setVisible(False)
        self.update_btn.clicked.connect(lambda: self.install_update())
        v.addLayout(header)
        # The update gets a line of its own, so the header keeps its width.
        # Hidden, it takes no room (no empty row, no gap).
        v.addWidget(self.update_btn, 0, Qt.AlignmentFlag.AlignRight)
        self._build_star_box(v)

        # A long info line wraps instead of widening the window (StatusLabel
        # for the status above it).
        self.status_label = StatusLabel(tr("Ready"))
        v.addWidget(self.status_label)

        self.info_label = QLabel()
        self.info_label.setStyleSheet(theme.caption_css())
        self.info_label.setWordWrap(True)
        self.info_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        v.addWidget(self.info_label)
        v.addSpacing(sp["xs"])

        self.last_label = QLabel(tr("Last transcription:"))
        self.last_label.setStyleSheet(theme.caption_css(theme.TEXT_MUTED))
        v.addWidget(self.last_label)
        # The last dictation can be changed here and copied with the button
        # below it, at the end of the row of how text is inserted.
        self.last = QTextEdit()
        self.last.setAcceptRichText(False)
        self.last.setMaximumHeight(110)
        # The space around the text inside the field, not as padding, so
        # the scroll bar runs along the field's edge instead of in the text.
        self.last.setStyleSheet(f"QTextEdit {{ font-size: {theme.TYPE['lead']}px; padding: 0; }}"
                                f" QScrollBar:vertical {{ margin: {sp['s']}px 3px {sp['s']}px 0; }}")
        self.last.document().setDocumentMargin(sp["s"] + 2)
        v.addWidget(self.last)
        self.copy_last_btn = QPushButton(tr("Copy"))
        self.copy_last_btn.setIcon(theme.icon("copy"))
        self.copy_last_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_last_btn.clicked.connect(self._copy_last_field)

        # How the text reaches the focused window; applies to the next dictation.
        output_row = QHBoxLayout()
        self.output_label = QLabel(tr("Insert text by:"))
        output_row.addWidget(self.output_label)
        self.paste_radio = QRadioButton(tr("Paste"))
        self.type_radio = QRadioButton(tr("Type keys"))
        self.output_group = QButtonGroup(self)
        self.output_group.addButton(self.paste_radio)
        self.output_group.addButton(self.type_radio)
        (self.type_radio if self.cfg.get("output_method") == "type" else self.paste_radio).setChecked(True)
        self.paste_radio.toggled.connect(self.on_output_method_changed)
        output_row.addWidget(self.paste_radio)
        output_row.addWidget(self.type_radio)
        output_row.addStretch()
        output_row.addWidget(self.copy_last_btn)
        v.addLayout(output_row)
        self._set_output_tooltips()

        v.addStretch()

        # Updates: in the tray menu and, for desktops without a tray, as a
        # button in this window; both only while an update is there.
        self.a_update = QAction("", self)
        self.a_update.setVisible(False)
        self.a_update.triggered.connect(self.install_update)
        self.a_check_update = QAction(tr("Check for updates"), self)
        self.a_check_update.triggered.connect(lambda: self.check_for_update(by_user=True))

        self.tray = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(make_tray_icon(), self)
            self.tray.setToolTip(core.APP_NAME)
            menu = QMenu()
            self.a_show = a_show = QAction(tr("Show window"), self)
            a_show.triggered.connect(self.show_window)
            self.a_polish = QAction(tr("Written text (polish)"), self)
            self.a_polish.setCheckable(True)
            self.a_polish.setChecked(bool(self.cfg.get("polish_enabled")))
            self.a_polish.toggled.connect(self.on_toggle_polish)
            self.a_quit = a_quit = QAction(tr("Quit"), self)
            a_quit.triggered.connect(QApplication.quit)
            self.a_paste_last = QAction(tr("Paste last dictation"), self)
            self.a_paste_last.triggered.connect(lambda: self.paste_last(refocus=True))
            self.a_copy_last = QAction(tr("Copy last dictation"), self)
            self.a_copy_last.triggered.connect(lambda: self.copy_last())
            self.a_history = QAction(tr("History and statistics"), self)
            self.a_history.triggered.connect(lambda: self.open_history())
            self.a_talks = QAction(tr("Conversations with the bot"), self)
            self.a_talks.triggered.connect(lambda: self.open_history("conversations"))
            self.a_phone = QAction(tr("Connect devices"), self)
            self.a_phone.triggered.connect(lambda: self.open_phone())
            self.a_setup = QAction(tr("Set up agent and circle…"), self)
            self.a_setup.triggered.connect(lambda: self.open_settings(guided=True, extras=True))
            menu.addAction(a_show)
            menu.addAction(self.a_polish)
            menu.addSeparator()
            menu.addAction(self.a_paste_last)
            menu.addAction(self.a_copy_last)
            menu.addAction(self.a_history)
            menu.addAction(self.a_talks)
            menu.addAction(self.a_phone)
            menu.addAction(self.a_setup)
            menu.addSeparator()
            menu.addAction(self.a_update)
            menu.addAction(self.a_check_update)
            menu.addAction(a_quit)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(self.on_tray)
            self.tray.show()
            if not core.IS_LINUX:
                # No notify-send here: desktop notifications come from the
                # tray icon. Worker threads call core.notify, the signal
                # hops onto the GUI thread.
                core.set_notifier(lambda m, u, t: self.bridge.notify.emit(m, u, t))

        self.set_status("ready", tr("Ready"))
        self.update_info()
        self.start_listener()
        # Caps Lock gets its function back when Dictate closes (a killed
        # process skips this; the next start repairs it).
        QApplication.instance().aboutToQuit.connect(self._release_capslock)
        QApplication.instance().aboutToQuit.connect(self.phone.stop)
        self._preload_local_if_needed()
        self._start_polish_if_needed()

        # Updates: a look into the feed a minute after the start, then hourly
        # whether a day has passed since the last one.
        self._update = None
        self._updating = False
        self.bridge.update_checked.connect(self._on_update_checked)
        self.bridge.update_done.connect(self._on_update_done)
        self._update_timer = QTimer(self)
        self._update_timer.setInterval(3600 * 1000)
        self._update_timer.timeout.connect(self._maybe_check_for_update)
        self._update_timer.start()
        QTimer.singleShot(60 * 1000, self._maybe_check_for_update)

        if self.cfg.get("phone_access"):
            self._start_phone_access()
        if (self.cfg.get("link") or {}).get("kind") == device_link.KIND_NET:
            threading.Thread(target=self._link_worker, name="link-start", daemon=True).start()

        if not core.provider_key(self.cfg):
            QTimer.singleShot(250, self.first_run)

    # ------------------------------------------------------------------ output method
    def _set_output_tooltips(self):
        self.paste_radio.setToolTip(tr(
            "Puts the text on the clipboard, presses the paste shortcut of the focused\n"
            "window (Ctrl+Shift+V in terminals) and restores your clipboard afterwards.\n"
            "One key press for the whole text, so long dictations arrive at once.\n"
            "Works on Windows and X11; on Wayland the text is typed instead."
        ))
        self.type_radio.setToolTip(tr(
            "Sends the text as key presses, one per character. Leaves the clipboard\n"
            "alone, but long text can take seconds to arrive in some terminals."
        ))

    def on_output_method_changed(self):
        method = "type" if self.type_radio.isChecked() else "paste"
        if method != self.cfg.get("output_method"):
            self.cfg["output_method"] = method
            core.save_config(self.cfg)

    # ------------------------------------------------------------------ caps lock
    def _listener_is_evdev(self):
        try:
            import evdev_listener
        except Exception:
            return False
        return isinstance(self.listener, evdev_listener.Listener)

    def _apply_capslock_setting(self):
        """Caps Lock as hotkey with "disable" ticked: switch its function off in
        the desktop, but only while the evdev listener reads the raw key.
        Under the pynput fallback the hotkey would stop working altogether, so
        Caps Lock is left alone and the user told to log out and in.

        gsettings, xset and xdotool can hang, so the work runs on a worker
        thread; the result comes back through a signal."""
        wanted = self.cfg.get("key") == "caps_lock" and bool(self.cfg.get("disable_capslock", True))
        if not wanted and not self.cfg.get("capslock_managed"):
            return
        evdev_active = self._listener_is_evdev()
        notice = ""
        if wanted and not evdev_active:
            core.log.info("caps lock function kept: the listener has no direct access to the input devices")
            notice = tr("Caps Lock keeps its function until Dictate can read the input devices (log out and in again)")
        threading.Thread(target=self._capslock_worker, args=(wanted and evdev_active, notice),
                         daemon=True).start()

    def _capslock_worker(self, wanted, notice):
        with self._capslock_lock:
            try:
                managed, message = capslock.apply(wanted, bool(self.cfg.get("capslock_managed")))
            except Exception as e:
                core.log.exception("caps lock handling failed")
                managed, message = bool(self.cfg.get("capslock_managed")), f"Caps Lock: {e}"
        self.bridge.capslock_done.emit(managed, message or notice)

    def _on_capslock_done(self, managed, message):
        if message:
            core.log.warning(message)
            threading.Thread(target=core.notify, args=(message, "normal", 6000), daemon=True).start()
        if managed != bool(self.cfg.get("capslock_managed")):
            self.cfg["capslock_managed"] = managed
            core.save_config(self.cfg)

    def _release_capslock(self):
        """Give the Caps Lock function back if this app switched it off. Runs
        while the app closes, so it stays synchronous, with short timeouts."""
        if not self.cfg.get("capslock_managed"):
            return
        got_lock = self._capslock_lock.acquire(timeout=capslock.QUIT_TIMEOUT_S)
        try:
            managed, message = capslock.apply(False, True,
                                              backend=capslock.Gsettings(timeout=capslock.QUIT_TIMEOUT_S))
        finally:
            if got_lock:
                self._capslock_lock.release()
        if message:
            core.log.warning(message)
        if not managed:
            self.cfg["capslock_managed"] = False
            core.save_config(self.cfg)

    def _start_polish_if_needed(self):
        """Bring llama-server up in the background so the first polish does
        not wait for the model load. No-op when the feature is off."""
        if not self.cfg.get("polish_enabled"):
            polish.stop_server()
            return
        try:
            if polish.get_server(self.cfg) is None:
                self.set_status("error", tr("Polishing is on but not installed — open Settings"))
        except Exception as e:
            core.log.exception("could not start llama-server")
            self.on_error(tr("Polishing: {err}", err=e))

    def on_toggle_polish(self, on):
        if on and not polish.installed(self.cfg):
            # No model yet: let Settings ask whether to use a running server or
            # download one. The tray switch follows whatever gets saved there.
            self.a_polish.blockSignals(True)
            self.a_polish.setChecked(False)
            self.a_polish.blockSignals(False)
            self.show_window()
            self.open_settings(tab=SettingsDialog.TAB_POLISH)
            return
        self.cfg["polish_enabled"] = bool(on)
        core.save_config(self.cfg)
        self.update_info()
        self._start_polish_if_needed()

    def _preload_local_if_needed(self):
        """Kick off the parakeet recognizer load in the background so the first
        real dictation isn't slowed by the ~0.8s model load + warmup."""
        provider = self.cfg.get("provider")
        pdef = core.PROVIDERS.get(provider, {})
        if not pdef.get("is_local"):
            return
        try:
            import local_stt
        except ImportError:
            return
        if not local_stt.model_installed():
            return
        local_stt.preload(int(self.cfg.get("local_stt_num_threads", local_stt.DEFAULT_THREADS)))

    def first_run(self):
        """Nothing can recognise speech yet: three short steps (welcome.py);
        "Set it up myself" opens the whole set-up as before."""
        import welcome
        dlg = welcome.WelcomeDialog(self.cfg, self._welcome_link, self._welcome_save, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            if dlg.choice == welcome.USE_ADVANCED:
                self.open_settings(guided=True)
            elif dlg.more:
                self.open_settings(guided=True, extras=True)

    def _welcome_link(self, code: str) -> bool:
        """Step 1 of the welcome with a code: "Use a workstation" connects it."""
        self.open_link(code)
        return bool(self.cfg.get("link"))

    def _welcome_save(self, values: dict):
        """A step of the welcome is done: keep its settings and use them now."""
        self.cfg.update(values)
        core.save_config(self.cfg)
        self.restart_listener()
        self.update_info()
        self._preload_local_if_needed()

    def update_info(self):
        mode_name = tr("Push-to-talk") if self.cfg["mode"] == "ptt" else tr("Toggle")
        thr = float(self.cfg.get("threshold", 0.0))
        thr_str = tr("     Min hold: {thr}s", thr=f"{thr:.1f}") if thr > 0 else ""
        pol = tr("     Written text: on") if self.cfg.get("polish_enabled") else ""
        # The parts of the line, set apart by dots instead of runs of spaces.
        self.info_label.setText(re.sub(r"\s{3,}", INFO_SEPARATOR, tr(
            "Mode: {mode}     Hotkey: {key}     Model: {model}{thr}{pol}",
            mode=mode_name, key=self.cfg["key"].upper(), model=self.cfg["model"], thr=thr_str, pol=pol,
        )).strip(" ·"))

    def retranslate(self):
        """The UI language changed in Settings: redo the main window's texts.
        Dialogs are built fresh each time, so they pick the language up."""
        self.setWindowTitle(core.APP_NAME)
        self.settings_btn.setText(tr("Settings"))
        self.a_check_update.setText(tr("Check for updates"))
        if self._update is not None:
            self.a_update.setText(tr("Install update to {version}", version=self._update.version))
            self.update_btn.setText(tr("Update {version}", version=self._update.version))
            self.update_btn.setToolTip(self.a_update.text())
        self.history_btn.setText(tr("History"))
        self.phone_btn.setText(tr("Connect devices"))
        if self._history_win is not None:
            self._history_win.close()
            self._history_win = None      # built again, in the new language, when next opened
        self.last_label.setText(tr("Last transcription:"))
        self.output_label.setText(tr("Insert text by:"))
        self.paste_radio.setText(tr("Paste"))
        self.type_radio.setText(tr("Type keys"))
        self.copy_last_btn.setText(tr("Copy"))
        self._set_output_tooltips()
        if self.tray:
            self.a_show.setText(tr("Show window"))
            self.a_polish.setText(tr("Written text (polish)"))
            self.a_paste_last.setText(tr("Paste last dictation"))
            self.a_copy_last.setText(tr("Copy last dictation"))
            self.a_history.setText(tr("History and statistics"))
            self.a_talks.setText(tr("Conversations with the bot"))
            self.a_phone.setText(tr("Connect devices"))
            self.a_setup.setText(tr("Set up agent and circle…"))
            self.a_quit.setText(tr("Quit"))
        self.set_status("ready", tr("Ready"))
        self.update_info()

    # ------------------------------------------------------------------ phone
    def open_phone(self):
        """The "Connect phone" assistant; one window at a time."""
        if self._phone_dlg is not None and self._phone_dlg.isVisible():
            self._phone_dlg.raise_()
            self._phone_dlg.activateWindow()
            return
        import phone_dialog
        self._phone_dlg = phone_dialog.PhoneDialog(self.phone, on_access=self._on_phone_access, parent=self)
        self._phone_dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._phone_dlg.destroyed.connect(lambda *_: setattr(self, "_phone_dlg", None))
        self._phone_dlg.show()

    def _on_phone_access(self, port):
        """Remember whether phone access is on, and on which port, for the next start."""
        on = port is not None
        if bool(self.cfg.get("phone_access")) == on and (not on or self.cfg.get("phone_port") == port):
            return
        self.cfg["phone_access"] = on
        if on:
            self.cfg["phone_port"] = port
        core.save_config(self.cfg)

    # ------------------------------------------------------------------ workstation link
    def _link_worker(self):
        code = device_link.saved_code(self.cfg)
        try:
            base = self.link.start(code, int((self.cfg.get("link") or {}).get("local_port") or 0))
        except Exception as e:
            base = e
        self.bridge.link_done.emit(base)

    def _on_link_started(self, base):
        link = self.cfg.get("link") or {}
        if isinstance(base, Exception):
            core.log.warning("workstation link did not start: %s", base)
            self.on_notify(tr("The workstation cannot be reached right now. Open Settings → Use a "
                              "workstation to see why."), "normal", 6000)
            return
        if base.rstrip("/") != link.get("base"):
            # Another local port than last time: the settings follow it.
            port = int(base.rsplit(":", 1)[1])
            code = device_link.saved_code(self.cfg)
            switches = {k: link.get(k) for k in device_link.SWITCHES}
            self.cfg.update(device_link.presets(base, code.token, cfg=self.cfg, **switches))
            self.cfg["link"] = device_link.remember(code, base, port, switches)
            core.save_config(self.cfg)
        core.log.info("workstation link on: %s", base)

    def open_link(self, code=""):
        """The "Use a workstation" window; applies what it returns. code: one
        pasted elsewhere (Settings), connected at once."""
        import link_dialog
        dlg = link_dialog.LinkDialog(self.cfg, self.link, self, code=code)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.updates:
            return
        updates = dict(dlg.updates)
        forget = updates.pop("_forget", False)
        self.cfg.update(updates)
        if self.cfg.get("link") is None:
            self.cfg.pop("link", None)
        core.save_config(self.cfg)
        if forget:
            threading.Thread(target=self.link.forget, name="link-forget", daemon=True).start()
        self.update_info()
        self.restart_listener()
        if hasattr(self, "a_polish"):
            self.a_polish.blockSignals(True)
            self.a_polish.setChecked(bool(self.cfg.get("polish_enabled")))
            self.a_polish.blockSignals(False)
        self._start_polish_if_needed()

    def _start_phone_access(self):
        threading.Thread(target=self._phone_autostart_worker, daemon=True).start()

    def _phone_autostart_worker(self):
        """At login Tailscale may still be coming up: try for a few minutes
        before telling anyone."""
        r = None
        for attempt in range(PHONE_START_TRIES):
            r = self.phone.ensure()
            if r.ok or r.code not in ("tailscale", "stopped", "selfcheck", "serve", "net"):
                break
            time.sleep(PHONE_RETRY_S)
        self.bridge.phone_done.emit(r)

    def _on_phone_autostart(self, r):
        if r is None:
            return
        if r.ok:
            self._on_phone_access(r.port)
            return
        core.log.warning("phone access did not start: %s %s", r.code, r.detail)
        if self._phone_dlg is None:
            self.on_notify(tr("Phone access is not working right now. Open \"Connect devices\" to see why."),
                           "normal", 6000)

    def open_settings(self, tab=0, guided=False, extras=False):
        dlg = SettingsDialog(self.cfg, self)
        if guided:
            dlg.start_guided(extras=extras)
        else:
            dlg.tabs.setCurrentIndex(tab)
        dlg.polish_source_ready.connect(self._on_polish_source_ready)
        dlg.bot_ready.connect(self._on_bot_ready)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            old_lang = i18n.language()
            self.cfg.update(dlg.values())
            core.save_config(self.cfg)
            self._select_local_model()
            if not history.enabled(self.cfg):
                history.clear()
                self._on_history_changed()
            i18n.set_language(self.cfg.get("ui_language", "auto"))
            if i18n.language() != old_lang:
                install_qt_translation()
                self.retranslate()
            self.restart_listener()
            self.update_info()
            self._preload_local_if_needed()
            if hasattr(self, "a_polish"):
                self.a_polish.blockSignals(True)
                self.a_polish.setChecked(bool(self.cfg.get("polish_enabled")))
                self.a_polish.blockSignals(False)
            self._start_polish_if_needed()
            if dlg.want_link:
                QTimer.singleShot(0, lambda: self.open_link(dlg.link_code))

    def _on_bot_ready(self, values):
        """A bot passed the connection test in the settings: keep it now."""
        self.cfg.update(values)
        core.save_config(self.cfg)

    def _on_polish_source_ready(self, values):
        """The settings dialog found a working model source: save it and the
        written-text switch now, so the circle works without pressing Save."""
        self.cfg.update(values)
        core.save_config(self.cfg)
        if hasattr(self, "a_polish"):
            self.a_polish.blockSignals(True)
            self.a_polish.setChecked(bool(self.cfg.get("polish_enabled")))
            self.a_polish.blockSignals(False)
        self.update_info()
        self._start_polish_if_needed()

    def start_listener(self):
        keys = core.KEY_MAP.get(self.cfg["key"])
        if not keys:
            return
        self._target_keys = set(keys)
        paste_keys = core.KEY_MAP.get(self.cfg.get("paste_last_key") or "", set())
        copy_keys = core.KEY_MAP.get(self.cfg.get("copy_last_key") or "", set())

        # injected: a key sent by a program, above all our own Ctrl+V when pasting.
        def on_press(k, injected=False):
            if injected:
                return
            try:
                what = route_key(k, self._target_keys, self.recorder.recording, self.tracker.active,
                                 paste_keys, copy_keys)
                if what == "hotkey":
                    self.bridge.hotkey_press.emit()
                elif what == "cancel":
                    self.bridge.cancel.emit()
                elif what == "tolerated":
                    return   # Super / Shift alone, e.g. from the Copilot macro: not a cancel
                elif what == "arrow":
                    # Picks a pie-menu mode instead of cancelling the recording.
                    self.tracker.set_segment(pie.segment_for_arrow(ARROW_KEYS[k], self.tracker.n))
                elif what == "click":
                    self.bridge.click.emit()
                elif what == "add_window":
                    self.bridge.add_window.emit()
                elif what == "paste_last":
                    self.bridge.paste_last.emit()
                elif what == "copy_last":
                    self.bridge.copy_last.emit()
                else:
                    self._last_other = k
                    self.bridge.other_press.emit()
            except Exception:
                pass

        def on_release(k, injected=False):
            if injected:
                return
            try:
                if k in self._target_keys:
                    self.bridge.hotkey_release.emit()
            except Exception:
                pass

        def on_move(kind, a, b):
            if kind == "abs":
                self.tracker.abs_move(a, b)
            else:
                self.tracker.rel_move(a, b)

        self.listener = _make_listener(on_press, on_release, on_move,
                                       swallow_esc=lambda: self.recorder.recording)
        self._apply_capslock_setting()

    def restart_listener(self):
        if self.listener:
            self.listener.stop()
            self.listener = None
        self.key_held = False
        self.combo = False
        self.recording_active = False
        self.start_listener()

    def on_press(self):
        if self.key_held:
            return
        self.key_held = True
        self.combo = False
        self.press_time = time.monotonic()
        if self.cfg["mode"] == "ptt" or not self.recording_active:
            self.sources, self._clicks = [], 0
            self._last_click = 0.0
            self._press_wid = self._active_wid()
            self._press_title = self._active_title()
            if self._pie is not None:
                self._pie.badge = 0
            # Pressed in an answer window: a follow-up there, and Brepper's own
            # window is no picture worth sending along.
            self._answer_target = self._focused_answer()
            self._grab_window()
            self._capture_context()
        if self.cfg["mode"] == "ptt":
            if self.start_recording():
                self.recording_active = True
                self._pie_start()
        else:
            # Toggle: the circle shows from the first press until the second,
            # which takes the place the pointer moved to.
            if self.recording_active:
                self.stop_and_transcribe(self._pie_stop())
                self.recording_active = False
            elif self.start_recording():
                self.recording_active = True
                self._pie_start()

    def _make_client(self, backend, reasoning, model="", allow_once=()):
        """The client that streams one turn from an agent: the bot service,
        Claude Code or Pi. Claude without internet is refused at once."""
        if backend == "claude":
            import claude_code
            if not claude_code.reachable():
                raise RuntimeError(tr("No internet connection. Claude Code needs one; ask again once "
                                      "you are online, or ask your local bot."))
            return claude_code.ClaudeCodeClient(self.cfg, reasoning, model, allow_once)
        if backend == "pi":
            import pi_agent
            return pi_agent.PiClient(self.cfg, reasoning, model)
        return bot.BotClient(self.cfg.get("bot_url") or "", self.cfg.get("bot_key") or "",
                             self.cfg.get("bot_model") or "", reasoning)

    def _agent_text(self, backend, reasoning, model, task, raw) -> str:
        """A mode typed straight in: the agent's whole answer to the mode's
        instructions and the words, as text (its steps and cards are not typed).
        Worker thread."""
        info = self.context if self.cfg.get("bot_send_context", True) else None
        client = self._make_client(backend, reasoning, model)
        messages = bot.build_messages(task_question(task, raw), info)
        text = "".join(p for p in client.stream(messages) if isinstance(p, str)).strip()
        if not text:
            raise RuntimeError(tr("empty answer"))
        return text

    def on_ask_bot(self, question, reasoning="", picture=True, backend="bot", model="", task=""):
        """Show the answer window at the pointer and stream the bot's answer
        into it. The context is the window read when the hotkey went down.
        Asked while an answer window had the focus, it is a follow-up there.
        backend: "bot" (the bot service set up in Settings), "claude" (the
        user's own Claude Code, claude_code.py) or "pi" (their own Pi,
        pi_agent.py); a conversation stays with
        the one it started with, and Claude with the model chosen on the
        circle (model; "" for the setting's)."""
        self.set_status("ready", tr("Ready"))
        target, self._answer_target = self._answer_target, None
        if target is not None and not target.gone:
            self._keep_sources_for(target, picture)
            if target.busy():
                target.queue(question)            # its answer is still coming: the question goes right after
            else:
                self._ask(target, question, reasoning or target.reasoning, follow_up=True)
            return
        # Every question its own window; the earlier ones stay and keep streaming.
        win = self._new_answer_window(backend, reasoning, model)
        info = self.context
        app, title = answer.window_heading(info)
        win.conversation = {"id": conversations.new_id(), "started": datetime.now().isoformat(timespec="seconds"),
                            "backend": win.backend, "model": win.model, "reasoning": win.reasoning,
                            "question": question, "app": getattr(info, "app_name", "") or "",
                            "title": getattr(info, "window_title", "") or "", "url": getattr(info, "url", "") or ""}
        win.show_at(self._free_answer_spot(QCursor.pos(), win), question, self.context)
        context = self.context if self.cfg.get("bot_send_context", True) else None
        # Text marked in the window: the question is about that text, and the
        # picture of the whole window would only draw the answer away from it.
        marked = len(context.selection.strip()) if context is not None else 0
        image = self.context_image if self.cfg.get("bot_send_screenshot") and picture and not marked else None
        more = [dict(s, image=s["image"] if self.cfg.get("bot_send_screenshot") and picture else None)
                for s in self.sources]
        if more:
            # Windows double-clicked: the question is about them; the one at
            # the press goes only when it was double-clicked as well.
            context, image, marked = None, None, 0
            for s in more:                 # their titles, for the row of windows in the answer
                if s.get("thread") is not None:
                    s["thread"].join(0.3)
            # The row shows the pictures that went to the bot, and only those.
            win._set_sources([(s.get("image"), *answer.window_heading(s.get("info"))) for s in more])
            win._refit_later()
        elif image is not None:
            # The picture of the window asked in goes along: shown at once, so
            # the user sees it was taken.
            win._set_sources([(image, *answer.window_heading(self.context))])
            win._refit_later()
        self.sources = []
        core.log.info("asks %s: marked text %d chars, picture %s, %d more windows", win.backend, marked,
                      "yes" if image is not None else "no", len(more))
        self._ask(win, question, win.reasoning, context=context, image=image, more=more, task=task)

    def _new_answer_window(self, backend="bot", reasoning="", model=""):
        win = answer.AnswerWindow()
        # Qt owns the window and deletes it in this thread once it is closed and
        # the worker let go of it: dropped by the worker's thread, Python would
        # destroy it there (access violation on Windows).
        sip.transferto(win, None)
        win.insert_requested.connect(lambda text: self.paste_last(refocus=True, text=text))
        win.closed.connect(lambda w=win: self._answer_done(w, closed=True))
        win.released.connect(lambda w=win: self._answer_done(w, streamed=True))
        win.released.connect(lambda w=win: self._keep_conversation(w))
        win.pending_dropped.connect(lambda w=win: self._drop_pending(w))
        # A question sent while the answer was coming goes once it is in
        # (after the conversation was kept with that answer).
        win.released.connect(lambda w=win: w.send_queued() if not w.gone else None)
        win.follow_up_requested.connect(lambda q, w=win: self._ask(w, q, w.reasoning, follow_up=True))
        win.tools_allowed.connect(lambda names, always, w=win: self._allow_claude_tools(w, names, always))
        win.terminal_requested.connect(lambda w=win: self._continue_in_terminal(w))
        # The arc of the circle wins over the setting, for the whole conversation.
        win.backend = backend if backend in ("bot", "claude", "pi") else "bot"
        # Claude or Pi without a level chosen: the setting, "" for what the program itself is set to.
        win.reasoning = reasoning or {"claude": self.cfg.get("claude_code_effort", ""),
                                      "pi": self.cfg.get("pi_thinking", "")}.get(
            win.backend, self.cfg.get("bot_reasoning", "none"))
        win.model = model
        win.messages = []
        self._answers.append(win)
        return win

    def _keep_conversation(self, win):
        """After each answer: the conversation is kept (conversations.py),
        to be opened again from the history. GUI thread, once the answer's
        last piece is in the window."""
        conv = getattr(win, "conversation", None)
        if not conv or not getattr(win, "answered", False):
            return
        win.answered = False
        try:
            entry = conversations.make(conv, win._prefix, win._display()[len(win._prefix):], win.messages,
                                       getattr(win, "response_id", ""), getattr(win, "resume", None),
                                       files=list(getattr(win, "_files", [])))
            conversations.save(self.cfg, entry)
        except Exception:
            core.log.exception("could not keep the conversation")

    def open_conversation(self, entry):
        """A kept conversation in an answer window again, as it was left:
        a follow-up carries it on with the same bot."""
        win = self._new_answer_window(entry.get("backend") or "bot", entry.get("reasoning") or "",
                                      entry.get("model") or "")
        win.conversation = {k: entry.get(k, "") for k in ("id", "started", "backend", "model", "reasoning",
                                                           "question", "app", "title", "url")}
        messages = list(entry.get("messages") or [])
        if messages and messages[-1].get("role") == "assistant":
            messages = messages[:-1]          # the last answer goes along with the next follow-up
        win.messages = messages
        win.response_id = entry.get("response_id") or ""
        win.resume = entry.get("resume") or None
        info = wm.WMInfo(app_name=entry.get("app") or "", window_title=entry.get("title") or "",
                         url=entry.get("url") or "")
        screen = QGuiApplication.primaryScreen().availableGeometry()
        spot = self._free_answer_spot(screen.center() - QPoint(answer.WIDTH // 2, answer.MAX_HEIGHT // 2), win)
        win.show_saved(spot, entry.get("question") or "", entry.get("prefix") or "", entry.get("text") or "", info)
        core.log.info("conversation opened again (%d turns)", int(entry.get("turns") or 1))
        return win

    def _keep_sources_for(self, win, picture=True):
        """The windows clicked while dictating into an answer window wait
        there for its next question, pictures too, however that question is
        sent (Ask a bot on the circle, or Enter in its field)."""
        if not self.sources:
            return
        send = bool(self.cfg.get("bot_send_screenshot")) and picture
        win.pending_sources = getattr(win, "pending_sources", []) + [
            dict(s, image=s["image"] if send else None) for s in self.sources]
        self.sources = []
        win.set_pending(self._pending_tiles(win))

    @staticmethod
    def _pending_tiles(win):
        return [(s.get("image"), *answer.window_heading(s.get("info"))) for s in getattr(win, "pending_sources", [])]

    def _drop_pending(self, win):
        """"Remove" above the answer window's field: those windows stay home."""
        core.log.info("windows for the next question removed (%d)", len(getattr(win, "pending_sources", [])))
        win.pending_sources = []
        win.set_pending([])

    def _ask(self, win, question, reasoning, follow_up=False, context=None, image=None, more=(), task=""):
        """Stream one turn into win. A follow-up sends the conversation so
        far (the window's context and picture stay in its first message),
        and the windows clicked for it (_keep_sources_for)."""
        url, key, model = (self.cfg.get("bot_url") or ""), self.cfg.get("bot_key") or "", self.cfg.get("bot_model") or ""
        if follow_up:
            more = list(more) + getattr(win, "pending_sources", [])
            win.pending_sources = []
            core.log.info("asks %s again: %d more windows, %d pictures", getattr(win, "backend", "bot"),
                          len(more), sum(s.get("image") is not None for s in more))
            last = win.text().strip()
            win.messages = (win.messages + ([{"role": "assistant", "content": last}] if last else [])
                            + [{"role": "user", "content": question}])
            win.set_pending([])
            win.start_follow_up(question, [(s.get("image"), *answer.window_heading(s.get("info"))) for s in more])
        win.streaming = True

        def work():
            try:
                extra = []
                for s in more:           # the windows clicked while the circle was open
                    if s.get("thread") is not None:
                        s["thread"].join(2)
                    info = s["info"] if self.cfg.get("bot_send_context", True) else wm.WMInfo()
                    extra.append((info, jpeg_of(s["image"]) if s.get("image") is not None else b""))
                if not follow_up:
                    win.messages = bot.build_messages(task_question(task, question), context,
                                                      jpeg_of(image) if image is not None else b"", more=extra)
                elif extra:
                    win.messages[-1] = bot.follow_up_message(question, extra)
                client = self._make_client(getattr(win, "backend", "bot"), reasoning, getattr(win, "model", ""),
                                           getattr(win, "allow_once", ()))
                win.client = client      # closing the window ends the turn (_answer_done)
                if win.gone:
                    raise RuntimeError("closed")
                previous = getattr(win, "response_id", "") if follow_up else ""
                for piece in client.stream(list(win.messages), previous=previous):
                    if win.gone:
                        break           # closed: stop reading, the connection goes with the stream
                    if isinstance(piece, bot.Notice):
                        win.show_notice(piece.text)
                    elif isinstance(piece, bot.Progress):
                        win.show_progress(piece.text)
                    elif isinstance(piece, bot.Cards):
                        win.add_cards(piece)
                    else:
                        win.append_text(piece)
                else:
                    win.response_id = client.response_id
                    win.resume = self._resume_of(win, client, url) or getattr(win, "resume", None)
                    win.answered = True          # kept on "released", after the last piece is shown
                    win.finish()
                win.response_id = client.response_id     # the next follow-up carries on from it
            except Exception as e:
                if not win.gone:
                    win.show_error(str(e) if getattr(win, "backend", "bot") in ("claude", "pi")
                                   else bot.error_message(e, url))
            core.log.info("bot answered%s", " (window closed)" if win.gone else "")
            win.released.emit()

        self._ask_thread = threading.Thread(target=work, name="ask-bot", daemon=True)
        self._ask_thread.start()

    def _focused_answer(self):
        """The answer window that has the keyboard focus, if any."""
        return next((w for w in self._answers if not w.gone and w.isActiveWindow()), None)

    @staticmethod
    def _resume_of(win, client, bot_url) -> dict:
        """The conversation's session for "Continue in terminal", or None."""
        if getattr(win, "backend", "bot") in ("claude", "pi"):
            return {"kind": win.backend, "session": client.response_id} if client.response_id else None
        session = getattr(client, "session_id", "")
        if not session:
            return None                       # a bot without sessions of its own
        import terminal
        return {"kind": "hermes", "session": session, "profile": getattr(client, "session_profile", ""),
                "here": terminal.is_here(bot_url)}

    def _continue_in_terminal(self, win):
        """Carry the conversation on in a terminal: open it here, or copy the
        command for the computer Hermes runs on."""
        note = self.open_in_terminal(getattr(win, "resume", None) or {})
        if note:
            win.show_note(note)

    def open_in_terminal(self, r) -> str:
        """Open the session r (_resume_of) in a terminal here, or copy the
        command for the computer Hermes runs on. What happened, in a
        sentence; "" when there is no session."""
        import shlex
        import terminal
        if r.get("kind") == "claude":
            import claude_code
            argv, cwd, here = terminal.claude_command(r["session"]), str(claude_code.WORK_DIR), True
        elif r.get("kind") == "pi":
            import pi_agent
            argv, cwd, here = terminal.pi_command(r["session"]), str(pi_agent.WORK_DIR), True
        elif r.get("kind") == "hermes":
            argv, cwd = terminal.hermes_command(r["session"], r.get("profile", "")), os.path.expanduser("~")
            here = bool(r.get("here") and terminal.hermes_program())
            if here and argv:
                argv[0] = terminal.hermes_program()
        else:
            return ""
        if not argv:
            return ""
        if here and terminal.open_terminal(argv, cwd):
            return tr("The conversation goes on in the terminal.")
        QApplication.clipboard().setText(shlex.join(argv))
        return (tr("Copied: {command}. Paste it into a terminal on the computer Hermes runs on.",
                   command=shlex.join(argv)) if not here else
                tr("No terminal found. Copied: {command}", command=shlex.join(argv)))

    def _allow_claude_tools(self, win, names, always):
        """A card's "Allow once" (this conversation) or "Always allow"
        (kept in the settings): Claude Code may use these connector tools."""
        names = [n for n in names if isinstance(n, str) and n.startswith("mcp__")]
        win.allow_once = list(dict.fromkeys(list(getattr(win, "allow_once", ())) + names))
        if always:
            import claude_code
            self.cfg["claude_code_allowed_tools"] = list(dict.fromkeys(claude_code.allowed_always(self.cfg) + names))
            core.save_config(self.cfg)

    def _answer_done(self, win, closed=False, streamed=False):
        if closed and win in self._answers:
            self._answers.remove(win)
        if closed and win.streaming:
            # Closed while the answer was still coming (or never came, as
            # without network): the turn ends now, in the background, so
            # the window is gone at once and nothing waits for the timeout.
            client = getattr(win, "client", None)
            if client is not None and hasattr(client, "cancel"):
                core.log.info("answer window closed while asking: the turn is stopped")
                threading.Thread(target=client.cancel, name="ask-cancel", daemon=True).start()
        if streamed:
            win.streaming = False
        if win.gone and not win.streaming:
            win.deleteLater()

    def _free_answer_spot(self, pos, new):
        """Where a new answer window goes: at the pointer, or a step down and
        to the right while another open answer already sits there."""
        spot = QPoint(pos)
        for _ in range(12):
            if not any(w is not new and not w.gone and (w.anchor() - spot).manhattanLength() < 24
                       for w in self._answers):
                break
            spot += QPoint(28, 28)
        return spot

    # ------------------------------------------------------------------ updates
    def _tell(self, msg, urgency="normal", timeout_ms=5000):
        """A desktop notification that shows everywhere: notify-send on Linux
        (GNOME does not show the tray icon's own messages), the tray icon on
        Windows and macOS. In a thread, as notify-send is a program."""
        threading.Thread(target=core.notify, args=(msg, urgency, timeout_ms), daemon=True).start()

    def _maybe_check_for_update(self):
        if time.time() - float(self.cfg.get("update_last_check") or 0) >= updater.CHECK_EVERY:
            self.check_for_update()

    def check_for_update(self, by_user=False):
        """Look into the feed in a thread; the answer comes back as
        bridge.update_checked."""
        if updater.install_kind() in ("source", "unsupported"):
            if by_user:
                self._tell(tr("This copy of Dictate cannot update itself."), "normal", 4000)
            return

        def work():
            try:
                self.bridge.update_checked.emit(updater.check(self.cfg), "", by_user)
            except Exception as e:
                core.log.warning("update check failed: %s", e)
                self.bridge.update_checked.emit(None, str(e), by_user)

        threading.Thread(target=work, name="update-check", daemon=True).start()

    def _on_update_checked(self, update, error, by_user):
        if not error:
            self.cfg["update_last_check"] = time.time()
            core.save_config(self.cfg)
        self._update = update
        if update is not None:
            label = tr("Install update to {version}", version=update.version)
            self.a_update.setText(label)
            self.a_update.setVisible(True)
            self.update_btn.setText(tr("Update {version}", version=update.version))   # short: the header stays narrow
            self.update_btn.setToolTip(label)
            self.update_btn.setVisible(True)
            core.log.info("update available: %s", update.version)
            if by_user:
                # Asked for it: ask back right away instead of a notification.
                self.cfg["update_announced"] = update.version
                core.save_config(self.cfg)
                if self._ask_update(update):
                    self.install_update()
            elif self.cfg.get("update_announced") != update.version:
                self.cfg["update_announced"] = update.version
                core.save_config(self.cfg)
                self._tell(tr("Brepper Dictate {version} is ready. Tray menu → Install update.",
                              version=update.version), "normal", 8000)
        elif by_user:
            if error:
                QMessageBox.warning(self, tr("Brepper Dictate — update"), error)
            else:
                QMessageBox.information(self, tr("Brepper Dictate — update"),
                                        tr("Brepper Dictate is up to date ({version}).", version=updater.current_version()))

    def _ask_update(self, update) -> bool:
        """Install now? Installing restarts Dictate."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr("Brepper Dictate — update"))
        box.setText(tr("Brepper Dictate {version} is ready.", version=update.version))
        box.setInformativeText(tr("You have {current}. Install now? Dictate restarts afterwards.",
                                  current=updater.current_version())
                               + (f"\n\n{update.notes}" if update.notes else ""))
        b_install = box.addButton(tr("Install"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(b_install)
        box.exec()
        return box.clickedButton() is b_install

    def install_update(self):
        update = self._update
        if update is None or self._updating:
            return
        self._updating = True
        self.a_update.setEnabled(False)
        self.update_btn.setEnabled(False)
        self.set_status("transcribing", tr("Downloading update {version}...", version=update.version))

        def work():
            try:
                # The feed may have moved on since it was checked (a newer
                # build replaced the announced one, whose file is then gone
                # from the signed list); install what it offers now.
                fresh = updater.check(self.cfg) or update
                folder = updater.download(fresh)
                self.bridge.update_done.emit(updater.install(folder, fresh), "")
            except Exception as e:
                core.log.warning("update failed: %s", e)
                self.bridge.update_done.emit(None, str(e) or e.__class__.__name__)

        threading.Thread(target=work, name="update-install", daemon=True).start()

    def _on_update_done(self, restart, error):
        self._updating = False
        self.a_update.setEnabled(True)
        self.update_btn.setEnabled(True)
        if error:
            self.set_status("error", tr("Update failed: {err}", err=error[:80]))
            self._tell(tr("Update failed: {err}", err=error), "critical", 8000)
            return
        core.log.info("update installed, restarting")
        if restart:
            # Start the new version once this one has let go of its lock.
            if core.IS_WINDOWS:
                subprocess.Popen(restart, creationflags=0x00000008, close_fds=True)
            else:
                subprocess.Popen(["sh", "-c", 'sleep 2; exec "$0"'] + restart, start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        QApplication.quit()

    def _grab_window(self):
        """A picture of the focused window, taken on the hotkey press before
        the circle is drawn; only when the bot may get one. On the GUI thread
        (Qt grabs there), about 20 ms."""
        self.context_image = None if self._answer_target is not None else self._window_picture()

    def _wants_picture(self) -> bool:
        import claude_code
        import pi_agent
        return bool(self.cfg.get("bot_send_screenshot") and (bot.configured(self.cfg) or claude_code.enabled(self.cfg)
                                                              or pi_agent.enabled(self.cfg)))

    @staticmethod
    def _active_title():
        try:
            return wm.get_backend().active_title()
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _active_wid():
        try:
            return wm.get_backend().active_window_id()
        except Exception:  # noqa: BLE001
            return None

    def _window_picture(self, force=False):
        """A QImage of the focused window, or None (no picture wanted or
        possible). force: wanted anyway (a window gathered for a terminal)."""
        if not (force or self._wants_picture()):
            return None
        backend = wm.get_backend()
        if not backend.can_grab:
            return None
        wid = backend.active_window_id()
        if not wid:
            return None
        try:
            if core.IS_WINDOWS:
                image = grab_hwnd(wid)
                if image is not None and not image.isNull():
                    return image
            shot = QGuiApplication.primaryScreen().grabWindow(wid)
            if not shot.isNull():
                return shot.toImage()
        except Exception:
            core.log.exception("window picture failed")
        return None

    def on_click(self):
        """The left button while the hotkey is held: no cancel. On a place
        of the circle it picks that mode for the release and folds the
        circle into the pill. Anywhere else the click goes to that window,
        where the dictated text then lands; the circle folds into the pill
        beside it. A double click brings the window along, like the middle
        button."""
        if not self.recording_active or not self.tracker.active:
            return
        p = QCursor.pos()
        if self._strip is not None and self._strip.isVisible() and self._strip.geometry().contains(p):
            # On the strip of gathered windows: a click on a tile takes it out.
            index = self._strip.tile_at(p)
            if index is not None:
                self._remove_source(index)
            self._last_click = 0.0
            return
        if self._pie_open and self._pie is not None and self._pie.on_places(p, centre=self._pie_reopened):
            if getattr(self, "_pie_follows_pointer", False):
                self.tracker.abs_move(p.x(), p.y())       # the place under the click, not the last tick's
            self._pie_lock = (self.tracker.segment, list(self.tracker.path), self.tracker.half)
            if self._pie_lock[0] is None:
                self._pie_lock = None
            self._last_click = 0.0
            self._pie_fold(self._pill.anchor if self._pie_reopened and self._pill is not None else self._pie.centre)
            core.log.info("mode picked on the circle: %s", self._lock_label())
            return
        now = time.monotonic()
        double = now - self._last_click < QApplication.styleHints().mouseDoubleClickInterval() / 1000
        self._last_click = 0.0 if double else now      # a third click starts anew
        self._circle_to_click(add=double)

    def on_add_window(self):
        """The middle button (or a double click) while the hotkey is held:
        the clicked window comes along as one more source of the question
        (its title, marked text, picture)."""
        self._circle_to_click(add=True)

    def _circle_to_click(self, add: bool):
        if not self.recording_active or not self.tracker.active:
            return
        self._clicks += 1
        if self._pie is not None and pie.use_overlay():
            self._pie_fold(QCursor.pos())        # the pill beside the click, the window free to see
        else:
            self._pie_start()                    # no circle drawn: the gesture starts anew here
        if add:
            # The click has to reach the window and give it the focus first.
            QTimer.singleShot(250, self._add_clicked_source)

    def _add_clicked_source(self):
        if not self.recording_active:
            return
        # A window and its title: the tabs of a browser share one window, and
        # each tab is a source of its own.
        wid, title = self._active_wid(), self._active_title()
        # The window at the press comes along only when double-clicked too;
        # an answer window of Brepper's never: its conversation is there already.
        own = self._answer_target is not None and (wid, title) == (self._press_wid, self._press_title)
        if wid is None or own or any((s["wid"], s.get("title", "")) == (wid, title) for s in self.sources):
            core.log.info("clicked window not added: %s", "no window in front" if wid is None else
                          "it is the answer window" if own else "already added")
            return
        if len(self.sources) >= MAX_SOURCES:
            return
        source = {"wid": wid, "title": title, "info": wm.WMInfo(), "image": self._window_picture(force=self._press_in_terminal()),
                  "thread": None}
        deep = bot.configured(self.cfg) and self.cfg.get("bot_send_context", True)

        def work():
            source["info"] = wm.get_backend().get_info(deep=deep)
        source["thread"] = threading.Thread(target=work, name="context-click", daemon=True)
        source["thread"].start()
        self.sources.append(source)
        core.log.info("one more window for the question (%d)", len(self.sources))
        # No mode is picked for the user: Ask a bot on the circle sends them
        # to the bot, a dictation into a terminal types their picture files.
        self._sources_changed(flash=True)

    def _sources_changed(self, flash=False):
        """The count on the pill and the circle, and the strip, anew."""
        if self._pill is not None and self._pill.isVisible():
            self._pill.set_text(self._lock_label(), len(self.sources))
            self._show_strip(flash=flash)
        if self._pie is not None:
            self._pie.badge = len(self.sources)
        if self._pie is not None and self._pie.isVisible():
            self._pie.update()
            self._show_strip()
        if not self.sources:
            self._hide_strip()

    def _remove_source(self, index):
        """A window taken out of the question again (its tile clicked)."""
        if 0 <= index < len(self.sources):
            self.sources.pop(index)
            core.log.info("window taken out of the question (%d left)", len(self.sources))
            self._strip_key = None
            self._sources_changed()

    def _capture_context(self):
        """Read program, window title, pointer and marked text now, in a
        thread: the lookup calls other programs and must not hold up the
        recording or the circle."""
        self.context = wm.WMInfo()
        deep = bot.configured(self.cfg) and self.cfg.get("bot_send_context", True)

        def work():
            t = time.monotonic()
            info = wm.get_backend().get_info(deep=deep)
            self.context = info
            core.log.debug("context: app=%r title=%r pointer=%s,%s marked=%d chars url=%s (%.0f ms)",
                           info.app_name, info.window_title, info.pointer_x, info.pointer_y,
                           len(info.selection), info.url_source or "-", (time.monotonic() - t) * 1000)

        self._context_thread = threading.Thread(target=work, name="context", daemon=True)
        self._context_thread.start()

    def on_other_press(self):
        if not self.key_held:
            return
        self.combo = True
        # Only abort if this hold started the recording (PTT). In toggle mode
        # a combo while pressing the hotkey shouldn't kill an ongoing session
        # that was started by a previous tap.
        if self.cfg["mode"] == "ptt" and self.recording_active:
            # Offload PipeWire close to keep the GUI thread responsive.
            self._pie_stop()
            self._discard_take()
            self.recording_active = False
            self.set_status("ready", tr("Cancelled (combo)"))
            held = time.monotonic() - self.press_time
            core.log.info("cancelled after %.1fs by %s", held, self._last_other)
            # A shortcut like Ctrl+C cancels within a moment and needs no
            # message; a long hold was a dictation that just got thrown away.
            min_hold = float(self.cfg.get("threshold", 0.0))
            if held >= max(min_hold, 1.0):
                core.notify(tr("Recording cancelled after {held}s — another key or mouse button was pressed", held=f"{held:.0f}"),
                            urgency="critical", timeout_ms=5000)

    def cancel_recording(self):
        """Esc: drop the running recording, in either mode. Nothing is
        transcribed, typed or kept in the history."""
        if not self.recording_active and not self.recorder.recording:
            return
        self._pie_stop()
        self._discard_take()
        self.recording_active = False
        self.set_status("ready", tr("Cancelled (Esc)"))
        core.log.info("cancelled by Esc after %.1fs", time.monotonic() - self.press_time)

    def on_release(self):
        self.key_held = False
        if self.cfg["mode"] != "ptt":
            return                       # toggle: the circle stays until the second press
        mode = self._pie_stop()
        if not self.recording_active:
            return
        duration = time.monotonic() - self.press_time
        if self._clicks and duration < 1.0:
            # A quick Ctrl+click is a shortcut in the program (a link in a new tab), not a dictation.
            self._discard_take()
            self.recording_active = False
            self.set_status("ready", tr("Ready"))
            return
        min_hold = float(self.cfg.get("threshold", 0.0))
        if min_hold > 0 and duration < min_hold:
            # Discard branch also blocks on recorder.stop() → freeze. Offload.
            self._discard_take()
            self.recording_active = False
            self.set_status("ready", tr("Discarded (held {dur}s)", dur=f"{duration:.1f}"))
            return
        self.stop_and_transcribe(mode)
        self.recording_active = False

    # ------------------------------------------------------------------ pie menu
    def _pie_start(self, pos=None, reopen=False):
        """Hotkey went down: start reading the pointer, show the circle
        (around pos, default the pointer). reopen: from the pill, keeping
        what was picked and gathered so far."""
        if not reopen:
            self._pie_lock = None
            self._hide_pill()
        self._pie_reopened = reopen
        ring = pie.ring(self.cfg)
        if not self.cfg.get("polish_enabled"):
            # Without written text the modes cannot work; a bot, or a mode for an agent, still can.
            ring = [m if m and (m["id"] in pie.ASK_IDS or pie.is_agent_mode(m)) else None for m in ring]
        if not any(ring):
            # Nothing to pick: the circle still shows, as its centre alone, so
            # the user sees that the key was taken and it is recording.
            ring = []
            if not self.cfg.get("polish_enabled") and not self.cfg.get("circle_hint_shown"):
                # A new install: the hotkey works, but nobody would learn of the circle's places.
                self.cfg["circle_hint_shown"] = True
                core.save_config(self.cfg)
                core.notify(tr("The circle with Email, Short message and translations needs written text: switch it "
                               "on in Settings > Written text. Until then the text arrives as spoken."), timeout_ms=10000)
        self._pie_modes = ring                      # None where a place is empty
        modes = [m or {"name": ""} for m in ring]
        overlay = pie.use_overlay()
        follow = overlay and pie.follows_pointer()
        pos = (pos or QCursor.pos()) if overlay else None
        self._pie_open = True
        if overlay:
            if self._pie is None:
                self._pie = pie.PieOverlay()
            centre = self._pie.show_at(modes, pos)
            if follow and centre != pos:
                # Near the edge of the screen the circle moved in to fit:
                # the pointer goes to its centre, so the dot is the pointer.
                QCursor.setPos(centre)
                pos = centre
        subs = {i: m["children"] for i, m in enumerate(modes) if m.get("children")}
        halves = [i for i, m in enumerate(modes) if m.get("halves")]
        origin, scale = pie.pointer_origin(pos) if pos is not None else (None, 1.0)
        # Linux with the circle drawn: the pointer's real position, read on
        # each tick, not evdev's raw mouse counts, which know nothing of the
        # pointer's acceleration and so wandered off from it.
        self._pie_follows_pointer = follow and sys.platform != "win32"
        self.tracker.start(len(modes), origin=origin, subs=subs, halves=halves, scale=scale,
                           absolute=self._pie_follows_pointer)
        if self.listener is not None:
            self.listener.track_motion = True
        if overlay:
            self._pie_timer.start()
        else:
            pie.gnome_osd(tr("Verbatim"))

    def _pie_stop(self):
        """Hotkey released or recording cancelled. Returns the chosen mode
        dict or None for the centre (as spoken)."""
        if self.listener is not None:
            self.listener.track_motion = False
        on_places = self._pie is not None and self._pie.on_places(QCursor.pos(), centre=True)
        seg = self.tracker.stop() if self.tracker.active else None
        path = list(self.tracker.path)
        half = self.tracker.half
        # The first circle takes the direction the pointer moved, as ever.
        # Once folded (or opened again from the pill) the place clicked on
        # counts, unless the pointer is on another place right now.
        if not self._pie_open or (self._pie_reopened and not on_places):
            seg, path, half = self._pie_lock or (None, [], None)
        self._pie_open = self._pie_reopened = False
        self._pie_lock = None
        self._pie_timer.stop()
        self._hide_strip()
        self._hide_pill()
        if self._pie is not None and self._pie.isVisible():
            self._pie.hide()
        if seg is None or seg >= len(self._pie_modes):
            return None
        chosen = self._pie_modes[seg]
        # The pieces of the arcs ("Ask your bot": Local or Claude, the model,
        # how long to think) ride along.
        picked = pie.chosen_pieces(chosen, path)
        if picked:
            chosen = dict(chosen, choices=[c.get("id", "") for c in picked], choice=picked[-1].get("id", ""),
                          choice_name=" · ".join(c.get("name", "") for c in picked))
        # A place in two halves: the upper one (or an arrow key) sends the picture.
        if (chosen or {}).get("halves"):
            chosen = dict(chosen, picture=half is None or half == pie.upper_half(seg, len(self._pie_modes)))
        # An empty place is the centre: as spoken, no model.
        return chosen

    def _source_tiles(self, pictures=True, more=None):
        """The windows of the question as tiles (sources.py): the ones
        double-clicked, in that order."""
        def tile(image, info):
            return (image if pictures else None, *answer.window_heading(info))
        more = self.sources if more is None else more
        return [tile(s.get("image"), s.get("info")) for s in more]

    def _show_strip(self, flash=False):
        """The strip of gathered windows above the circle, from two windows
        on; drawn anew when one is added or its title arrives. Folded into
        the pill, a window just added flashes it beside the pill (flash):
        the user sees the window was taken."""
        if not self.sources:
            return
        flashing = self._strip is not None and self._strip.flashing
        if self._pie is not None and self._pie.isVisible():
            centre, radius = self._pie.geometry().center(), pie.RING
            top = self._pie_modes[0] if self._pie_modes else None
            below = bool(top and top.get("children"))
            if flashing:
                self._strip.stop_flash()
        elif self._pill is not None and self._pill.isVisible() and (flash or flashing):
            centre, radius, below = self._pill.geometry().center(), self._pill.height() // 2, False
        else:
            return
        tiles = self._source_tiles(pictures=bool(self.cfg.get("bot_send_screenshot")) or self._press_in_terminal())
        key = (centre.x(), centre.y(), tuple((t[1], t[2], t[0] is not None) for t in tiles))
        if self._strip is None:
            import sources
            self._strip = sources.SourceStrip()
        if flash:
            self._strip.flash()
        if key == self._strip_key and self._strip.isVisible():
            return
        self._strip_key = key
        self._strip.show_tiles(tiles, centre, radius, below=below)

    def _near_strip(self, p) -> bool:
        """The pointer is on the strip above the open circle, or in the band
        between the two, where it passes on its way to a tile."""
        strip = self._strip
        if strip is None or not strip.isVisible() or self._pie is None or not self._pie.isVisible():
            return False
        g = strip.geometry()
        c = self._pie.geometry().center()
        if math.hypot(p.x() - c.x(), p.y() - c.y()) <= pie.RING:
            return False                 # on the circle itself: its places count
        band = QRect(g.left(), min(g.top(), c.y()), g.width(), abs(c.y() - g.center().y()) + g.height() // 2)
        return g.adjusted(-STRIP_MARGIN, -STRIP_MARGIN, STRIP_MARGIN, STRIP_MARGIN).contains(p) or band.contains(p)

    def _hide_strip(self):
        self._strip_key = None
        if self._strip is not None:
            self._strip.stop_flash()
            if self._strip.isVisible():
                self._strip.hide()

    def _pie_tick(self):
        p = QCursor.pos()
        if not self._pie_open:
            # Folded: resting the pointer on the pill opens the circle there again.
            if self._pill is not None and self._pill.isVisible() and self._pill.geometry().contains(p):
                now = time.monotonic()
                if not self._pill_hover_since:
                    self._pill_hover_since = now
                elif now - self._pill_hover_since >= pie.PILL_DWELL:
                    self._pie_reopen(p)
            else:
                self._pill_hover_since = 0.0
            if self.sources and self._strip is not None and self._strip.flashing:
                self._show_strip()          # the title of the window just added arrives
            return
        # On the strip (or on the way to it) the pointer takes windows out:
        # the place picked so far stays, and the circle stays open.
        at_strip = self._near_strip(p)
        if getattr(self, "_pie_follows_pointer", False) and self.tracker.active:
            if self.listener is not None:
                self.listener.track_motion = not at_strip
            if not at_strip:
                self.tracker.abs_move(p.x(), p.y())
        if self.sources:
            self._show_strip()
        if self._pie is not None and self._pie.isVisible():
            self._pie.set_state(self.tracker.segment, self.tracker.vector(), self.tracker.path, self.tracker.half)
            # The centre lets clicks through on the first circle (a quick
            # Ctrl+click on a link); opened again from the pill it is
            # "Verbatim", a place like the others.
            self._pie.set_catching(self._pie.on_places(p, centre=self._pie_reopened))
            if self._pie_reopened:
                c = self._pie.centre
                far = pie.ring_outer(self._pie.modes, self.tracker.segment, self.tracker.path) + pie.DEAD_ZONE
                if math.hypot(p.x() - c.x(), p.y() - c.y()) > far and not at_strip:
                    self._pie_fold(self._pill.anchor if self._pill is not None else p)

    def _pie_fold(self, at):
        """The circle folds into the pill beside at: the pointer is free to
        switch windows, the mode picked so far stays for the release."""
        if self._pie is None:
            return
        self._pie.hide()
        self._hide_strip()
        self._pie_open = self._pie_reopened = False
        if self.listener is not None:
            self.listener.track_motion = False
        if self._pill is None:
            self._pill = pie.PillOverlay()
        self._pill.show_at(self._lock_label(), len(self.sources), at)
        self._pill_hover_since = 0.0

    def _pie_reopen(self, at):
        """The pointer rested on the pill: the circle opens around it again."""
        self._hide_pill()
        self._pie_start(pos=at, reopen=True)
        if self._pie is not None:
            self._pie.badge = len(self.sources)

    def _hide_pill(self):
        self._pill_hover_since = 0.0
        if self._pill is not None and self._pill.isVisible():
            self._pill.hide()

    def _lock_label(self):
        """What the pill says: the mode the release will take."""
        if self._pie_lock is None:
            return tr("Verbatim")
        return self._mode_label(*self._pie_lock)

    def _mode_label(self, seg, path, half):
        """The name of a place with its half and the pieces of its arcs."""
        chosen = self._pie_modes[seg] if seg is not None and seg < len(self._pie_modes) else None
        if not chosen:
            return tr("Verbatim")
        name = chosen["name"]
        halves = chosen.get("halves")
        if halves:
            up = half is None or half == pie.upper_half(seg, len(self._pie_modes))
            name = f"{name} · {halves['picture'] if up else halves['none']}"
        for piece in pie.chosen_pieces(chosen, path):
            name = f"{name} · {piece.get('name', '')}"
        return name

    def on_mode_changed(self, seg):
        path, half = list(self.tracker.path), self.tracker.half
        name = self._mode_label(seg, path, half)
        if not self._pie_open and self._pill is not None and self._pill.isVisible():
            # Folded, an arrow key picks the place straight away.
            self._pie_lock = (seg, path, half) if seg is not None else None
            self._pill.set_text(self._lock_label(), len(self.sources))
            name = self._lock_label()
        elif self._pie is not None and self._pie.isVisible():
            self._pie.set_state(seg, self.tracker.vector(), path, half)
        elif not pie.use_overlay():
            pie.gnome_osd(name)
        self.set_status("recording", tr("Recording... ({name})", name=name) if seg is not None else tr("Recording..."))

    def start_recording(self) -> bool:
        if not core.provider_key(self.cfg):
            self.set_status("error", tr("No API key — open Settings"))
            return False
        try:
            self.recorder.start()
        except Exception as e:
            core.log.exception("could not open the microphone")
            self.on_error(tr("Microphone: {err}", err=e))
            return False
        self.set_status("recording", tr("Recording..."))
        return True

    def stop_and_transcribe(self, mode=None):
        # recorder.stop() can block for hundreds of ms on PipeWire close,
        # which freezes the GUI ("main on_release doesn't return"). Move the
        # whole pipeline (stop + transcribe) onto a worker thread and update
        # status immediately from the main thread instead.
        self.set_status("transcribing", tr("Transcribing..."))
        # Detach here, on the GUI thread: the take now belongs to the worker,
        # so pressing the hotkey again right away starts a fresh recording
        # instead of being swallowed by the worker's delayed stop.
        take = self.recorder.detach()
        # The window that has the focus now is the one that gets the text.
        wanted = self.cfg.get("polish_enabled") or history.enabled(self.cfg) or self.sources
        ctx = polish.active_window() if wanted else ("", "")
        shots = []
        if self.sources and not (mode and mode.get("id") in pie.ASK_IDS) and core.is_terminal(ctx[0]):
            shots = self._save_shots()
        threading.Thread(target=self._stop_and_transcribe_worker, args=(take, ctx, mode, shots),
                         daemon=True).start()

    def _press_in_terminal(self) -> bool:
        """Was the hotkey pressed in a terminal? Windows gathered there go
        in as picture files (their paths typed after the text), not to the bot."""
        t = self._context_thread
        if t is not None and t.is_alive():
            t.join(0.3)
        return core.is_terminal(self.context.app_name)

    def _save_shots(self) -> list:
        """The pictures of the windows gathered, saved as PNG files; their
        paths, quoted where they hold a space. Pictures older than a day go."""
        folder = core.SHOTS_DIR
        try:
            folder.mkdir(parents=True, exist_ok=True)
            cutoff = time.time() - core.SHOTS_KEEP_S
            for old in folder.glob("*.png"):
                if old.stat().st_mtime < cutoff:
                    old.unlink(missing_ok=True)
        except OSError:
            core.log.exception("pictures folder")
            return []
        stamp = time.strftime("%Y%m%d-%H%M%S")
        paths = []
        for i, s in enumerate(self.sources, 1):
            image = s.get("image")
            if image is None or image.isNull():
                continue
            path = folder / f"window-{stamp}-{i}.png"
            if image.save(str(path), "PNG"):
                paths.append(f'"{path}"' if " " in str(path) else str(path))
        core.log.info("%d window pictures for the terminal", len(paths))
        return paths

    def _discard_take(self):
        take = self.recorder.detach()
        threading.Thread(target=core.Recorder.finish, args=(take,), daemon=True).start()

    def _stop_and_transcribe_worker(self, take, ctx=("", ""), mode=None, shots=()):
        # Short trailing buffer: PipeWire has ~50-100ms input latency and
        # people typically finish the last syllable *after* they release the
        # hotkey. Without this the last word tends to get clipped.
        time.sleep(0.25)
        audio = core.Recorder.finish(take)
        if audio is None:
            core.log.warning("no audio captured (mic delivered no frames)")
            self.bridge.error.emit(tr("No audio captured — check the microphone"))
            return
        secs = len(audio) / core.SAMPLE_RATE
        peak = int(np.abs(audio).max())
        t0 = time.monotonic()
        try:
            extra = {}
            if self.cfg.get("provider") == "dictate_server":
                # What a workstation that may keep the dictation notes with it;
                # a question for a bot is no dictation, it never keeps that.
                extra = dict(app=ctx[0], mode=(mode or {}).get("name", ""),
                             may_keep=not (mode and mode.get("id") in pie.ASK_IDS))
            text = core.transcribe(audio, self.cfg, **extra)
        except Exception as e:
            # A network error, HTTP 5xx or a recognizer that failed to load:
            # the case where the audio matters most, so it is kept too (#12).
            core.log.exception("transcribe failed: %.1fs audio, peak %d", secs, peak)
            kept = ""
            if peak >= SILENT_PEAK:
                core.keep_failed_audio(audio)
                kept = tr(" — recording kept in {dir}", dir=core.FAILED_DIR)
            self.bridge.error.emit(f"{e}{kept}")
            return
        core.log.info("transcribed %.1fs audio, peak %d, %d chars in %.1fs",
                      secs, peak, len(text or ""), time.monotonic() - t0)
        if not text:
            # Peak is out of 32768; a live mic with speech is in the thousands.
            if secs < TOO_SHORT_S:
                why = tr("too short")
            elif peak < SILENT_PEAK:
                why = tr("microphone was silent")
            else:
                why = tr("no speech recognised")
                core.keep_failed_audio(audio)
            self.bridge.error.emit(tr("Nothing transcribed ({secs}s) — {why}", secs=f"{secs:.1f}", why=why))
            return
        raw = text
        mode_name = (mode or {}).get("name", "")
        if mode and mode.get("id") in pie.ASK_IDS:
            # A question, not a dictation: nothing is typed, the answer window takes over.
            backend, reasoning, model = pie.backend_of(mode)
            self.bridge.ask_bot.emit(raw, reasoning, mode.get("picture", True), backend, model, "")
            return
        if pie.is_agent_mode(mode):
            # A mode of the user's own for an agent: its instructions go with the words.
            backend, reasoning, model = pie.backend_of(mode)
            task = mode.get("instructions", "")
            if mode.get("output") != pie.OUT_TYPE:
                self.bridge.ask_bot.emit(raw, reasoning, True, backend, model, task)
                return
            self.bridge.polishing.emit()
            t1 = time.monotonic()
            try:
                text = self._agent_text(backend, reasoning, model, task, raw)
                core.log.info("%s answered a mode in %.1fs: %d -> %d chars (%s)", backend, time.monotonic() - t1,
                              len(raw), len(text), mode_name)
            except Exception as e:
                core.log.warning("mode for %s failed after %.1fs: %s", backend, time.monotonic() - t1, e)
                core.notify(tr("Typed as spoken: {agent} did not answer ({err})", agent=backend,
                               err=str(e)[:120]), urgency="normal", timeout_ms=5000)
                text = raw
            self.bridge.transcribed.emit(text, raw, mode_name)
            self._remember(text, raw, secs, ctx, mode_name)
            return
        if not mode:
            # Centre (no mode chosen): exactly as spoken, on one line. A line
            # break would be an Enter in a console and send half a sentence.
            text = " ".join(raw.split())
        elif self.cfg.get("polish_enabled"):
            self.bridge.polishing.emit()
            t1 = time.monotonic()
            try:
                text = polish.polish(self.cfg, raw, *ctx, mode=(mode or {}).get("instructions", ""))
                core.log.info("polished %d -> %d chars in %.1fs (%s%s)", len(raw), len(text),
                              time.monotonic() - t1, ctx[0] or "no window",
                              f", mode {mode_name}" if mode_name else "")
            except Exception as e:
                # Never lose a dictation over the polish: type the raw text.
                core.log.warning("polish skipped after %.1fs: %s", time.monotonic() - t1, e)
                core.notify(tr("Typed as spoken — polishing skipped: {err}", err=str(e)[:120]), urgency="normal", timeout_ms=4000)
                text = raw
        if shots:
            self._shots[text] = shots          # typed after the text (on_transcribed)
        self.bridge.transcribed.emit(text, raw, mode_name)
        self._remember(text, raw, secs, ctx, mode_name)

    # ------------------------------------------------------------------ a star on GitHub, asked once
    def _build_star_box(self, v):
        """One quiet line below the header, hidden until star_ask says so.
        It never takes the focus: the dictation may be on its way into
        another window."""
        self.star_box = QFrame()
        self.star_box.setObjectName("starBox")
        self.star_box.setStyleSheet(theme.card_css("QFrame#starBox", theme.SIGNAL_SOFT))
        self.star_box.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        box = QVBoxLayout(self.star_box)
        sp = theme.SPACE
        box.setContentsMargins(sp["l"], sp["m"], sp["l"], sp["m"])
        box.setSpacing(sp["s"])
        self.star_label = QLabel()
        self.star_label.setWordWrap(True)
        # Wraps instead of widening the main window.
        self.star_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        box.addWidget(self.star_label)
        row = QHBoxLayout()
        row.setSpacing(sp["s"])
        row.addStretch()
        self.star_no_btn = QPushButton(tr("No thanks"))
        self.star_later_btn = QPushButton(tr("Later"))
        self.star_yes_btn = QPushButton(tr("Star on GitHub"))
        self.star_yes_btn.setDefault(True)          # the green button
        for b, choice in ((self.star_no_btn, "no"), (self.star_later_btn, "later"), (self.star_yes_btn, "star")):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(lambda _=False, c=choice: self._star_answer(c))
            row.addWidget(b)
        box.addLayout(row)
        self.star_box.setVisible(False)
        v.addWidget(self.star_box)
        try:
            if star_ask.visible():
                self._show_star(notify=False)       # asked before the last quit, not answered yet
        except Exception:
            core.log.exception("star_ask")

    def _count_for_star(self, text):
        """After a dictation of this PC (GUI thread). Never in the way of
        the dictation: any failure is only logged."""
        try:
            if star_ask.count(history.word_count(text)):
                self._show_star(notify=True)
        except Exception:
            core.log.exception("star_ask")

    def _show_star(self, notify):
        again = star_ask.load()["state"] == star_ask.SHOWN_AGAIN
        self.star_label.setText(tr("You have dictated more than {words} words with Brepper. Brepper is free and "
                                   "open source; if you like it, a star on GitHub helps others find it.",
                                   words=f"{star_ask.WORDS:,}".replace(",", "." if i18n.language() == "de" else ",")))
        self.star_later_btn.setVisible(not again)   # the second time is the last
        self.star_box.setVisible(True)
        if notify:
            self.on_notify(tr("Enjoying Brepper? A star on GitHub helps others find it. See the main window."),
                           "normal", 8000)

    def _star_answer(self, choice):
        try:
            star_ask.answer(choice)
            if choice == "star":
                QDesktopServices.openUrl(QUrl(star_ask.URL))
        except Exception:
            core.log.exception("star_ask")
        self.star_box.setVisible(False)

    def _remember(self, text, raw, secs, ctx, mode_name):
        """Add the dictation to the history (worker thread; a full disk must
        not cost the dictation, which is already on its way)."""
        if not history.enabled(self.cfg):
            return
        try:
            history.add(self.cfg, history.make_entry(text, raw, secs, *ctx, provider=self.cfg.get("provider", ""),
                                                     mode=mode_name))
            self.bridge.history_changed.emit()
        except Exception:
            core.log.exception("could not write the history")

    # ------------------------------------------------------------------ the workstation keeps dictations?
    def _on_store_request(self, kind, cfg, privacy):
        """The workstation started or stopped asking to keep this PC's
        dictations (store_consent.py). Asks the person; no answer is no."""
        if cfg is not self.cfg and store_consent.server_key(cfg) != store_consent.server_key(self.cfg):
            store_consent.done(cfg)          # another workstation by now
            return
        name = store_consent.workstation_name(self.cfg)
        store = (privacy or {}).get("store_dictations")
        if store != store_consent.ASK:
            was_asking = store_consent.known(self.cfg).get("store") == store_consent.ASK
            store_consent.remember(self.cfg, store_consent.OFF)
            core.save_config(self.cfg)
            store_consent.done(self.cfg)
            if was_asking:
                self.on_notify(store_consent.stopped_note(name), "normal", 5000)
            return

        def answered(yes):
            self._store_box = None
            store_consent.remember(self.cfg, store_consent.ASK, yes)
            core.save_config(self.cfg)
            store_consent.done(self.cfg)
            snapshot = dict(self.cfg)
            threading.Thread(target=store_consent.report, args=(snapshot, yes), daemon=True).start()
        self._store_box = store_consent.ask(self, name, answered)

    def _on_history_changed(self):
        if self._history_win is not None and self._history_win.isVisible():
            self._history_win.refresh()

    # ------------------------------------------------------------------ last dictation, history
    def paste_last(self, refocus=False, text=None):
        """Insert the last dictation (or text) again. From the hotkey the
        cursor is already in place; from the tray menu or the history window
        (refocus) the program that had the focus before gets it back first."""
        text = self.last_text if text is None else text
        if not text:
            core.notify(tr("Nothing dictated yet"), timeout_ms=2500)
            return
        threading.Thread(target=self._insert_worker, args=(text, refocus), daemon=True).start()

    def _insert_worker(self, text, refocus):
        if refocus:
            self.focus.restore()
            time.sleep(0.35)     # the window manager hands the focus over
        else:
            time.sleep(0.15)     # the paste key itself is still on its way up
        app = polish.active_window()[0] if core.IS_WINDOWS else ""
        core.type_text(text, app, self.cfg.get("output_method", "paste"))

    def copy_last(self, text=None):
        text = self.last_text if text is None else text
        if not text:
            core.notify(tr("Nothing dictated yet"), timeout_ms=2500)
            return
        QApplication.clipboard().setText(text)
        core.notify(tr("Copied to the clipboard"), timeout_ms=1500)

    def open_history(self, tab=None):
        """The history window; tab: "conversations" opens it on that tab."""
        if self._history_win is None:
            self._history_win = HistoryWindow(self)
        self._history_win.refresh()
        if tab == "conversations":
            self._history_win.tabs.setCurrentIndex(1)
        self._history_win.showNormal()
        self._history_win.raise_()
        self._history_win.activateWindow()

    def on_transcribed(self, text, raw="", mode_name=""):
        if text:
            QTimer.singleShot(0, lambda t=text: self._count_for_star(t))   # after the text is on its way
        target, self._answer_target = self._answer_target, None
        if text and target is not None and not target.gone:
            # Dictated into an answer window: the words go into its follow-up field,
            # the windows clicked meanwhile wait there for that question.
            self._keep_sources_for(target)
            self.last_text = text
            self.last.setPlainText(text)
            target.add_to_input(text)
            self.set_status("ready", tr("Ready"))
            return
        if text:
            self.last_text = text
            # Only Windows chooses by program (paste or keystrokes).
            app = polish.active_window()[0] if core.IS_WINDOWS else ""
            method = self.cfg.get("output_method", "paste")
            shots = self._shots.pop(text, [])
            threading.Thread(target=self._type_out, args=(text, app, method, shots), daemon=True).start()
            if raw and raw != text:
                tag = f" [{mode_name}]" if mode_name else ""
                self.last.setPlainText(text + "\n\n" + tr("— as spoken{tag}: {raw}", tag=tag, raw=raw))
            else:
                self.last.setPlainText(text)
        self.set_status("ready", tr("Ready"))

    @staticmethod
    def _type_out(text, app, method, shots=()):
        """The dictation, then the paths of the window pictures for a
        terminal, each pasted on its own after a space: pasted alone, a path
        is a dragged-in file, and Claude Code attaches the picture."""
        core.type_text(text, app, method)
        for path in shots:
            core.type_text(" ", app, "type")
            core.paste_alone(path, app)

    def on_notify(self, msg, urgency, timeout_ms):
        if not self.tray:
            return
        icon = (QSystemTrayIcon.MessageIcon.Critical if urgency == "critical"
                else QSystemTrayIcon.MessageIcon.Information)
        self.tray.showMessage(core.APP_NAME, msg, icon, timeout_ms)

    def on_error(self, msg):
        self.set_status("error", tr("Error: {msg}", msg=msg[:80]))
        # The window is usually hidden in the tray, so the status label alone
        # means the dictation fails without anyone noticing.
        threading.Thread(target=core.notify, args=(msg[:200], "critical", 5000), daemon=True).start()

    def _select_local_model(self):
        """The local model this PC dictates with also answers the phone and the
        other PCs (server/pool.py takes the one in use)."""
        if core.PROVIDERS.get(self.cfg.get("provider"), {}).get("is_local"):
            try:
                import local_stt
                local_stt.select(self.cfg.get("model", ""))
            except ImportError:
                pass

    def _copy_last_field(self):
        """The button below the last dictation: copies what the field shows now."""
        QApplication.clipboard().setText(self.last.toPlainText())
        self.copy_last_btn.setIcon(theme.icon("done"))
        self.copy_last_btn.setText(tr("Copied"))
        QTimer.singleShot(1500, lambda: (self.copy_last_btn.setIcon(theme.icon("copy")),
                                         self.copy_last_btn.setText(tr("Copy"))))

    def set_status(self, state, msg):
        bg, fg = STATUS_STYLES.get(state, STATUS_STYLES["ready"])
        sp = theme.SPACE
        self.status_label.set_status(msg,
            f"padding: {sp['xl'] + 4}px;"
            f" border-radius: {theme.RADIUS['panel']}px; background: {bg}; color: {fg};"
            f" border: 1px solid {theme.LINE_STRONG if state == 'ready' else bg};"
        )
        if self.tray:
            self.tray.setToolTip(f"{core.APP_NAME} — {msg}")

    def on_tray(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if self.isVisible() and not self.isMinimized():
                self.hide()
            else:
                self.show_window()

    def show_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        """Closing the window by hand (its X, Alt+F4) hides it into the tray:
        Brepper Dictate keeps listening for its key. The first time a notice
        says so. Quit in the tray menu, an update or the end of the session
        close it without being asked (not spontaneous) and quit for real, and
        so does closing without a tray icon, where nothing would bring the
        window back."""
        if event.spontaneous() and self.tray is not None and self.tray.isVisible():
            event.ignore()
            self.hide()
            if not self.cfg.get("tray_hint_shown"):
                self.cfg["tray_hint_shown"] = True
                core.save_config(self.cfg)
                core.notify(tr("Brepper Dictate keeps running in the background and still reacts to its key. "
                               "Its icon in the notification area brings the window back; Quit is in the "
                               "icon's menu."), timeout_ms=8000)
            return
        QApplication.quit()


SHOW_SERVER = "brepper-dictate-show"


def show_server_name():
    """One per user, so two people signed in on one PC each have their own."""
    import getpass
    try:
        user = getpass.getuser()
    except Exception:
        user = "user"
    return f"{SHOW_SERVER}-{user}"


def ask_running_to_show():
    """Started again while running (Start Menu, desktop icon): the running
    one shows its window. True when it got the message."""
    from PyQt6.QtNetwork import QLocalSocket
    sock = QLocalSocket()
    sock.connectToServer(show_server_name())
    if not sock.waitForConnected(500):
        return False
    sock.write(b"show")
    sock.flush()
    sock.waitForBytesWritten(500)
    sock.disconnectFromServer()
    return True


def listen_for_show(win):
    """The other half of ask_running_to_show. Returns the server (keep it)."""
    from PyQt6.QtNetwork import QLocalServer
    server = QLocalServer(win)
    name = show_server_name()
    QLocalServer.removeServer(name)        # a socket file left by a crash (Linux, macOS)
    if not server.listen(name):
        core.log.warning("no show server: %s", server.errorString())
        return server

    def on_connection():
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.disconnected.connect(conn.deleteLater)
        win.show_window()

    server.newConnection.connect(on_connection)
    return server


_LOCK_FD = None


def acquire_single_instance_lock():
    """Hold an OS file lock for the lifetime of the process. The lock goes
    away with the process, so a crash never leaves a stale lock behind.
    Returns False if another Dictate holds it."""
    global _LOCK_FD
    core.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = core.CONFIG_DIR / "dictate.lock"
    fd = open(lock_path, "w")
    try:
        if core.IS_WINDOWS:
            import msvcrt
            msvcrt.locking(fd.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fd.close()
        return False
    _LOCK_FD = fd
    return True


_qt_translator = None


def install_qt_translation():
    """Qt's own words (Yes, No, Cancel, OK in message boxes) in the interface
    language, from the translations that ship with Qt."""
    global _qt_translator
    from PyQt6.QtCore import QLibraryInfo, QTranslator
    app = QApplication.instance()
    if app is None:
        return
    if _qt_translator is not None:
        app.removeTranslator(_qt_translator)
        _qt_translator = None
    if i18n.language() == "en":
        return
    t = QTranslator(app)
    if t.load(f"qtbase_{i18n.language()}", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(t)
        _qt_translator = t
    else:
        core.log.debug("no Qt translation for %s", i18n.language())


_QT_SEEN: dict = {}


def _log_qt_message(kind, context, message):
    """Qt's warnings into dictate.log: the installed program has no console,
    so a window that stops drawing (Windows: "UpdateLayeredWindowIndirect
    failed") would leave no trace. Each message at most five times."""
    from PyQt6.QtCore import QtMsgType
    if kind == QtMsgType.QtDebugMsg or kind == QtMsgType.QtInfoMsg:
        return
    text = str(message)
    n = _QT_SEEN.get(text, 0) + 1
    _QT_SEEN[text] = n
    if n <= 5:
        core.log.warning("Qt: %s%s", text, " (and again from now on, not logged)" if n == 5 else "")


def log_problems():
    """Errors that would only reach a console go into dictate.log as well:
    Qt's warnings and exceptions in threads and in Qt's slots."""
    from PyQt6.QtCore import qInstallMessageHandler
    qInstallMessageHandler(_log_qt_message)
    before_thread = threading.excepthook

    def thread_error(args):
        core.log.error("error in thread %s", getattr(args.thread, "name", "?"),
                       exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        before_thread(args)
    threading.excepthook = thread_error
    before = sys.excepthook

    def error(kind, value, tb):
        core.log.error("unhandled error", exc_info=(kind, value, tb))
        before(kind, value, tb)
    sys.excepthook = error


def main():
    # Let Ctrl+C in the terminal actually kill us — Qt's C++ event loop
    # otherwise never yields to Python's SIGINT handler.
    import signal
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    if core.IS_WINDOWS:
        # Without its own ID the taskbar files Dictate under pythonw.exe and
        # shows the Python icon.
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("winidi.Dictate")
    app = QApplication(sys.argv)
    app.setApplicationName("Dictate")
    core.pin_mac_keyboard_layout()
    if not core.mac_may_send_keys():
        # macOS: the system's own request to allow typing (Accessibility);
        # without it no dictation could arrive anywhere.
        core.mac_may_send_keys(ask=True)
    theme.apply(app)
    app.setWindowIcon(make_app_icon())
    app.aboutToQuit.connect(polish.stop_server)
    i18n.set_language(core.load_config().get("ui_language", "auto"))
    install_qt_translation()
    if not acquire_single_instance_lock():
        if ask_running_to_show():
            sys.exit(0)
        if core.IS_LINUX:
            core.notify(tr("Brepper Dictate is already running"), urgency="low")
        else:
            QMessageBox.information(None, core.APP_NAME, tr("Brepper Dictate is already running."))
        sys.exit(0)
    core.setup_logging()
    log_problems()
    core.log.info("started")
    has_tray = QSystemTrayIcon.isSystemTrayAvailable()
    app.setQuitOnLastWindowClosed(not has_tray)
    win = MainWindow()
    win._show_server = listen_for_show(win)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
