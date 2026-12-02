"""viewer.py: a card's file (a PDF or a picture) shown in Brepper's own window."""
import io
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QBuffer, QByteArray, QIODevice  # noqa: E402
from PyQt6.QtGui import QImage  # noqa: E402
from PyQt6.QtWidgets import QApplication, QLabel  # noqa: E402

import viewer  # noqa: E402

pdfium = pytest.importorskip("pypdfium2")


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def a_pdf(pages=2) -> bytes:
    doc = pdfium.PdfDocument.new()
    for _ in range(pages):
        doc.new_page(595, 842)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def a_png() -> bytes:
    img = QImage(40, 20, QImage.Format.Format_RGB888)
    img.fill(0x3366cc)
    buf = QByteArray()
    dev = QBuffer(buf)
    dev.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(dev, "PNG")
    return bytes(buf)


def test_it_tells_a_pdf_and_a_picture_by_their_content(app):
    assert viewer.kind_of(a_pdf()) == "pdf"
    assert viewer.kind_of(a_png()) == "image"
    assert viewer.kind_of(b"<html><script>x</script></html>") == ""   # left to the browser


def test_pdf_pages_are_drawn_to_the_width_asked(app):
    pages, total = viewer.pdf_pages(a_pdf(3), 600, limit=2)
    assert total == 3 and len(pages) == 2
    assert pages[0].width() == 600 and abs(pages[0].height() - 842 * 600 / 595) <= 1


def _labels_with_pictures(w):
    return [lb for lb in w.pages.findChildren(QLabel) if lb.pixmap() is not None and not lb.pixmap().isNull()]


def test_the_window_shows_the_pages_and_sends_the_rest_to_the_browser(app, monkeypatch):
    sent = []
    monkeypatch.setattr(viewer.threading, "Thread", lambda target, daemon: type("T", (), {"start": lambda s: None})())
    monkeypatch.setattr(viewer.QDesktopServices, "openUrl", lambda url: sent.append(url.toString()))
    w = viewer.FileViewer("https://home.example/api/file-links/a.b", "Invoice.pdf")
    w._on_loaded(a_pdf(2))
    assert len(_labels_with_pictures(w)) == 2 and w.windowTitle() == "Invoice.pdf"

    w = viewer.FileViewer("https://home.example/api/file-links/c.d")
    w._on_loaded(b"PK\x03\x04 an office file")
    assert sent == ["https://home.example/api/file-links/c.d"]


def test_an_expired_link_says_so(app, monkeypatch):
    import requests
    monkeypatch.setattr(viewer.threading, "Thread", lambda target, daemon: type("T", (), {"start": lambda s: None})())
    w = viewer.FileViewer("https://home.example/api/file-links/old.x")
    resp = requests.Response()
    resp.status_code = 404
    w._on_loaded(requests.HTTPError(response=resp))
    assert "expired" in w.status.text() or "abgelaufen" in w.status.text()
