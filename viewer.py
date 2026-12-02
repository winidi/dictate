"""A window that shows one file a card points at: a PDF's pages or a picture.

A bot's tools may put a link to a file into a card (Yorik's 30-minute link
to an invoice: an attachment's button, a found document's title). Clicking
it opens the file here, in Brepper, instead of the browser. PDFs are drawn
with pdfium (pypdfium2); pictures by Qt. Anything else, or a file that does
not load, goes to the browser as before.

The download runs on a thread; a signal hands the result to the GUI thread.
"""
import threading

import requests
from PyQt6.QtCore import QObject, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QGuiApplication, QImage, QPixmap
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from i18n import tr

MAX_BYTES = 40 * 1024 * 1024   # a scanned contract fits; a video does not
MAX_PAGES = 40                 # drawn here; the browser shows the rest
TIMEOUT = 30

_open = []                     # the windows that are open (Qt would close unreferenced ones)


def fetch(url: str) -> bytes:
    """The file behind url; raises on HTTP errors and files over MAX_BYTES."""
    with requests.get(url, stream=True, timeout=TIMEOUT) as r:
        r.raise_for_status()
        data = bytearray()
        for chunk in r.iter_content(64 * 1024):
            data += chunk
            if len(data) > MAX_BYTES:
                raise ValueError("too large")
        return bytes(data)


def kind_of(data: bytes) -> str:
    """'pdf', 'image' or '' (something to leave to the browser), by content."""
    if data[:1024].lstrip().startswith(b"%PDF"):
        return "pdf"
    if not QImage.fromData(data).isNull():
        return "image"
    return ""


def pdf_pages(data: bytes, width_px: int, limit: int = MAX_PAGES):
    """The PDF's first `limit` pages drawn width_px wide, and the page count."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(data)
    try:
        pages = []
        for i in range(min(len(doc), limit)):
            page = doc[i]
            scale = width_px / max(page.get_width(), 1)
            bmp = page.render(scale=scale, rev_byteorder=True)   # RGB, not BGR
            img = QImage(bytes(bmp.buffer), bmp.width, bmp.height, bmp.stride, QImage.Format.Format_RGB888)
            pages.append(img.copy())                              # own the pixels; bmp goes away
        return pages, len(doc)
    finally:
        doc.close()


class _Loader(QObject):
    done = pyqtSignal(object)    # bytes, or the exception


class FileViewer(QWidget):
    def __init__(self, url: str, title: str = ""):
        super().__init__(None, Qt.WindowType.Window)
        self.url = url
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(title or tr("File"))
        screen = QGuiApplication.primaryScreen().availableGeometry()
        self.resize(min(860, screen.width() - 80), min(1100, screen.height() - 80))

        self.status = QLabel(tr("Loading…"))
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status.setWordWrap(True)
        self.pages = QWidget()
        self.pages_layout = QVBoxLayout(self.pages)
        self.pages_layout.setSpacing(12)
        self.pages_layout.addWidget(self.status)
        self.pages_layout.addStretch(1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(self.pages)

        browser = QPushButton(tr("Open in browser"))
        browser.clicked.connect(self._to_browser)
        bar = QHBoxLayout()
        bar.addStretch(1)
        bar.addWidget(browser)
        layout = QVBoxLayout(self)
        layout.addWidget(self.scroll, 1)
        layout.addLayout(bar)

        self._loader = _Loader()
        self._loader.done.connect(self._on_loaded)
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        try:
            self._loader.done.emit(fetch(self.url))
        except Exception as exc:  # noqa: BLE001 — shown in the window
            self._loader.done.emit(exc)

    def _on_loaded(self, result):
        if isinstance(result, Exception):
            gone = isinstance(result, requests.HTTPError) and result.response is not None \
                and result.response.status_code in (403, 404, 410)
            self.status.setText(tr("This link has expired. Ask again for the file.") if gone
                                else tr("The file could not be loaded."))
            return
        kind = kind_of(result)
        if not kind:
            self._to_browser()
            return
        width = self.scroll.viewport().width() - 24
        if kind == "pdf":
            try:
                images, total = pdf_pages(result, int(width * self.devicePixelRatioF()))
            except Exception:  # noqa: BLE001 — a PDF pdfium cannot read: the browser may
                self._to_browser()
                return
        else:
            img = QImage.fromData(result)
            if img.width() > width * self.devicePixelRatioF():
                img = img.scaledToWidth(int(width * self.devicePixelRatioF()),
                                        Qt.TransformationMode.SmoothTransformation)
            images, total = [img], 1
        self.status.hide()
        at = self.pages_layout.count() - 1          # before the stretch
        for img in images:
            pix = QPixmap.fromImage(img)
            pix.setDevicePixelRatio(self.devicePixelRatioF())
            label = QLabel()
            label.setPixmap(pix)
            label.setMinimumSize(pix.deviceIndependentSize().toSize())   # a whole page; the window scrolls
            label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            self.pages_layout.insertWidget(at, label)
            at += 1
        if total > len(images):
            more = QLabel(tr("… {n} more pages in the browser", n=total - len(images)))
            more.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.pages_layout.insertWidget(at, more)

    def _to_browser(self):
        QDesktopServices.openUrl(QUrl(self.url))
        self.close()

    def closeEvent(self, event):
        if self in _open:
            _open.remove(self)
        super().closeEvent(event)


def show(url: str, title: str = "") -> FileViewer:
    """Open the file at url in its own window."""
    w = FileViewer(url, title)
    _open.append(w)
    w.show()
    w.raise_()
    w.activateWindow()
    return w
