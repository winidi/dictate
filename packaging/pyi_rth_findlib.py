# PyInstaller runtime hook (Linux): sounddevice looks for PortAudio with
# ctypes.util.find_library, which only knows the system's libraries. The
# system copy wins (the .deb depends on libportaudio2); where there is none
# (the AppImage on Fedora, Arch, ...) the copy in the bundle is used.
import ctypes.util
import glob
import os
import sys

_find_library = ctypes.util.find_library


def _find_library_in_bundle(name):
    found = _find_library(name)
    if found:
        return found
    hits = sorted(glob.glob(os.path.join(sys._MEIPASS, f"lib{name}.so*")))
    return hits[0] if hits else None


ctypes.util.find_library = _find_library_in_bundle
