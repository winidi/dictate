"""updater.py: versions, the feed, the signature check and the installs,
against a local file:// feed signed with a throwaway key."""
import base64
import hashlib
import json
import sys

import pytest

cryptography = pytest.importorskip("cryptography")
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

import updater  # noqa: E402


@pytest.mark.parametrize("new, old, newer", [
    ("0.9.4", "0.9.3", True),
    ("0.9.3+dev6", "0.9.3+dev5", True),
    ("0.9.3+dev10", "0.9.3+dev9", True),
    ("0.9.3+dev5", "0.9.3", True),
    ("0.9.4", "0.9.3+dev9", True),
    ("0.9.3", "0.9.3+dev2", False),
    ("0.9.3", "0.9.3", False),
    ("0.10.0", "0.9.9", True),
    ("1.0", "0.9.9", True),
    ("0.9.3", "0.9.3+git.8413167", True),   # the old hash builds: any proper version replaces them
    ("0.9.4", "dev", False),                 # run from source: never
    ("garbage", "0.9.3", False),
])
def test_versions_compare_as_numbers_with_dev_builds_between_releases(new, old, newer):
    assert updater.is_newer(new, old) is newer


def make_key():
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return priv, base64.b64encode(pub).decode()


def make_feed(tmp_path, priv, version="0.9.4", name="dictate_0.9.4_amd64.deb", payload=b"new dictate"):
    feed = tmp_path / "feed"
    feed.mkdir()
    (feed / name).write_bytes(payload)
    (feed / "latest.json").write_text(json.dumps({"version": version, "notes": "Neu", "files": {"deb": name}}))
    sums = f"{hashlib.sha256(payload).hexdigest()}  {name}\n".encode()
    (feed / "SHA256SUMS").write_bytes(sums)
    (feed / "SHA256SUMS.sig").write_bytes(priv.sign(sums))
    return feed


def test_check_finds_a_newer_version_for_this_kind_of_install(tmp_path):
    priv, _ = make_key()
    feed = make_feed(tmp_path, priv)
    cfg = {"update_feed": feed.as_uri()}
    u = updater.check(cfg, kind="deb", current="0.9.3+dev5")
    assert (u.version, u.file, u.feed) == ("0.9.4", "dictate_0.9.4_amd64.deb", feed.as_uri() + "/")
    assert updater.check(cfg, kind="deb", current="0.9.4") is None           # up to date
    assert updater.check(cfg, kind="windows", current="0.9.3") is None       # no Windows build in this feed
    assert updater.check(cfg, kind="source", current="0.9.3") is None
    # The feed may be given as the latest.json URL too.
    assert updater.check({"update_feed": (feed / "latest.json").as_uri()}, kind="deb", current="0.9.3").version == "0.9.4"
    with pytest.raises(updater.UpdateError):
        updater.check({"update_feed": (tmp_path / "nowhere").as_uri()}, kind="deb", current="0.9.3")


def test_download_checks_signature_and_hash(tmp_path):
    priv, pub = make_key()
    feed = make_feed(tmp_path, priv)
    u = updater.check({"update_feed": feed.as_uri()}, kind="deb", current="0.9.3")
    folder = updater.download(u, public_key_b64=pub)
    assert (folder / u.file).read_bytes() == b"new dictate"
    assert (folder / "SHA256SUMS.sig").exists()
    # Signed with another key: refused.
    _, other = make_key()
    with pytest.raises(updater.UpdateError, match="not signed"):
        updater.download(u, public_key_b64=other)
    # The file was swapped after signing: refused.
    (feed / u.file).write_bytes(b"evil")
    with pytest.raises(updater.UpdateError, match="does not match"):
        updater.download(u, public_key_b64=pub)
    # The hash list was edited after signing: refused.
    (feed / "SHA256SUMS").write_bytes(f"{hashlib.sha256(b'evil').hexdigest()}  {u.file}\n".encode())
    with pytest.raises(updater.UpdateError, match="not signed"):
        updater.download(u, public_key_b64=pub)


def test_a_file_name_with_a_path_is_refused(tmp_path):
    priv, _ = make_key()
    feed = make_feed(tmp_path, priv)
    (feed / "latest.json").write_text(json.dumps({"version": "0.9.4", "files": {"deb": "../../etc/passwd"}}))
    with pytest.raises(updater.UpdateError):
        updater.check({"update_feed": feed.as_uri()}, kind="deb", current="0.9.3")


def test_the_built_in_key_is_a_valid_ed25519_public_key():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    Ed25519PublicKey.from_public_bytes(base64.b64decode(updater.PUBLIC_KEY))


linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="AppImage and .deb are Linux installs")


@linux_only
def test_appimage_update_replaces_the_running_file(tmp_path, monkeypatch):
    priv, pub = make_key()
    feed = make_feed(tmp_path, priv, name="Dictate-0.9.4-x86_64.AppImage", payload=b"#!new appimage")
    (feed / "latest.json").write_text(json.dumps({"version": "0.9.4", "files": {"appimage": "Dictate-0.9.4-x86_64.AppImage"}}))
    current = tmp_path / "apps" / "Dictate.AppImage"
    current.parent.mkdir()
    current.write_bytes(b"old")
    monkeypatch.setenv("APPIMAGE", str(current))
    u = updater.check({"update_feed": feed.as_uri()}, kind="appimage", current="0.9.3")
    folder = updater.download(u, public_key_b64=pub)
    assert updater.install(folder, u, kind="appimage") == [str(current)]
    assert current.read_bytes() == b"#!new appimage" and current.stat().st_mode & 0o111


@linux_only
def test_deb_update_goes_through_the_root_helper(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    monkeypatch.setattr(updater.subprocess, "run", fake_run)
    u = updater.Update("0.9.4", "", "dictate_0.9.4_amd64.deb", "file:///x/")
    assert updater.install(tmp_path, u, kind="deb") == ["/usr/bin/dictate"]
    assert calls == [["pkexec", "/opt/dictate/dictate-update", str(tmp_path)]]
    monkeypatch.setattr(updater.subprocess, "run", lambda cmd, **kw: type(
        "R", (), {"returncode": 3, "stdout": "", "stderr": "signature check failed"})())
    with pytest.raises(updater.UpdateError, match="signature check failed"):
        updater.install(tmp_path, u, kind="deb")
