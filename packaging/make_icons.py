"""Draw the Dictate icon (the same one the app paints itself, gui.py) into the
files the installers need:

    dictate.ico       Windows: exe, shortcuts, uninstaller (16..256 px)
    dictate.png       Linux: 256 px for the desktop entry
    dictate-512.png   Linux: AppImage / hicolor 512 px
    dictate.icns      macOS: the .app bundle

    python packaging/make_icons.py OUT_DIR
"""
import os
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform.startswith("linux"):
    os.environ.setdefault("PYNPUT_BACKEND", "dummy")

from PyQt6.QtCore import QBuffer, QIODevice  # noqa: E402
from PyQt6.QtGui import QGuiApplication  # noqa: E402


def png_bytes(gui, size):
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not gui._app_icon_pixmap(size).save(buf, "PNG"):
        raise RuntimeError(f"could not draw the {size} px icon")
    return bytes(buf.data())


def write_icns(path, gui):
    # PNG-backed entries, readable by every macOS since 10.7.
    entries = [(b"ic07", 128), (b"ic08", 256), (b"ic09", 512), (b"ic10", 1024),
               (b"ic11", 32), (b"ic12", 64), (b"ic13", 256), (b"ic14", 512)]
    body = b""
    for kind, size in entries:
        data = png_bytes(gui, size)
        body += kind + struct.pack(">I", len(data) + 8) + data
    Path(path).write_bytes(b"icns" + struct.pack(">I", len(body) + 8) + body)


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "packaging" / "build")
    out.mkdir(parents=True, exist_ok=True)
    app = QGuiApplication(sys.argv[:1])  # noqa: F841  (QPixmap needs it)
    import gui
    gui.write_app_icon(str(out / "dictate.ico"))
    (out / "dictate.png").write_bytes(png_bytes(gui, 256))
    (out / "dictate-512.png").write_bytes(png_bytes(gui, 512))
    write_icns(out / "dictate.icns", gui)
    print(f"icons written to {out}")


if __name__ == "__main__":
    main()
