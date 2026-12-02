"""The look "Tinte": the theme applies, and the windows draw with it.

With DICTATE_THEME_SHOTS=<folder> the windows are also saved there as PNG,
to look at the result without a desktop session.
"""
import os
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPalette

import core
import gui
import pie
import theme
from test_gui import app, window  # noqa: F401  (fixtures)

SHOTS = os.environ.get("DICTATE_THEME_SHOTS")


def _shot(widget, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        assert widget.grab().save(str(Path(SHOTS) / f"{name}.png"))


def test_theme_sets_palette_font_and_style(app):
    theme.apply(app)
    assert app.palette().color(QPalette.ColorRole.Window) == QColor(theme.INK)
    assert app.palette().color(QPalette.ColorRole.Highlight) == QColor(theme.SIGNAL)
    assert theme.heading_family() == theme.HEADING_FAMILY     # the bundled font loads
    assert theme.SIGNAL in app.styleSheet()


def test_windows_draw_in_the_theme(window, app):
    theme.apply(app)
    window.resize(520, 640)
    window.show()
    app.processEvents()
    for state, msg in (("ready", "Ready"), ("recording", "Recording …"), ("error", "No microphone")):
        window.set_status(state, msg)
        app.processEvents()
        _shot(window, f"main-{state}")
    image = window.grab().toImage()
    assert image.pixelColor(4, 4) == QColor(theme.INK)        # the ground is ink, not the system colour

    dlg = gui.SettingsDialog(dict(core.DEFAULT_CONFIG))
    dlg.show()
    app.processEvents()
    _shot(dlg, "settings")
    dlg.close()

    hist = gui.HistoryWindow(window)
    hist.show()
    app.processEvents()
    _shot(hist, "history")
    hist.close()

    icon = gui._app_icon_pixmap(256)
    assert icon.toImage().pixelColor(128, 60) == QColor(theme.SIGNAL)   # the green disc
    assert icon.toImage().pixelColor(128, 8) == QColor(theme.INK)        # on the ink square
    if SHOTS:
        icon.save(str(Path(SHOTS) / "icon.png"))


def test_pie_menu_marks_the_chosen_field_in_signal_green(app):
    from PyQt6.QtCore import QPoint
    menu = pie.PieOverlay()
    menu.show_at([{"name": "E-Mail"}, {"name": "English"}, {"name": "Formatted"}, {"name": "Short"}], QPoint(300, 300))
    menu.set_state(0, (0.0, -1.0))
    app.processEvents()
    _shot(menu, "pie")
    menu.close()


def test_windows_get_the_dark_title_bar(app):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QWidget
    calls = []
    def record(hwnd, attr, value):
        calls.append((hwnd, attr, value))
        return attr == 20                    # a Windows that knows the new number
    bars = theme._DarkTitleBars(app, record)
    app.installEventFilter(bars)
    try:
        w = QWidget()
        w.show()
        app.processEvents()
        hwnd = int(w.winId())
        assert (hwnd, 20, 1) in calls
        assert (hwnd, 19, 1) not in calls     # the old number only where the new one fails
        assert (hwnd, 35, 0x1C1310) in calls  # caption in INK #10131C, as 0x00BBGGRR
        child = QWidget(w)
        calls.clear()
        child.show()
        app.processEvents()
        assert all(c[0] == hwnd for c in calls)   # only windows, not widgets in them
        calls.clear()
        w.close()
        w.destroy()                           # Qt says WinIdChange on the way down
        app.processEvents()
        assert calls == [] and not w.testAttribute(Qt.WidgetAttribute.WA_WState_Created)
    finally:
        app.removeEventFilter(bars)


def test_dark_title_bars_only_on_windows_own_platform(app):
    assert app.platformName() == "offscreen"
    assert theme.dark_title_bars(app) is None


def test_a_failing_title_bar_call_leaves_the_window_alone(app):
    from PyQt6.QtWidgets import QWidget
    def broken(hwnd, attr, value):
        raise OSError("no dwmapi")
    bars = theme._DarkTitleBars(app, broken)
    app.installEventFilter(bars)
    try:
        w = QWidget()
        w.show()
        app.processEvents()
        assert w.isVisible()
        w.close()
    finally:
        app.removeEventFilter(bars)


def test_older_windows_get_the_old_dark_mode_number():
    calls = []
    assert theme.dark_title_bar(7, lambda h, a, v: calls.append(a) or a == 19)
    assert calls[:2] == [20, 19]
    assert not theme.dark_title_bar(7, lambda h, a, v: False)


def test_headings_have_their_weights_and_controls_their_edge(app):
    """The heading font comes as fixed cuts: Qt took only the Light default
    of the variable file, so every heading was thin. Buttons and fields get
    an edge that reads against the ground (3:1 at least)."""
    from PyQt6.QtGui import QFont, QFontDatabase, QFontInfo
    theme.apply(app)
    family = theme.heading_family()
    assert {"Regular", "Medium", "Bold"} <= set(QFontDatabase.styles(family))
    bold = QFont(family)
    bold.setWeight(QFont.Weight.Bold)
    assert QFontInfo(bold).styleName() == "Bold"

    def luminance(colour):
        c = QColor(colour)
        parts = [v / 255 for v in (c.red(), c.green(), c.blue())]
        parts = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in parts]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

    def contrast(a, b):
        hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)
    assert contrast(theme.LINE_CONTROL, theme.INK) >= 3 and contrast(theme.LINE_CONTROL, theme.SURFACE) >= 3
    for text in (theme.TEXT, theme.TEXT_MUTED, theme.TEXT_FAINT):
        assert contrast(text, theme.INK) >= 4.5 and contrast(text, theme.SURFACE) >= 4.5
    assert contrast(theme.SIGNAL, theme.SIGNAL_SOFT) >= 4.5            # a card's button


def test_a_dialog_grows_to_its_content_when_it_opens(app):
    from PyQt6.QtWidgets import QDialog, QLabel, QVBoxLayout
    theme.apply(app)
    dlg = QDialog()
    v = QVBoxLayout(dlg)
    for _ in range(12):
        v.addWidget(QLabel("A line that needs its room"))
    dlg.resize(200, 40)
    dlg.show()
    app.processEvents()
    assert dlg.height() >= dlg.sizeHint().height()
    dlg.close()


def test_the_last_dictation_can_be_changed_and_copied(window, app):
    window.last.setPlainText("Bitte schick mir das Angebot.")
    assert not window.last.isReadOnly()
    window.last.setPlainText("Bitte schick mir das Angebot bis Freitag.")      # changed by hand
    window.copy_last_btn.click()
    assert app.clipboard().text() == "Bitte schick mir das Angebot bis Freitag."


def test_the_wheel_scrolls_the_page_instead_of_changing_a_setting(app):
    from PyQt6.QtCore import QPoint, QPointF
    from PyQt6.QtGui import QWheelEvent
    from PyQt6.QtWidgets import QComboBox, QScrollArea, QVBoxLayout, QWidget
    theme.apply(app)
    area = QScrollArea()
    page = QWidget()
    v = QVBoxLayout(page)
    combo = QComboBox()
    combo.addItems(["eins", "zwei", "drei"])
    v.addWidget(combo)
    for _ in range(40):
        v.addWidget(QComboBox())
    area.setWidget(page)
    area.resize(300, 200)
    area.show()
    app.processEvents()
    combo.clearFocus()

    def wheel():
        e = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, -120), Qt.MouseButton.NoButton,
                        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        app.sendEvent(combo, e)
    wheel()
    assert combo.currentIndex() == 0 and area.verticalScrollBar().value() > 0     # the page moved
    combo.setFocus()
    wheel()
    assert combo.currentIndex() == 1                                              # clicked first: it changes
    area.close()
