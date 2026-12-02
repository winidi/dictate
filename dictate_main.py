#!/usr/bin/env python3
"""Entry point of the packaged Dictate (the PyInstaller builds in packaging/).

    dictate                  start the tray app (the same as `python gui.py`)
    dictate --selftest       headless check, no hotkey, no tray, exits:
                             bundle complete? Parakeet model there (downloaded
                             into the data folder if missing)? Does it read the
                             test sentence? Exit code 0 = all fine.
        --no-download        fail instead of downloading a missing model
        --out FILE           also write the report to FILE (UTF-8)
    dictate --version        print the version
    dictate server ...       the Dictate server's command line (python -m server)

Settings and models stay where the script install keeps them
(%APPDATA%\\Dictate and %LOCALAPPDATA%\\Dictate on Windows, ~/.config/dictate
and ~/.local/share/dictate on Linux), so switching from install.ps1 or
install.sh to the installer keeps everything.
"""
import json
import os
import sys
import threading
import time
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
# Bundled read-only files (the test sentence, the version) live in the
# PyInstaller folder when frozen, next to this file otherwise.
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
TEST_WAV = RESOURCE_DIR / "windows-setup" / "testsatz.wav"
EXPECTED_WORDS = {"termin", "donnerstag", "angebot", "prüfen"}   # what testsatz.wav says

# Modules the frozen app needs at some point, several of them imported only
# lazily (the server, the model download). Missing one here means the
# PyInstaller spec lost it.
REQUIRED_MODULES = [
    "numpy", "requests", "sounddevice", "soundfile", "sherpa_onnx", "huggingface_hub",
    "pynput.keyboard", "pynput.mouse", "PyQt6.QtCore", "PyQt6.QtGui", "PyQt6.QtWidgets",
    "fastapi", "uvicorn", "multipart", "qrcode",
    "server", "server.app", "server.pool", "server.tokens", "server.usage", "server.__main__",
]
if sys.platform.startswith("linux"):
    REQUIRED_MODULES.append("evdev")


def app_modules():
    """The app's own top-level modules: the list the build put into the
    bundle, or the .py files next to this one when run from source."""
    listed = RESOURCE_DIR / "dictate_modules.txt"
    if listed.exists():
        return [m for m in listed.read_text(encoding="utf-8").split() if m]
    platform_only = {"winclip": sys.platform == "win32", "evdev_listener": sys.platform.startswith("linux")}
    return sorted(p.stem for p in RESOURCE_DIR.glob("*.py")
                  if p.stem not in ("dictate_main", "dictate") and platform_only.get(p.stem, True))


def version():
    try:
        return (RESOURCE_DIR / "dictate_version.txt").read_text(encoding="utf-8").strip() or "dev"
    except OSError:
        return "dev"


# ---------------------------------------------------------------------------
# Console output for the windowed build

def _ensure_console_output():
    """A windowed Windows build has no stdout. Started from a console, write
    to that console; started with redirected handles (CI, bash), Python has
    them already. Anything else goes nowhere instead of failing."""
    if sys.platform == "win32" and (sys.stdout is None or sys.stderr is None):
        try:
            import ctypes
            if ctypes.windll.kernel32.AttachConsole(-1):   # ATTACH_PARENT_PROCESS
                con = open("CONOUT$", "w", encoding="utf-8", errors="replace")
                if sys.stdout is None:
                    sys.stdout = con
                if sys.stderr is None:
                    sys.stderr = con
        except Exception:
            pass
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
        else:
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


# ---------------------------------------------------------------------------
# --selftest

class _Report:
    def __init__(self, out_path):
        self.lines = []
        self.checks = []
        self.out_path = out_path

    def say(self, text=""):
        self.lines.append(text)
        print(text, flush=True)

    def check(self, name, ok, info=""):
        self.checks.append((name, bool(ok)))
        self.say(f"  [{'OK' if ok else 'FAIL'}] {name}{'  ' + info if info else ''}")

    def save(self):
        if self.out_path:
            Path(self.out_path).write_text("\n".join(self.lines) + "\n", encoding="utf-8")


def _read_wav(path, sample_rate):
    import wave

    import numpy as np
    with wave.open(str(path), "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (sample_rate, 1, 2):
            raise ValueError(f"{path.name}: expected {sample_rate} Hz mono 16 bit")
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).copy()


def selftest(no_download=False, out_path=None):
    rep = _Report(out_path)
    rep.say(f"Dictate {version()} selftest ({sys.platform}, Python {sys.version.split()[0]}, "
            f"{'frozen' if FROZEN else 'source'})")
    # Never the real hotkey or a tray: Qt draws off screen unless a display
    # was asked for explicitly (QT_QPA_PLATFORM=xcb under Xvfb, say).
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        os.environ.setdefault("PYNPUT_BACKEND", "dummy")

    # 1 Bundle: every module imports.
    rep.say("\n1 Bundle")
    import importlib
    missing = []
    modules = REQUIRED_MODULES + app_modules()
    for name in modules:
        try:
            importlib.import_module(name)
        except BaseException as e:   # a SystemExit from a module counts as missing too
            missing.append(f"{name} ({type(e).__name__}: {e})")
    rep.check("all modules import", not missing, "; ".join(missing) or f"{len(modules)} modules")

    try:
        # uvicorn resolves its HTTP protocol, event loop and lifespan by import
        # string when it starts; load() does exactly that without a socket.
        import uvicorn
        from fastapi import FastAPI
        cfg = uvicorn.Config(FastAPI(), host="127.0.0.1", port=0, log_level="warning")
        cfg.load()
        rep.check("server runtime (uvicorn) loads", True, f"http={cfg.http_protocol_class.__module__}")
    except Exception as e:
        rep.check("server runtime (uvicorn) loads", False, f"{type(e).__name__}: {e}")

    try:
        from PyQt6.QtGui import QGuiApplication
        app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
        import gui
        pix = gui._app_icon_pixmap(64)
        rep.check("Qt starts and draws", not pix.isNull(), f"platform={app.platformName()}")
    except Exception as e:
        rep.check("Qt starts and draws", False, f"{type(e).__name__}: {e}")

    try:
        import sounddevice as sd
        rep.check("PortAudio loads", True, sd.get_portaudio_version()[1])
    except Exception as e:
        rep.check("PortAudio loads", False, f"{type(e).__name__}: {e}")

    # macOS ends a program that asks for the keyboard layout outside the main
    # thread; pynput's listener and typing do just that unless core pinned it.
    # Without the pin this check is where the selftest dies.
    if sys.platform == "darwin":
        try:
            import core
            from pynput import keyboard
            pinned = core.pin_mac_keyboard_layout()
            listener = keyboard.Listener(on_press=lambda k: None)
            listener.start()
            time.sleep(1.0)
            listener.stop()
            made = []
            worker = threading.Thread(target=lambda: made.append(keyboard.Controller()), daemon=True)
            worker.start()
            worker.join(10)
            rep.check("keyboard listener and typing start off the main thread", pinned and bool(made),
                      "layout pinned" if pinned else "layout not pinned")
        except Exception as e:
            rep.check("keyboard listener and typing start off the main thread", False, f"{type(e).__name__}: {e}")
        import subprocess
        import core
        # Typing needs the Accessibility permission; the app asks with this call.
        try:
            import HIServices
            rep.check("Accessibility check loads", True,
                      "allowed" if HIServices.AXIsProcessTrusted() else "not allowed (normal on a build machine)")
        except Exception as e:
            rep.check("Accessibility check loads", False, f"{type(e).__name__}: {e}")
        # Pasting goes through the clipboard; umlauts must survive pbcopy.
        try:
            core.mac_set_clipboard("Grüße – ok".encode())
            back = subprocess.run(["pbpaste"], capture_output=True, timeout=5,
                                  env={**os.environ, **core._MAC_UTF8}).stdout.decode()
            rep.check("clipboard keeps umlauts", back == "Grüße – ok", repr(back))
        except Exception as e:
            rep.check("clipboard keeps umlauts", False, f"{type(e).__name__}: {e}")
        # Written text: the llama.cpp build for the Mac starts.
        if not no_download:
            try:
                import polish
                binary = polish.server_binary("auto") or polish.download_runtime("auto")
                out = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=60)
                rep.check("llama.cpp for written text runs", out.returncode == 0,
                          (out.stdout + out.stderr).strip().splitlines()[-1][:80] if (out.stdout + out.stderr).strip() else "")
            except Exception as e:
                rep.check("llama.cpp for written text runs", False, f"{type(e).__name__}: {e}")

    # The phone network helper ships with every installer (not on macOS yet).
    if FROZEN and sys.platform != "darwin":
        try:
            import subprocess
            import net_helper
            exe = net_helper.find_helper({})
            ran = exe and subprocess.run([exe, "-h"], capture_output=True, timeout=20,
                                         creationflags=net_helper._NO_WINDOW).returncode == 0
            rep.check("phone network helper runs", bool(ran), exe or "dictate-net not found in the bundle")
        except Exception as e:
            rep.check("phone network helper runs", False, f"{type(e).__name__}: {e}")

    # 2 Model
    import core
    import local_stt
    rep.say(f"\n2 Parakeet model in {local_stt.MODEL_DIR}")
    if not local_stt.model_installed():
        if no_download:
            rep.say("  missing, --no-download given")
        else:
            rep.say("  missing, downloading (about 640 MB, one time) ...")
            last = [0.0]

            def progress(msg):
                if time.monotonic() - last[0] >= 5:   # one line every few seconds is enough
                    last[0] = time.monotonic()
                    rep.say("  " + str(msg))
            try:
                local_stt.download_model(progress)
            except Exception as e:
                rep.say(f"  download failed: {e}")
    rep.check("model present", local_stt.model_installed())

    # 3 Test sentence
    rep.say(f"\n3 Test sentence {TEST_WAV.name}")
    text = ""
    if local_stt.model_installed():
        try:
            cfg = dict(core.load_config())   # read only; nothing is saved
            cfg.update(provider="parakeet_local", model=core.PROVIDERS["parakeet_local"]["default_model"])
            audio = _read_wav(TEST_WAV, core.SAMPLE_RATE)
            start = time.monotonic()
            text = core.transcribe(audio, cfg)
            rep.say(f"  recognized in {time.monotonic() - start:.1f} s: {text}")
        except Exception as e:
            rep.say(f"  {type(e).__name__}: {e}")
    hits = {w for w in EXPECTED_WORDS if w in text.lower()}
    rep.check("speech recognized", len(hits) >= 3, f"{len(hits)} of {len(EXPECTED_WORDS)} key words")

    failed = [n for n, ok in rep.checks if not ok]
    rep.say("\nRESULT: " + ("OK" if not failed else "FAILED: " + ", ".join(failed)))
    rep.say(json.dumps({"selftest": "ok" if not failed else "failed", "version": version(),
                        "platform": sys.platform, "text": text,
                        "model_dir": str(local_stt.MODEL_DIR), "config_dir": str(core.CONFIG_DIR)},
                       ensure_ascii=False))
    rep.save()
    return 0 if not failed else 1


# ---------------------------------------------------------------------------
# Linux: access to /dev/input for the hotkeys on Wayland

INPUT_HELPER = "dictate-input-group"   # next to the executable in the .deb and the AppImage


def _input_readable():
    import glob
    devices = glob.glob("/dev/input/event*")
    return any(os.access(d, os.R_OK) for d in devices)


def _listed_in_input_group():
    """True once /etc/group lists the user, even before the next login."""
    try:
        import getpass
        import grp
        g = grp.getgrnam("input")
        return getpass.getuser() in g.gr_mem or g.gr_gid in os.getgroups()
    except (KeyError, OSError, ImportError):
        return False


def _input_marker():
    import core
    return core.CONFIG_DIR / "input-access-asked"


def maybe_offer_input_access():
    """First start on Wayland without access to the keyboards: ask once
    (in a child process, so the app's own QApplication starts clean)."""
    if not sys.platform.startswith("linux") or os.environ.get("XDG_SESSION_TYPE") != "wayland":
        return
    if not FROZEN:
        return   # script installs use install.sh, which does this with sudo
    try:
        if _input_readable() or _listed_in_input_group() or _input_marker().exists():
            return
    except Exception:
        return
    import subprocess
    try:
        subprocess.run([sys.executable, "--input-access"], timeout=600)
    except Exception:
        pass


def input_access_dialog():
    """Ask whether Dictate may read the keyboards, add the user to group
    'input' through pkexec (a polkit password prompt) and say that a new
    login is needed. Remembers that it asked, whatever the answer."""
    import shutil
    import subprocess

    import core
    import i18n
    from PyQt6.QtWidgets import QApplication, QMessageBox
    app = QApplication(sys.argv[:1])
    i18n.set_language(core.load_config().get("ui_language", "auto"))
    de = i18n.language() == "de"
    helper = Path(sys.executable).resolve().parent / INPUT_HELPER
    if de:
        title, text = "Brepper Dictate: Tastenzugriff", (
            "Unter Wayland gibt der Desktop Tastendrücke nicht an andere Programme weiter.\n\n"
            "Damit Dictate die Diktiertaste überall bemerkt, braucht dein Benutzer Lesezugriff "
            "auf die Eingabegeräte (Gruppe „input“). Dafür fragt das System einmal nach deinem "
            "Passwort.\n\nJetzt einrichten?")
        yes, no = "Einrichten", "Später"
        done = ("Fertig. Bitte einmal ab- und wieder anmelden (oder neu starten), "
                "dann reagiert Dictate auf die Taste.")
        failed = "Das hat nicht geklappt. Im Terminal geht es so:\n\nsudo usermod -aG input $USER\n\nDanach ab- und wieder anmelden."
    else:
        title, text = "Brepper Dictate: keyboard access", (
            "On Wayland the desktop does not pass key presses on to other programs.\n\n"
            "For Dictate to notice its hotkey everywhere, your user needs read access to the "
            "input devices (group 'input'). The system asks for your password once.\n\nSet it up now?")
        yes, no = "Set up", "Later"
        done = "Done. Please log out and back in (or restart); then Dictate reacts to the key."
        failed = "That did not work. In a terminal:\n\nsudo usermod -aG input $USER\n\nThen log out and back in."
    box = QMessageBox(QMessageBox.Icon.Question, title, text)
    b_yes = box.addButton(yes, QMessageBox.ButtonRole.AcceptRole)
    box.addButton(no, QMessageBox.ButtonRole.RejectRole)
    box.exec()
    try:
        marker = _input_marker()
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(time.strftime("%Y-%m-%d %H:%M:%S") + "\n")
    except OSError:
        pass
    if box.clickedButton() is not b_yes:
        return 0
    # The .deb ships a helper with its own polkit message. An AppImage cannot
    # hand root a file inside its FUSE mount, so it asks for usermod itself.
    if helper.exists() and not os.environ.get("APPIMAGE"):
        cmd = ["pkexec", str(helper)]
    else:
        import getpass
        cmd = ["pkexec", "usermod", "-a", "-G", "input", getpass.getuser()]
    ok = False
    if shutil.which("pkexec"):
        try:
            ok = subprocess.run(cmd, timeout=300).returncode == 0
        except Exception:
            ok = False
    QMessageBox.information(None, title, done) if ok else QMessageBox.warning(None, title, failed)
    del app
    return 0


# ---------------------------------------------------------------------------

def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["server"]:
        _ensure_console_output()
        from server import __main__ as server_cli
        sys.argv = ["dictate server"] + argv[1:]
        return server_cli.main()
    if "--version" in argv:
        _ensure_console_output()
        print(f"Dictate {version()}")
        return 0
    if "--selftest" in argv:
        _ensure_console_output()
        out = None
        if "--out" in argv and argv.index("--out") + 1 < len(argv):
            out = argv[argv.index("--out") + 1]
        return selftest(no_download="--no-download" in argv, out_path=out)
    if "--input-access" in argv:
        return input_access_dialog()
    maybe_offer_input_access()
    import gui
    return gui.main()


if __name__ == "__main__":
    sys.exit(main())
