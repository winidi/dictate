"""Tailscale from Dictate's point of view: is it installed, logged in, ready,
and can it hand a local port to the phone ("tailscale serve").

Everything here runs the tailscale CLI with a timeout and never raises for
the usual failures; the results are small objects the GUI turns into plain
sentences. Nothing needs admin rights: "tailscale serve --http" as the normal
user puts the local server on the tailnet without a firewall rule. The phone
must use the MagicDNS name, because Serve in --http mode answers only to it
(by IP it says "404 page not found").
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional

IS_WINDOWS = os.name == "nt"
IS_MACOS = sys.platform == "darwin"

PLAY_STORE_URL = "https://play.google.com/store/apps/details?id=com.tailscale.ipn"
# The official "latest" link; it redirects to the current signed installer.
WINDOWS_INSTALLER_URL = "https://pkgs.tailscale.com/stable/tailscale-setup-latest.exe"
WINDOWS_SIGNER = "Tailscale Inc."
DOWNLOAD_PAGE_URL = "https://tailscale.com/download"
MACOS_DOWNLOAD_URL = "https://tailscale.com/download/mac"
DNS_ADMIN_URL = "https://login.tailscale.com/admin/dns"
# The official one-liner, plus the one-time operator setting, so that Dictate
# may change Tailscale settings (serve, login) without sudo afterwards.
LINUX_INSTALL_CMD = "curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale set --operator=$USER"
LINUX_OPERATOR_CMD = "sudo tailscale set --operator=$USER"

_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0     # CREATE_NO_WINDOW: no console flash under pythonw
_URL = re.compile(r"https://\S+")


def _windows_candidates():
    for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        base = os.environ.get(var)
        if base:
            yield Path(base) / "Tailscale" / "tailscale.exe"
    yield Path(r"C:\Program Files\Tailscale\tailscale.exe")


def find_cli() -> Optional[str]:
    """Path of the tailscale command line, or None when Tailscale is not installed."""
    found = shutil.which("tailscale")
    if found:
        return found
    if IS_WINDOWS:
        for p in _windows_candidates():
            if p.is_file():
                return str(p)
    if IS_MACOS:
        p = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
        if p.is_file():
            return str(p)
    return None


def windows_gui_exe() -> Optional[str]:
    """tailscale-ipn.exe, the tray app that shows Tailscale's own window."""
    cli = find_cli()
    if cli:
        p = Path(cli).with_name("tailscale-ipn.exe")
        if p.is_file():
            return str(p)
    return None


@dataclass
class Run:
    rc: Optional[int]          # None: did not finish (timeout) or could not start
    out: str = ""

    @property
    def ok(self):
        return self.rc == 0


def run(args: List[str], timeout: float = 10.0, cli: Optional[str] = None) -> Run:
    """tailscale <args>; stdout and stderr together."""
    cli = cli or find_cli()
    if not cli:
        return Run(None, "tailscale not found")
    try:
        p = subprocess.run([cli] + list(args), capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", creationflags=_NO_WINDOW,
                           stdin=subprocess.DEVNULL)
        return Run(p.returncode, (p.stdout or "") + (p.stderr or ""))
    except subprocess.TimeoutExpired as e:
        out = e.stdout or ""
        if isinstance(out, bytes):
            out = out.decode(errors="replace")
        return Run(None, out + "\n(timeout)")
    except OSError as e:
        return Run(None, str(e))


# --- status ------------------------------------------------------------------

@dataclass
class Status:
    installed: bool = False
    state: str = ""            # BackendState: Running, NeedsLogin, Stopped, Starting, NoState, NeedsMachineAuth;
                               # "NoDaemon" when the service does not answer, "Error" otherwise
    dns_name: str = ""         # this machine's MagicDNS name, without the trailing dot
    host_name: str = ""
    login_name: str = ""       # the account this machine is logged in with
    tailnet: str = ""
    magic_dns: bool = False
    auth_url: str = ""
    ips: List[str] = field(default_factory=list)
    message: str = ""          # the CLI's own words when something is off

    @property
    def running(self):
        return self.state == "Running"

    @property
    def ready(self):
        """Logged in, connected and with a MagicDNS name: the phone can find this PC."""
        return self.running and self.magic_dns and bool(self.dns_name)


def parse_status(data: dict) -> Status:
    """The interesting parts of `tailscale status --json`."""
    s = Status(installed=True, state=str(data.get("BackendState") or ""))
    me = data.get("Self") or {}
    s.dns_name = str(me.get("DNSName") or "").rstrip(".")
    s.host_name = str(me.get("HostName") or "")
    s.ips = list(data.get("TailscaleIPs") or me.get("TailscaleIPs") or [])
    s.auth_url = str(data.get("AuthURL") or "")
    users = data.get("User") or {}
    uid = me.get("UserID")
    user = users.get(str(uid)) or users.get(uid) or {}
    s.login_name = str(user.get("LoginName") or "")
    tn = data.get("CurrentTailnet") or {}
    s.tailnet = str(tn.get("Name") or "")
    if "MagicDNSEnabled" in tn:
        s.magic_dns = bool(tn.get("MagicDNSEnabled"))
    else:   # older clients: a suffix and a name mean MagicDNS works
        s.magic_dns = bool(data.get("MagicDNSSuffix")) and bool(s.dns_name)
    if not s.login_name and s.running:
        s.login_name = s.tailnet
    health = data.get("Health") or []
    if health:
        s.message = "; ".join(str(h) for h in health[:2])
    return s


def status(cli: Optional[str] = None, timeout: float = 8.0) -> Status:
    cli = cli or find_cli()
    if not cli:
        return Status(installed=False)
    r = run(["status", "--json"], timeout=timeout, cli=cli)
    text = r.out.strip()
    start = text.find("{")
    if start >= 0:
        try:
            return parse_status(json.loads(text[start:text.rfind("}") + 1]))
        except ValueError:
            pass
    low = text.lower()
    if "doesn't appear to be running" in low or "failed to connect" in low or "is not running" in low:
        return Status(installed=True, state="NoDaemon", message=text[:300])
    return Status(installed=True, state="Error", message=text[:300] or "no answer")


# --- serve -------------------------------------------------------------------

def serve_status(cli: Optional[str] = None) -> Optional[dict]:
    """`tailscale serve status --json`, {} when nothing is served, None when unknown."""
    r = run(["serve", "status", "--json"], timeout=8, cli=cli)
    if not r.ok:
        return None
    text = r.out.strip()
    if not text or text in ("{}", "null"):
        return {}
    try:
        start = text.find("{")
        return json.loads(text[start:text.rfind("}") + 1]) if start >= 0 else {}
    except ValueError:
        return None


def serve_target(serve: Optional[dict], port: int) -> Optional[str]:
    """What tailnet port `port` is served to: the proxy target of "/" (any
    host name), "" for something that is not a plain proxy, None for nothing."""
    if not serve:
        return None
    tcp = (serve.get("TCP") or {}).get(str(port))
    for host, web in (serve.get("Web") or {}).items():
        if host.rsplit(":", 1)[-1] == str(port):
            handler = ((web or {}).get("Handlers") or {}).get("/") or {}
            return str(handler.get("Proxy") or "")
    return "" if tcp else None


def local_target(port: int) -> str:
    return f"http://127.0.0.1:{port}"


@dataclass
class ServeResult:
    kind: str                # ok | enable (a URL to open in the browser) | operator (Linux) | stopped | error
    url: str = ""
    message: str = ""


def classify_serve_output(text: str, finished: bool, rc: Optional[int]) -> Optional[ServeResult]:
    """What the output of `tailscale serve --bg` means so far; None while it is
    still unclear (the command has not finished and shows nothing known)."""
    low = text.lower()
    if "access denied" in low or "--operator" in low or "permission denied" in low:
        return ServeResult("operator", message=text.strip()[:400])
    if "not enabled" in low or "to enable" in low:
        m = _URL.search(text)
        if m:
            return ServeResult("enable", url=m.group(0).rstrip(".,)"), message=text.strip()[:400])
    if "tailscale is stopped" in low or "logged out" in low or "needslogin" in low:
        return ServeResult("stopped", message=text.strip()[:400])
    if finished:
        if rc == 0:
            return ServeResult("ok", message=text.strip()[:400])
        return ServeResult("error", message=text.strip()[:400] or f"exit code {rc}")
    return None


def _watch(args, cli, timeout, decide):
    """Run tailscale with args, feed its growing output to decide(text,
    finished, rc) until that returns something or the time is up. A process
    still running at that point is ended. Returns (result, text)."""
    try:
        p = subprocess.Popen([cli] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                             creationflags=_NO_WINDOW)
    except OSError as e:
        return ServeResult("error", message=str(e)), str(e)
    chunks = []

    def reader():
        for line in p.stdout:
            chunks.append(line)

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    deadline = time.monotonic() + timeout
    result = None
    while time.monotonic() < deadline:
        rc = p.poll()
        if rc is not None:
            t.join(2)
            result = decide("".join(chunks), True, rc)
            break
        result = decide("".join(chunks), False, None)
        if result is not None:
            break
        time.sleep(0.1)
    if p.poll() is None:
        try:
            p.kill()
        except OSError:
            pass
    return result, "".join(chunks)


def serve_http(port: int, local_port: int, cli: Optional[str] = None, timeout: float = 25.0) -> ServeResult:
    """Make http://<this machine's MagicDNS name>:<port> lead to 127.0.0.1:<local_port>."""
    cli = cli or find_cli()
    if not cli:
        return ServeResult("error", message="tailscale not found")
    result, text = _watch(["serve", "--bg", f"--http={port}", local_target(local_port)], cli, timeout,
                          classify_serve_output)
    return result or ServeResult("error", message=(text.strip() or "no answer") + " (timeout)")


def serve_off(port: int, cli: Optional[str] = None) -> Run:
    """Remove the mapping of this one port (never the others)."""
    return run(["serve", f"--http={port}", "off"], timeout=15, cli=cli)


# --- login -------------------------------------------------------------------

def find_auth_url(text: str) -> str:
    for m in _URL.finditer(text):
        url = m.group(0).rstrip(".,)")
        if "login.tailscale.com" in url or "/a/" in url:
            return url
    return ""


class LoginProcess:
    """`tailscale login` (or `up`) in the background: it prints the URL to
    open and ends once the person signed in in the browser."""

    def __init__(self, args=("login",), cli: Optional[str] = None, on_url: Optional[Callable[[str], None]] = None):
        self.cli = cli or find_cli()
        self.args = list(args)
        self.on_url = on_url
        self.url = ""
        self.output = ""
        self.rc = None
        self.proc = None
        self.done = threading.Event()

    def start(self, max_seconds: float = 600.0):
        threading.Thread(target=self._run, args=(max_seconds,), daemon=True).start()
        return self

    def _run(self, max_seconds):
        try:
            self.proc = subprocess.Popen([self.cli] + self.args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                                         creationflags=_NO_WINDOW)
        except OSError as e:
            self.output, self.rc = str(e), -1
            self.done.set()
            return
        killer = threading.Timer(max_seconds, self.stop)
        killer.daemon = True
        killer.start()
        for line in self.proc.stdout:
            self.output += line
            if not self.url:
                url = find_auth_url(self.output)
                if url:
                    self.url = url
                    if self.on_url:
                        self.on_url(url)
        self.rc = self.proc.wait()
        killer.cancel()
        self.done.set()

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.kill()
            except OSError:
                pass


def needs_all_flags(text: str) -> bool:
    """`tailscale up` refuses when earlier settings would be reset silently."""
    return "non-default flags" in text.lower() or "requires mentioning all" in text.lower()


# --- install (Windows) ---------------------------------------------------------

def download_windows_installer(progress: Optional[Callable[[int, int], None]] = None,
                               dest_dir: Optional[Path] = None, timeout: float = 30.0) -> Path:
    """The official installer into a fresh temporary folder. Raises on failure."""
    import requests
    dest_dir = Path(dest_dir or tempfile.mkdtemp(prefix="dictate-tailscale-"))
    dest_dir.mkdir(parents=True, exist_ok=True)
    with requests.get(WINDOWS_INSTALLER_URL, stream=True, timeout=timeout, allow_redirects=True) as r:
        r.raise_for_status()
        name = Path(r.url.split("?")[0]).name
        if not re.fullmatch(r"tailscale-setup-[\w.\-]+\.exe", name):
            name = "tailscale-setup.exe"
        total = int(r.headers.get("content-length") or 0)
        path = dest_dir / name
        done = 0
        with open(path, "wb") as f:
            for chunk in r.iter_content(256 * 1024):
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    return path


def windows_signature(path: Path, timeout: float = 30.0):
    """(valid, signer subject) of an .exe, from Windows' own Authenticode check."""
    lit = str(path).replace("'", "''")
    cmd = (f"$s = Get-AuthenticodeSignature -LiteralPath '{lit}'; "
           "Write-Output ($s.Status.ToString() + '|' + $s.SignerCertificate.Subject)")
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                           capture_output=True, text=True, timeout=timeout, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    status_, _, subject = (p.stdout or "").strip().partition("|")
    return status_ == "Valid" and WINDOWS_SIGNER in subject, subject


def launch_installer(path: Path) -> None:
    """Start the installer the way a double click does (Windows asks once for permission)."""
    os.startfile(str(path))   # noqa: S606 - only after the signature check


def launch_windows_app() -> bool:
    exe = windows_gui_exe()
    if not exe:
        return False
    try:
        subprocess.Popen([exe], creationflags=_NO_WINDOW, close_fds=True)
        return True
    except OSError:
        return False
