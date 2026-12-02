"""The .deb update helper packaging/linux/dictate-update in its test mode
(DICTATE_UPDATE_VERIFY_ONLY=1, not root): it checks the signature, the file
name, the hash and the package name, and installs nothing."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parent.parent / "packaging" / "linux" / "dictate-update"
DEB = "dictate_0.9.9_amd64.deb"

pytestmark = [
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only"),
    pytest.mark.skipif(not (shutil.which("openssl") and shutil.which("sha256sum")),
                       reason="needs openssl and sha256sum"),
    pytest.mark.skipif(not shutil.which("dpkg-deb"), reason="needs dpkg-deb"),
    pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                       reason="as root the helper ignores its test mode"),
]


def _run(*args, **kw):
    return subprocess.run(list(args), check=True, capture_output=True, **kw)


def _keypair(folder: Path, name: str):
    priv, pub = folder / f"{name}.pem", folder / f"{name}.pub.pem"
    _run("openssl", "genpkey", "-algorithm", "ed25519", "-out", str(priv))
    _run("openssl", "pkey", "-in", str(priv), "-pubout", "-out", str(pub))
    return priv, pub


def _deb(target: Path, package="dictate"):
    root = target.parent / (target.name + ".root")
    (root / "DEBIAN").mkdir(parents=True)
    (root / "opt" / "dictate").mkdir(parents=True)
    (root / "opt" / "dictate" / "README").write_text("fake\n")
    (root / "DEBIAN" / "control").write_text(
        f"Package: {package}\nVersion: 0.9.9\nArchitecture: amd64\n"
        "Maintainer: test <test@example.invalid>\nDescription: test package\n")
    _run("dpkg-deb", "--root-owner-group", "--build", str(root), str(target))
    shutil.rmtree(root)


def _sha(path: Path) -> str:
    return _run("sha256sum", str(path), text=True).stdout.split()[0]


def _sign(feed: Path, priv: Path):
    _run("openssl", "pkeyutl", "-sign", "-inkey", str(priv), "-rawin",
         "-in", str(feed / "SHA256SUMS"), "-out", str(feed / "SHA256SUMS.sig"))


@pytest.fixture
def keys(tmp_path):
    k = tmp_path / "keys"
    k.mkdir()
    return {"good": _keypair(k, "good"), "other": _keypair(k, "other")}


def _feed(tmp_path, keys, package="dictate", listed=DEB):
    """A feed folder like the one the app hands the helper, plus an .exe line
    as in a release SHA256SUMS."""
    feed = tmp_path / "feed"
    feed.mkdir()
    deb = feed / listed
    deb.parent.mkdir(parents=True, exist_ok=True)
    _deb(deb, package)
    exe = feed / "Dictate-Setup-0.9.9.exe"
    exe.write_bytes(b"MZ not really\n")
    (feed / "SHA256SUMS").write_text(f"{_sha(exe)}  {exe.name}\n{_sha(deb)}  {listed}\n")
    _sign(feed, keys["good"][0])
    return feed


def _helper(feed, pubkey, verify_only="1"):
    env = {k: v for k, v in os.environ.items() if k != "PKEXEC_UID"}
    env["DICTATE_UPDATE_VERIFY_ONLY"] = verify_only
    env["DICTATE_UPDATE_PUBKEY"] = str(pubkey)
    return subprocess.run(["sh", str(HELPER), str(feed)], env=env, capture_output=True, text=True)


def test_good_feed_passes(tmp_path, keys):
    feed = _feed(tmp_path, keys)
    r = _helper(feed, keys["good"][1])
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == f"verified {DEB}"


def test_star_marker_in_sums_passes(tmp_path, keys):
    feed = _feed(tmp_path, keys)
    sums = feed / "SHA256SUMS"
    sums.write_text(sums.read_text().replace(f"  {DEB}", f" *{DEB}"))
    _sign(feed, keys["good"][0])
    r = _helper(feed, keys["good"][1])
    assert r.returncode == 0, r.stderr


def test_tampered_deb_fails(tmp_path, keys):
    feed = _feed(tmp_path, keys)
    with open(feed / DEB, "ab") as f:
        f.write(b"\0")
    r = _helper(feed, keys["good"][1])
    assert r.returncode == 5
    assert "does not match its hash" in r.stderr
    assert "verified" not in r.stdout


def test_tampered_sums_fails(tmp_path, keys):
    feed = _feed(tmp_path, keys)
    sums = feed / "SHA256SUMS"
    text = sums.read_text()
    sums.write_text(text.replace(text[0], "f" if text[0] != "f" else "0", 1))
    r = _helper(feed, keys["good"][1])
    assert r.returncode == 3
    assert "not signed" in r.stderr


def test_wrong_key_fails(tmp_path, keys):
    feed = _feed(tmp_path, keys)
    r = _helper(feed, keys["other"][1])
    assert r.returncode == 3


def test_built_in_key_rejects_a_test_signature(tmp_path, keys):
    feed = _feed(tmp_path, keys)
    env = {k: v for k, v in os.environ.items() if k not in ("PKEXEC_UID", "DICTATE_UPDATE_PUBKEY")}
    env["DICTATE_UPDATE_VERIFY_ONLY"] = "1"
    r = subprocess.run(["sh", str(HELPER), str(feed)], env=env, capture_output=True, text=True)
    assert r.returncode == 3


def test_wrong_package_name_fails(tmp_path, keys):
    feed = _feed(tmp_path, keys, package="evil")
    r = _helper(feed, keys["good"][1])
    assert r.returncode == 6
    assert "not dictate" in r.stderr


def test_name_with_slash_fails(tmp_path, keys):
    feed = _feed(tmp_path, keys, listed=f"sub/{DEB}")
    r = _helper(feed, keys["good"][1])
    assert r.returncode == 4
    assert "path" in r.stderr


def test_name_not_matching_fails(tmp_path, keys):
    feed = _feed(tmp_path, keys, listed="other_0.9.9_amd64.deb")
    r = _helper(feed, keys["good"][1])
    assert r.returncode == 4


def test_two_debs_fail(tmp_path, keys):
    feed = _feed(tmp_path, keys)
    sums = feed / "SHA256SUMS"
    extra = feed / "dictate_0.9.8_amd64.deb"
    shutil.copy(feed / DEB, extra)
    sums.write_text(sums.read_text() + f"{_sha(extra)}  {extra.name}\n")
    _sign(feed, keys["good"][0])
    r = _helper(feed, keys["good"][1])
    assert r.returncode == 4


def test_missing_signature_fails(tmp_path, keys):
    feed = _feed(tmp_path, keys)
    (feed / "SHA256SUMS.sig").unlink()
    r = _helper(feed, keys["good"][1])
    assert r.returncode == 2


def test_refuses_without_pkexec_or_test_mode(tmp_path, keys):
    feed = _feed(tmp_path, keys)
    r = _helper(feed, keys["good"][1], verify_only="")
    assert r.returncode == 1
    assert "pkexec" in r.stderr
