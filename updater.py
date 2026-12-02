"""One-click updates: find a newer version in the feed, download it, check
its signature and install it the way this copy of Dictate was installed.

The feed and the signature scheme are described in docs/updates.md. In
short: latest.json names the files, SHA256SUMS holds their hashes and
SHA256SUMS.sig is an Ed25519 signature of SHA256SUMS. Nothing is installed
unless that signature checks out against PUBLIC_KEY, so a hijacked download
server cannot hand out its own "update".

Install kinds:
    windows   the per-user Inno Setup install: the new setup runs silently
    deb       /opt/dictate from the .deb: the root helper dictate-update
              (polkit, no password) checks the signature again and installs
    appimage  the file in $APPIMAGE is replaced
    source    run from a checkout: no updates (git pull)
"""
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

import requests

import core
from i18n import tr

PUBLIC_KEY = "7reUmbTwKWq2/Cr0a8MvX65jQ0zJjAoRZhmu9JyQm2k="   # Ed25519, see docs/updates.md
DEFAULT_FEED = "https://brepper.com/download/"
CHECK_EVERY = 24 * 3600          # seconds between automatic checks
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
DEB_HELPER = Path("/opt/dictate/dictate-update")


class UpdateError(Exception):
    """A sentence for the user: what went wrong with the update."""


def current_version() -> str:
    try:
        return (RESOURCE_DIR / "dictate_version.txt").read_text(encoding="utf-8").strip() or "dev"
    except OSError:
        return "dev"


def version_key(v: str):
    """Sortable form of "0.9.4" or "0.9.3+dev6", None for anything else.
    A +devN build comes after the release it starts from and before the
    next one: 0.9.3 < 0.9.3+dev5 < 0.9.3+dev6 < 0.9.4."""
    m = re.fullmatch(r"(\d+(?:\.\d+)*)(?:\+dev(\d+))?", (v or "").strip())
    if not m:
        return None
    nums = tuple(int(x) for x in m.group(1).split("."))
    nums += (0,) * (4 - len(nums))
    return nums, int(m.group(2) or 0)


def is_newer(candidate: str, current: str) -> bool:
    c, k = version_key(candidate), version_key(current)
    if c is None:
        return False
    if k is None:            # "dev" (from source) or an old git-hash build: any proper version is newer
        return current != "dev"
    return c > k


def install_kind() -> str:
    if not getattr(sys, "frozen", False):
        return "source"
    if core.IS_WINDOWS:
        return "windows"
    if core.IS_LINUX:
        if os.environ.get("APPIMAGE"):
            return "appimage"
        if Path(sys.executable).resolve().is_relative_to(Path("/opt/dictate")) and DEB_HELPER.exists():
            return "deb"
    return "unsupported"


FEED_KEY = {"windows": "windows", "deb": "deb", "appimage": "appimage"}


@dataclass
class Update:
    version: str
    notes: str
    file: str          # file name in the feed
    feed: str          # feed base URL, ending in /


def _join(feed: str, name: str) -> str:
    if "/" in name or "\\" in name or name in ("", ".", ".."):
        raise UpdateError(tr("The update feed names an odd file: {name}", name=name))
    return feed + urllib.parse.quote(name)


def _file_path(url: str) -> Path:
    """file:///home/x/feed/a or file:///C:/feed/a as a local path."""
    import urllib.request
    return Path(urllib.request.url2pathname(urllib.parse.urlparse(url).path))


def _fetch(url: str, timeout=15) -> bytes:
    if url.startswith("file://"):
        return _file_path(url).read_bytes()
    r = requests.get(url, timeout=timeout)
    r.raise_for_status()
    return r.content


def normalize_feed(feed: str) -> str:
    feed = (feed or DEFAULT_FEED).strip()
    if feed.endswith("latest.json"):
        feed = feed[: -len("latest.json")]
    return feed if feed.endswith("/") else feed + "/"


def check(cfg, kind=None, current=None):
    """The update for this install, or None when there is none. Raises
    UpdateError when the feed cannot be read."""
    kind = kind or install_kind()
    current = current or current_version()
    if kind not in FEED_KEY:
        return None
    feed = normalize_feed(cfg.get("update_feed"))
    try:
        meta = json.loads(_fetch(feed + "latest.json"))
    except Exception as e:
        raise UpdateError(tr("Could not read the update feed: {err}", err=e)) from e
    version = str(meta.get("version", ""))
    name = (meta.get("files") or {}).get(FEED_KEY[kind])
    if not name or not is_newer(version, current):
        return None
    _join(feed, name)        # rejects odd names early
    return Update(version, str(meta.get("notes", "")), name, feed)


def verify_sums(sums: bytes, sig: bytes, public_key_b64: str = PUBLIC_KEY) -> None:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64))
    try:
        key.verify(sig, sums)
    except InvalidSignature:
        raise UpdateError(tr("The update is not signed with the Dictate key. Nothing was installed.")) from None


def expected_hash(sums: bytes, name: str) -> str:
    for line in sums.decode("utf-8", errors="replace").splitlines():
        parts = line.strip().split()
        if len(parts) == 2 and parts[1].lstrip("*") == name and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            return parts[0]
    raise UpdateError(tr("The update file is missing from the signed list. Nothing was installed."))


def download(update: Update, progress=None, public_key_b64: str = PUBLIC_KEY) -> Path:
    """Fetch the file and the signed hash list into a new temporary folder
    and check both. Returns the folder; the file has its feed name in it.
    progress(fraction) is called while downloading."""
    folder = Path(tempfile.mkdtemp(prefix="dictate-update-"))
    sums = _fetch(update.feed + "SHA256SUMS")
    sig = _fetch(update.feed + "SHA256SUMS.sig")
    verify_sums(sums, sig, public_key_b64)
    want = expected_hash(sums, update.file)
    (folder / "SHA256SUMS").write_bytes(sums)
    (folder / "SHA256SUMS.sig").write_bytes(sig)
    target = folder / update.file
    url = _join(update.feed, update.file)
    h = hashlib.sha256()
    if url.startswith("file://"):
        src = _file_path(url)
        with open(src, "rb") as fi, open(target, "wb") as fo:
            for chunk in iter(lambda: fi.read(1 << 20), b""):
                h.update(chunk)
                fo.write(chunk)
    else:
        with requests.get(url, stream=True, timeout=(10, 120)) as r:
            r.raise_for_status()
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            with open(target, "wb") as fo:
                for chunk in r.iter_content(1 << 20):
                    h.update(chunk)
                    fo.write(chunk)
                    done += len(chunk)
                    if progress and total:
                        progress(done / total)
    if h.hexdigest() != want:
        shutil.rmtree(folder, ignore_errors=True)
        raise UpdateError(tr("The download does not match its signature. Nothing was installed."))
    if progress:
        progress(1.0)
    return folder


def install(folder: Path, update: Update, kind=None):
    """Install the checked download. Returns the command that starts the new
    version (the caller quits Dictate and runs it), or None when the
    installer starts Dictate itself (Windows)."""
    kind = kind or install_kind()
    path = folder / update.file
    if kind == "deb":
        r = subprocess.run(["pkexec", str(DEB_HELPER), str(folder)], capture_output=True, text=True)
        if r.returncode != 0:
            said = (r.stderr or r.stdout or "").strip().splitlines()
            core.log.warning("update helper failed (%s): %s", r.returncode, " | ".join(said[-3:]))
            raise UpdateError(tr("Installing the update failed: {why}", why=said[-1] if said else r.returncode))
        return ["/usr/bin/dictate"]
    if kind == "appimage":
        current = Path(os.environ["APPIMAGE"])
        tmp = current.with_name(current.name + ".new")
        shutil.copyfile(path, tmp)
        tmp.chmod(0o755)
        os.replace(tmp, current)
        return [str(current)]
    if kind == "windows":
        flags = 0x00000008 | 0x00000200      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([str(path), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                         creationflags=flags, close_fds=True)
        return None
    raise UpdateError(tr("This copy of Dictate cannot update itself."))
