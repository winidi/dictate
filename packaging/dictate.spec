# PyInstaller spec for Dictate: one folder, windowed, on Windows, Linux and macOS.
#
#   python packaging/make_icons.py packaging/build
#   pyinstaller packaging/dictate.spec --noconfirm --distpath packaging/dist --workpath packaging/build/pyi
#
# Result: packaging/dist/Dictate/ (Windows, Linux: dictate/), on macOS also
# packaging/dist/Dictate.app. The version comes from packaging/build/dictate_version.txt
# (written by the build scripts from DICTATE_VERSION or the git tag).
# Models and the llama.cpp runtime are NOT bundled: the app downloads them
# into the data folder on demand, as the script install does.
import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve().parent          # noqa: F821 (SPECPATH comes from PyInstaller)
BUILD = ROOT / "packaging" / "build"
# collect_submodules("server") imports the package in a helper process that
# sees sys.path and the environment, not pathex: put the repository on both,
# whatever folder PyInstaller was started from.
sys.path.insert(0, str(ROOT))
os.environ["PYTHONPATH"] = os.pathsep.join(p for p in (str(ROOT), os.environ.get("PYTHONPATH")) if p)
IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

version_file = BUILD / "dictate_version.txt"
VERSION = version_file.read_text(encoding="utf-8").strip() if version_file.exists() else "0.0.0"
NAME = "dictate" if IS_LINUX else "Dictate"

# pynput picks its backend by import string at run time.
pynput_backends = {
    "win32": ["pynput.keyboard._win32", "pynput.mouse._win32", "pynput._util.win32"],
    "darwin": ["pynput.keyboard._darwin", "pynput.mouse._darwin", "pynput._util.darwin"],
    "linux": ["pynput.keyboard._xorg", "pynput.mouse._xorg", "pynput._util.xorg",
              "pynput.keyboard._uinput", "pynput._util.uinput"],
}["linux" if IS_LINUX else sys.platform]
pynput_backends += ["pynput.keyboard._dummy", "pynput.mouse._dummy"]

hiddenimports = (
    pynput_backends
    # The GUI starts the server in-process and imports its parts lazily.
    + collect_submodules("server")
    # uvicorn resolves protocols, loops and lifespan by import string.
    + collect_submodules("uvicorn")
    + ["multipart", "python_multipart", "soundfile"]
)
# Every module of the app at the top of the repository, also the ones gui.py
# imports only inside a function. The list goes into the bundle as well, so
# `--selftest` imports each of them.
PLATFORM_ONLY = {"winclip": IS_WIN, "evdev_listener": IS_LINUX}
NOT_APP = {"dictate_main", "dictate"}   # the entry itself; dictate.py is the old terminal CLI
app_modules = sorted(p.stem for p in ROOT.glob("*.py")
                     if p.stem not in NOT_APP and PLATFORM_ONLY.get(p.stem, True))
hiddenimports += app_modules
BUILD.mkdir(parents=True, exist_ok=True)
(BUILD / "dictate_modules.txt").write_text("\n".join(app_modules) + "\n", encoding="utf-8")
if not any(m.startswith("server.") for m in hiddenimports):
    raise SystemExit("dictate.spec: the server package was not found; run from the repository")
if IS_LINUX:
    hiddenimports.append("evdev")
    # wm.py asks X11 who owns the marked text (python-xlib, imported lazily).
    hiddenimports += collect_submodules("Xlib")
    # a11y_url.py reads the browser address over AT-SPI with QtDBus (imported lazily).
    hiddenimports.append("PyQt6.QtDBus")
# Packages the other side of the project may add (requirements.txt) are
# found by the analysis as soon as gui.py imports them; qrcode as a lazy one:
try:
    import qrcode  # noqa: F401
    hiddenimports += collect_submodules("qrcode")
except ImportError:
    pass

datas = [
    (str(ROOT / "windows-setup" / "testsatz.wav"), "windows-setup"),   # --selftest, server bench
    (str(ROOT / "fonts" / "SpaceGrotesk-Regular.ttf"), "fonts"),        # the heading font (theme.py)
    (str(ROOT / "fonts" / "SpaceGrotesk-Medium.ttf"), "fonts"),
    (str(ROOT / "fonts" / "SpaceGrotesk-Bold.ttf"), "fonts"),
    (str(ROOT / "fonts" / "OFL.txt"), "fonts"),
    (str(ROOT / "LICENSE"), "."),                                       # the AGPL
    (str(ROOT / "LICENSE-ADDITIONAL-TERMS"), "."),                      # and its additional terms
    (str(ROOT / "THIRD_PARTY_LICENSES.md"), "."),
]
if version_file.exists():
    datas.append((str(version_file), "."))
datas.append((str(BUILD / "dictate_modules.txt"), "."))
datas += collect_data_files("sherpa_onnx")
binaries = collect_dynamic_libs("sherpa_onnx")
# viewer.py draws PDFs with pdfium: the library sits in pypdfium2_raw, its
# version file in pypdfium2 (imported lazily, when a file is opened).
for pkg in ("pypdfium2", "pypdfium2_raw"):
    datas += collect_data_files(pkg)
    binaries += collect_dynamic_libs(pkg)
    hiddenimports += collect_submodules(pkg)

# The built-in phone network: the dictate-net helper (Go, built from the dictatenet
# module into bin/). net_helper.find_helper() looks in <bundle>/bin. An installer
# without it cannot connect a phone, so a missing helper stops the build unless
# DICTATE_NO_NET_HELPER=1 says that is intended.
HELPER = ROOT / "bin" / ("dictate-net.exe" if IS_WIN else "dictate-net")
if HELPER.is_file() and not IS_MAC:
    binaries.append((str(HELPER), "bin"))
elif not IS_MAC and os.environ.get("DICTATE_NO_NET_HELPER") != "1":
    raise SystemExit(f"dictate.spec: {HELPER} is missing (build it from dictatenet, or set DICTATE_NO_NET_HELPER=1)")

icon = None
if IS_WIN and (BUILD / "dictate.ico").exists():
    icon = str(BUILD / "dictate.ico")
elif IS_MAC and (BUILD / "dictate.icns").exists():
    icon = str(BUILD / "dictate.icns")

version_info = None
if IS_WIN:
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
    )
    nums = [int(p) for p in (VERSION.split("-")[0].split(".") + ["0", "0", "0"])[:3] if p.isdigit()]
    nums = (nums + [0, 0, 0, 0])[:4]
    version_info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=tuple(nums), prodvers=tuple(nums)),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("CompanyName", "winidi"),
                StringStruct("FileDescription", "Brepper Dictate"),
                StringStruct("FileVersion", VERSION),
                StringStruct("InternalName", "Dictate"),
                StringStruct("OriginalFilename", "Dictate.exe"),
                StringStruct("ProductName", "Brepper Dictate"),
                StringStruct("ProductVersion", VERSION),
            ])]),
            VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
        ],
    )

a = Analysis(  # noqa: F821
    [str(ROOT / "dictate_main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "IPython", "matplotlib", "PyQt5", "PySide6", "PySide2"],
    runtime_hooks=[str(ROOT / "packaging" / "pyi_rth_findlib.py")] if IS_LINUX else [],
    noarchive=False,
)
if IS_LINUX:
    # Libraries every target desktop has in a newer version. Bundling the
    # build system's older copies breaks what the host loads into the
    # process: Mesa's GL drivers want a newer libstdc++, the ALSA/PipeWire
    # plugins a newer libasound, GTK a newer GLib. The same idea as the
    # AppImage exclude list. The .deb depends on the packages instead.
    # (libjack stays: the bundled PortAudio links it and not every distro has it.)
    HOST_LIBS = ("libstdc++.so", "libgcc_s.so", "libasound.so", "libfontconfig.so",
                 "libfreetype.so", "libX11.so", "libX11-xcb.so", "libxcb.so", "libdbus-1.so",
                 "libglib-2.0.so", "libgobject-2.0.so", "libgio-2.0.so", "libgmodule-2.0.so",
                 "libgthread-2.0.so", "libsystemd.so", "libz.so", "libexpat.so", "libselinux.so",
                 "libmount.so", "libblkid.so", "libgcrypt.so", "libgpg-error.so", "libuuid.so")
    a.binaries = [b for b in a.binaries if not os.path.basename(b[0]).startswith(HOST_LIBS)]

pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    console=False,
    icon=icon,
    version=version_info,
    upx=False,
    # The Linux .deb and AppImage run the bundled executable from /opt or a
    # mount; nothing gets stripped so tracebacks stay readable.
    strip=False,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    name=NAME,
    upx=False,
    strip=False,
)

if IS_MAC:
    app = BUNDLE(  # noqa: F821
        coll,
        name="Brepper Dictate.app",
        icon=icon,
        bundle_identifier="com.github.winidi.dictate",
        version=VERSION,
        info_plist={
            "CFBundleName": "Brepper Dictate",
            "CFBundleDisplayName": "Brepper Dictate",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
            # Asked by macOS the first time the app opens the microphone.
            "NSMicrophoneUsageDescription":
                "Dictate records your voice while you hold the hotkey and turns it into text.",
            # Typing the text into other apps sends synthetic key events.
            "NSAppleEventsUsageDescription":
                "Dictate types the dictated text into the app you are working in.",
            # Accessibility and Input Monitoring have no Info.plist strings:
            # macOS asks for them in System Settings > Privacy & Security
            # the first time the keyboard hook starts.
        },
    )
