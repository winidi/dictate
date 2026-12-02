"""The windows one question carries, shown.

Holding the hotkey and clicking other windows brings them into the question
(gui.on_click). While the circle is open a strip of them sits above it (or
below, where the circle has no room or its upper place has arcs), numbered
in their order, with the picture taken of each where there is one and the
program and title under it. The pointer on a tile shows an X: a click there
takes the window out again (gui.on_click). With the circle folded into its
pill, a window added shows the strip beside the pill for a moment (flash);
the pointer on it keeps it there. The answer window shows the same as a row of
small pictures; a click on one opens it large.

A tile is (picture or None, program, title).
"""
import time

from PyQt6.QtCore import QPoint, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

import theme
from i18n import tr

STRIP_TILE = (176, 110)        # picture area of a tile above the circle
ROW_TILE = (112, 70)           # in the answer window
LABEL_H = 34
FLASH_MS = 1200                 # the strip beside the pill after a window was added ...
FADE_MS = 400                   # ... then fading out
GAP = 10


def paint_tile(p: QPainter, rect: QRectF, tile, number: int, small: bool = False):
    """One tile into rect: the picture (or the program's name on its own),
    its number, the program and title under it."""
    image, app, title = tile
    label_h = 18 if small else LABEL_H
    pic = QRectF(rect.x(), rect.y(), rect.width(), rect.height() - label_h)
    p.setPen(QPen(QColor(theme.LINE_STRONG), 1))
    p.setBrush(QColor(theme.INK))
    p.drawRoundedRect(pic, 8, 8)
    if image is not None and not image.isNull():
        scaled = image.scaled(int(pic.width() - 6), int(pic.height() - 6), Qt.AspectRatioMode.KeepAspectRatio,
                              Qt.TransformationMode.SmoothTransformation)
        p.drawImage(QRectF(pic.center().x() - scaled.width() / 2, pic.center().y() - scaled.height() / 2,
                           scaled.width(), scaled.height()), scaled)
    else:
        f = QFont(p.font())
        f.setPointSize(9 if small else 12)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(theme.TEXT_MUTED))
        p.drawText(pic.adjusted(6, 6, -6, -6), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                   app or tr("Window"))
    # The number, in the accent: the order the bot gets them in.
    r = 9 if small else 12
    centre = QRectF(pic.x() + 4, pic.y() + 4, 2 * r, 2 * r)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(theme.SIGNAL))
    p.drawEllipse(centre)
    f = QFont(p.font())
    f.setPointSize(8 if small else 10)
    f.setBold(True)
    p.setFont(f)
    p.setPen(QColor(theme.INK))
    p.drawText(centre, Qt.AlignmentFlag.AlignCenter, str(number))
    # Program and title under it.
    f.setPointSize(8 if small else 9)
    f.setBold(False)
    p.setFont(f)
    fm = QFontMetrics(f)
    text = " · ".join(x for x in (app, title) if x)
    lines = 1 if small else 2
    box = QRectF(rect.x(), pic.bottom() + 2, rect.width(), label_h - 2)
    p.setPen(QColor(theme.TEXT_MUTED))
    if lines == 1:
        p.drawText(box, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                   fm.elidedText(text, Qt.TextElideMode.ElideRight, int(rect.width())))
    else:
        p.drawText(box, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                   _two_lines(fm, text, int(rect.width())))


def _two_lines(fm: QFontMetrics, text: str, width: int) -> str:
    """text in at most two lines of width, the second elided."""
    words, first = text.split(), ""
    while words and fm.horizontalAdvance((first + " " + words[0]).strip()) <= width:
        first = (first + " " + words.pop(0)).strip()
    if not first:                      # one word longer than the line
        return fm.elidedText(text, Qt.TextElideMode.ElideRight, width)
    rest = " ".join(words)
    return first + ("\n" + fm.elidedText(rest, Qt.TextElideMode.ElideRight, width) if rest else "")


class SourceStrip(QWidget):
    """The windows gathered so far, above the circle while the hotkey is
    held. Never takes focus; it takes clicks, so that a click on a tile
    (which takes that window out) does not reach the window under it."""

    def __init__(self):
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                 | Qt.WindowType.WindowDoesNotAcceptFocus)
        import core
        if core.IS_LINUX:
            flags |= Qt.WindowType.X11BypassWindowManagerHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        # macOS hides a tool window whenever another program is in front, which is
        # always so while dictating: this one stays.
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.tiles = []
        self.hovered = None             # the tile under the pointer: it shows the X
        self._resume_flash = False
        # flash(): shown a moment, then faded out.
        self._hold = QTimer(self)
        self._hold.setSingleShot(True)
        self._hold.timeout.connect(self._start_fade)
        self._fade = QTimer(self)
        self._fade.setInterval(30)
        self._fade.timeout.connect(self._fade_step)
        self._fade_from = 0.0

    def flash(self, hold_ms=None):
        """Just shown: stays hold_ms, then fades out and hides."""
        self._fade.stop()
        self.setWindowOpacity(1.0)
        self._hold.start(FLASH_MS if hold_ms is None else hold_ms)

    @property
    def flashing(self) -> bool:
        return self._hold.isActive() or self._fade.isActive()

    def stop_flash(self):
        self._hold.stop()
        self._fade.stop()
        self.setWindowOpacity(1.0)

    def _start_fade(self):
        self._hold.stop()
        self._fade_from = time.monotonic()
        self._fade.start()

    def _fade_step(self):
        t = (time.monotonic() - self._fade_from) * 1000 / FADE_MS
        if t < 1:
            self.setWindowOpacity(1.0 - t)
            return
        self._fade.stop()
        self.hide()
        self.setWindowOpacity(1.0)

    def _tile_rect(self, i) -> QRectF:
        w, h = STRIP_TILE
        return QRectF(12 + i * (w + GAP), 12, w, h + LABEL_H)

    def tile_at(self, global_pos: QPoint):
        """Index of the tile under a point of the screen, or None."""
        local = self.mapFromGlobal(global_pos)
        for i in range(len(self.tiles)):
            if self._tile_rect(i).contains(float(local.x()), float(local.y())):
                return i
        return None

    def mouseMoveEvent(self, event):
        i = self.tile_at(event.globalPosition().toPoint())
        if i != self.hovered:
            self.hovered = i
            self.update()

    def enterEvent(self, event):
        if self.flashing:                # beside the pill: stays while the pointer is on it
            self._resume_flash = True
            self.stop_flash()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.hovered = None
        self.update()
        if self._resume_flash:
            self._resume_flash = False
            self.flash()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        event.accept()                   # handled by gui.on_click, which sees every click while held

    def show_tiles(self, tiles, centre: QPoint, radius: int, below: bool = False):
        """Show tiles next to the circle at centre: above it, or below it
        when asked or when there is no room above."""
        self.tiles = list(tiles)
        if self.hovered is not None and self.hovered >= len(self.tiles):
            self.hovered = None
        w, h = STRIP_TILE
        width = len(self.tiles) * (w + GAP) - GAP + 2 * 12
        height = h + LABEL_H + 2 * 12
        self.resize(width, height)
        screen = QGuiApplication.screenAt(centre) or QGuiApplication.primaryScreen()
        g = screen.availableGeometry()
        above = centre.y() - radius - 10 - height
        under = centre.y() + radius + 10
        y = under if (below or above < g.top()) and under + height <= g.bottom() else max(above, g.top())
        x = min(max(centre.x() - width // 2, g.left()), g.right() - width)
        self.move(x, y)
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setPen(QPen(QColor(theme.INK), 2))
        p.setBrush(QColor(theme.SURFACE))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 14, 14)
        for i, tile in enumerate(self.tiles):
            rect = self._tile_rect(i)
            paint_tile(p, rect, tile, i + 1)
            if i == self.hovered:
                paint_remove(p, QRectF(rect.x(), rect.y(), rect.width(), rect.height() - LABEL_H))
        p.end()


def paint_remove(p: QPainter, pic: QRectF):
    """The picture veiled, a round X on it: a click takes the window out."""
    veil = QColor(theme.INK)
    veil.setAlpha(150)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(veil)
    p.drawRoundedRect(pic, 8, 8)
    r = 18
    c = pic.center()
    p.setBrush(QColor(theme.SIGNAL))
    p.drawEllipse(c, r, r)
    p.setPen(QPen(QColor(theme.INK), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    d = 7
    p.drawLine(int(c.x() - d), int(c.y() - d), int(c.x() + d), int(c.y() + d))
    p.drawLine(int(c.x() - d), int(c.y() + d), int(c.x() + d), int(c.y() - d))


class _Thumb(QWidget):
    clicked = pyqtSignal()

    def __init__(self, tile, number):
        super().__init__()
        self.tile, self.number = tile, number
        w, h = ROW_TILE
        self.setFixedSize(w, h + 18)
        if tile[0] is not None and not tile[0].isNull():
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(" · ".join(x for x in tile[1:] if x))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        paint_tile(p, QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), self.tile, self.number, small=True)
        p.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()


class SourceRow(QWidget):
    """The windows a question carried, in the answer window."""

    def __init__(self, tiles):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        for i, tile in enumerate(tiles):
            thumb = _Thumb(tile, i + 1)
            thumb.clicked.connect(lambda t=tile, n=i + 1: show_picture(t, n))
            row.addWidget(thumb)
        row.addStretch(1)


_open = []          # picture windows that are open (Qt would close unreferenced ones)


class PictureWindow(QWidget):
    def __init__(self, tile, number):
        super().__init__(None, Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        image, app, title = tile
        self.setWindowTitle(f"{number}. " + " · ".join(x for x in (app, title) if x))
        label = QLabel()
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pix = QPixmap.fromImage(image)
        label.setPixmap(pix)
        scroll = QScrollArea()
        scroll.setWidget(label)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(f"QScrollArea {{ background: {theme.INK}; border: 0; }}")
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(scroll)
        screen = QGuiApplication.primaryScreen().availableGeometry()
        self.resize(min(pix.width() + 24, screen.width() - 80), min(pix.height() + 24, screen.height() - 80))

    def closeEvent(self, event):
        if self in _open:
            _open.remove(self)
        super().closeEvent(event)


def show_picture(tile, number):
    """A tile's picture, large, in its own window; nothing without one."""
    if tile[0] is None or tile[0].isNull():
        return None
    w = PictureWindow(tile, number)
    _open.append(w)
    w.show()
    w.raise_()
    w.activateWindow()
    return w
