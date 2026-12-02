"""The built-in network: Dictate's own tailnet node, without the Tailscale app.

    phone (Dictate app with its own node)  ->  tailnet  ->  dictate-net (this PC)
                                                            -> 127.0.0.1:<port> (the Dictate server)

dictate-net is a small Go program (dictatenet/cmd/dictate-net, built on
Tailscale's tsnet library). It runs as the normal user, needs no admin
rights, installs nothing and opens no TCP port on the PC: it accepts
connections only inside the tailnet, on one port, and forwards them to the
Dictate server on 127.0.0.1. The same program works with Tailscale's own
network (sign in once in the browser) and with a self-hosted Headscale
(control URL plus a key).

It talks JSON lines: events on stdout, commands on stdin. The key goes in
through the environment, never on the command line (other users can read
command lines). Its state, including the node's private keys, lives in
DATA_DIR/net, private to this user.

No Qt in here; phone_link.py calls this from worker threads.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional
from urllib.parse import parse_qs, quote, urlencode, urlparse

import core

IS_WINDOWS = os.name == "nt"
HELPER_NAME = "dictate-net.exe" if IS_WINDOWS else "dictate-net"
STATE_DIR = core.DATA_DIR / "net"
TAILSCALE_CONTROL = "https://controlplane.tailscale.com"
# The tailnet port where dictate-net also accepts TLS with this PC's pinned
# certificate (--tls-port); the plain port stays for phones with older codes.
DEFAULT_TLS_PORT = 8443
_TLS_FP = re.compile(r"^sha256:[0-9a-f]{64}$")
_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0


def find_helper(cfg=None) -> Optional[str]:
    """Path of dictate-net: DICTATE_NET_BIN, the setting, or next to Dictate."""
    candidates = [os.environ.get("DICTATE_NET_BIN"), (cfg or {}).get("net_helper")]
    here = Path(__file__).resolve().parent
    candidates += [str(here / "bin" / HELPER_NAME), str(here / HELPER_NAME),
                   str(Path(sys.executable).resolve().parent / HELPER_NAME)]
    for c in candidates:
        if c and Path(c).is_file():
            return str(c)
    return shutil.which(HELPER_NAME)


def registered(state_dir: Path = STATE_DIR) -> bool:
    """A node was registered before: it starts without a key or sign-in."""
    return (Path(state_dir) / "tailscaled.state").is_file()


def is_key_error(message: str) -> bool:
    """The control server refused the key (wrong, used up, expired)."""
    low = (message or "").lower()
    if "unauthorized" in low:
        return True
    return "key" in low and any(w in low for w in ("invalid", "used", "expired", "parse", "not found"))


def forget(state_dir: Path = STATE_DIR) -> None:
    """Delete the node's state (its keys). Only while the helper is stopped."""
    shutil.rmtree(state_dir, ignore_errors=True)


# --- codes ------------------------------------------------------------------------

@dataclass
class JoinInfo:
    control: str = ""        # "" = Tailscale
    key: str = ""            # pre-auth key from the code
    server: str = ""
    token: str = ""
    name: str = ""
    pin: str = ""            # the PC's node key (nodekey:<hex>); the phone talks to no other
    tls: str = ""            # the PC's certificate (sha256:<hex>); the server is then https, end to end


def check_control(url: str) -> str:
    """The control URL as used, or raises ValueError. https only; plain http
    only for this machine (a Headscale on localhost or through adb reverse)."""
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    p = urlparse(url)
    if p.scheme == "https" and p.hostname:
        return url
    if p.scheme == "http" and p.hostname in ("127.0.0.1", "localhost", "::1"):
        return url
    raise ValueError("the network address must start with https://")


def parse_join(text: str) -> JoinInfo:
    """A join code (dictate://join?control=…&key=…) or a bare https address."""
    text = (text or "").strip()
    if text.lower().startswith("dictate://join"):
        q = parse_qs(urlparse(text.replace("dictate://", "http://", 1)).query)
        get = lambda k: (q.get(k) or [""])[0].strip()  # noqa: E731
        info = JoinInfo(control=check_control(get("control")), key=get("key"), server=get("server"),
                        token=get("token"), name=get("name"), pin=get("pin"), tls=get("tls").lower())
        if not info.control:
            raise ValueError("the code has no network address")
        return info
    if text.lower().startswith("dictate://"):
        raise ValueError("that is a setup code, not a join code")
    return JoinInfo(control=check_control(text))


def join_code(control: str, key: str, server_url: str, token: str, name: str, pin: str = "",
              tls: str = "") -> str:
    """What the phone scans in the built-in mode. The control URL tells the
    phone which network (Tailscale or a Headscale); without a key the phone
    signs in once in the browser. pin is this PC's WireGuard node key: the
    phone then refuses any peer with another key, so even the coordination
    server cannot put itself (or anyone) in place of this PC. tls is the
    fingerprint of this PC's certificate (sha256:<hex>, with an https
    server_url): the phone then speaks TLS to exactly that key, end to end,
    and never plain http to that host."""
    params = {"control": control or TAILSCALE_CONTROL}
    if key:
        params["key"] = key
    if pin:
        params["pin"] = pin
    if tls:
        params["tls"] = tls
    params.update({"server": server_url, "token": token, "name": name})
    return "dictate://join?" + urlencode(params, quote_via=quote, safe="")


# --- anonymous registration (dictate-register, "variant 2") ----------------------

@dataclass
class Registration:
    control: str
    account: str
    account_secret: str
    pc_key: str
    phone_key: str
    phone_key_expires: str = ""


def _post_json(url: str, body: Optional[dict], timeout: float) -> dict:
    import urllib.error
    import urllib.request
    data = json.dumps(body).encode() if body is not None else b""
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error", "")
        except ValueError:
            msg = ""
        raise RegistrationError(e.code, msg or e.reason) from None


class RegistrationError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status


def register(register_url: str, timeout: float = 20.0) -> Registration:
    """Ask the network's registration service for an anonymous account:
    no e-mail, no name. Returns the control URL and two single-use keys
    (this PC, one phone). https only (plain http only on this machine)."""
    base = check_control(register_url)
    if not base:
        raise ValueError("no registration address")
    d = _post_json(base + "/v1/register", None, timeout)
    reg = Registration(control=check_control(d.get("control_url", "")), account=d.get("account", ""),
                       account_secret=d.get("account_secret", ""), pc_key=d.get("pc_key", ""),
                       phone_key=d.get("phone_key", ""), phone_key_expires=d.get("phone_key_expires", ""))
    if not (reg.control and reg.account and reg.pc_key and reg.phone_key):
        raise RegistrationError(0, "incomplete answer")
    return reg


def new_phone_key(register_url: str, account: str, secret: str, timeout: float = 20.0):
    """(key, expires) for one more phone of this account."""
    d = _post_json(check_control(register_url) + "/v1/phone-key",
                   {"account": account, "account_secret": secret}, timeout)
    return d.get("phone_key", ""), d.get("expires", "")


def forget_account(register_url: str, account: str, secret: str, timeout: float = 20.0) -> None:
    """Delete the account and all its devices on the server."""
    _post_json(check_control(register_url) + "/v1/forget", {"account": account, "account_secret": secret}, timeout)


def expired(iso: str, margin_s: float = 120.0) -> bool:
    """An RFC 3339 time (from the server) is past, or less than margin_s away."""
    if not iso:
        return False
    from datetime import datetime, timezone
    try:
        t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return True
    return (t - datetime.now(timezone.utc)).total_seconds() < margin_s


# --- the helper process --------------------------------------------------------------

@dataclass
class NetState:
    state: str = "off"            # off, starting, login, running, error, stopped
    backend: str = ""             # tsnet's own state (NeedsLogin, Running, …)
    login_url: str = ""
    name: str = ""                # MagicDNS name of this PC's node
    host: str = ""
    ips: List[str] = field(default_factory=list)
    tailnet: str = ""
    error: str = ""
    tailscale_version: str = ""
    last_peer: str = ""           # the last tailnet node that connected
    selfcheck: Optional[dict] = None
    node_key: str = ""            # this PC's WireGuard public key (nodekey:<hex>), pinned by the phone
    tls_fingerprint: str = ""     # this PC's TLS certificate (sha256:<hex>) while the TLS port listens
    tls_port: int = 0
    local_port: int = 0           # client mode: the port on 127.0.0.1 that reaches the workstation
    dial_error: str = ""          # client mode: the last connection to the workstation that failed
    pin_refused: bool = False     # ... because the workstation's key or certificate did not match


class NetHelper:
    """One dictate-net process. Thread-safe; on_event(dict) is called from
    the reader thread for every event."""

    def __init__(self, exe, state_dir: Path, hostname: str, control_url: str, listen_port: int,
                 target_port: int, auth_key: str = "", on_event: Optional[Callable[[dict], None]] = None,
                 extra_args: Optional[List[str]] = None, tls_port: int = 0):
        self.cmd = list(exe) if isinstance(exe, (list, tuple)) else [exe]
        self.state_dir = Path(state_dir)
        self.hostname = hostname
        self.control_url = control_url
        self.listen_port = listen_port
        self.target_port = target_port
        self.tls_port = tls_port        # 0 = no TLS port (older helpers do not know --tls-port)
        self._auth_key = auth_key
        self.on_event = on_event
        self.extra_args = list(extra_args or [])
        self.st = NetState()
        self.proc: Optional[subprocess.Popen] = None
        self._cond = threading.Condition()
        self._write_lock = threading.Lock()

    def args(self) -> List[str]:
        a = self.cmd + ["--dir", str(self.state_dir), "--hostname", self.hostname,
                        "--listen-port", str(self.listen_port), "--target-port", str(self.target_port)]
        if self.tls_port:
            a += ["--tls-port", str(self.tls_port)]
        if self.control_url:
            a += ["--control-url", self.control_url]
        return a + self.extra_args

    def start(self) -> None:
        env = dict(os.environ)
        for k in ("TS_AUTHKEY", "TS_AUTH_KEY", "TS_CONTROL_URL", "DICTATE_NET_AUTHKEY"):
            env.pop(k, None)
        if self._auth_key:
            env["DICTATE_NET_AUTHKEY"] = self._auth_key
        self._auth_key = ""            # used once; the node keeps its identity in state_dir
        self.state_dir.parent.mkdir(parents=True, exist_ok=True)
        with self._cond:
            self.st = NetState(state="starting")
        self.proc = subprocess.Popen(self.args(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=env, creationflags=_NO_WINDOW,
                                     text=True, encoding="utf-8", errors="replace", bufsize=1)
        threading.Thread(target=self._read_events, name="dictate-net-events", daemon=True).start()
        threading.Thread(target=self._read_log, name="dictate-net-log", daemon=True).start()

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _read_log(self):
        for line in self.proc.stderr:
            core.log.debug("dictate-net: %s", line.rstrip())

    def _read_events(self):
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                core.log.debug("dictate-net said: %s", line[:200])
                continue
            self._apply(ev)
        self.proc.wait()
        with self._cond:
            if self.st.state not in ("error",):
                self.st.state = "stopped"
            self._cond.notify_all()
        if self.on_event:
            self.on_event({"event": "exited", "code": self.proc.returncode})

    def _apply(self, ev: dict):
        kind = ev.get("event")
        with self._cond:
            s = self.st
            if kind == "starting":
                s.tailscale_version = str(ev.get("tailscale") or "")
            elif kind == "state":
                s.backend = str(ev.get("state") or "")
                if s.backend == "NeedsMachineAuth":
                    s.state, s.error = "error", "machine-auth"
            elif kind == "login_url":
                s.login_url = str(ev.get("url") or "")
                if s.state != "running":
                    s.state = "login"
            elif kind == "running":
                s.state, s.login_url, s.error = "running", "", ""
                s.name = str(ev.get("name") or "")
                s.host = str(ev.get("host") or "")
                s.ips = [str(x) for x in ev.get("ips") or []]
                s.tailnet = str(ev.get("tailnet") or "")
                s.node_key = str(ev.get("node_key") or "")
                try:
                    s.local_port = int(ev.get("local_port") or 0)
                except (TypeError, ValueError):
                    s.local_port = 0
                if ev.get("tls_fingerprint"):
                    self._apply_tls(s, ev.get("tls_fingerprint"), ev.get("tls_port"))
            elif kind == "tls":
                self._apply_tls(s, ev.get("fingerprint"), ev.get("port"))
            elif kind == "error":
                s.error = str(ev.get("message") or "")
                if ev.get("fatal") or (s.state != "running" and is_key_error(s.error)):
                    s.state = "error"
            elif kind == "conn":
                s.last_peer = str(ev.get("peer") or ev.get("addr") or "")
            elif kind == "selfcheck":
                s.selfcheck = ev
            elif kind == "dial_error":
                s.dial_error = str(ev.get("message") or "")
                s.pin_refused = bool(ev.get("pin"))
            elif kind in ("stopped", "logged_out"):
                s.state = "stopped"
            self._cond.notify_all()
        if kind == "error":
            core.log.warning("dictate-net: %s", ev.get("message"))
        if self.on_event:
            try:
                self.on_event(ev)
            except Exception:
                core.log.exception("dictate-net event handler")

    @staticmethod
    def _apply_tls(s: NetState, fingerprint, port) -> None:
        """Only a well-formed fingerprint counts: the phone would refuse anything else."""
        fp = str(fingerprint or "").strip().lower()
        try:
            port = int(port or 0)
        except (TypeError, ValueError):
            port = 0
        if _TLS_FP.match(fp) and 0 < port < 65536:
            s.tls_fingerprint, s.tls_port = fp, port

    def wait_for(self, pred: Callable[[NetState], bool], timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        with self._cond:
            while not pred(self.st):
                left = deadline - time.monotonic()
                if left <= 0 or (self.proc is not None and self.proc.poll() is not None
                                 and self.st.state in ("stopped", "error")):
                    return pred(self.st)
                self._cond.wait(min(left, 0.5))
            return True

    def wait_settled(self, timeout: float = 30.0) -> NetState:
        """Until running, a login URL, or an error (or the time is up)."""
        self.wait_for(lambda s: s.state in ("running", "login", "error", "stopped"), timeout)
        return self.snapshot()

    def snapshot(self) -> NetState:
        with self._cond:
            s = self.st
            return NetState(**{**s.__dict__, "ips": list(s.ips)})

    def send(self, cmd: str) -> bool:
        if not self.alive:
            return False
        try:
            with self._write_lock:
                self.proc.stdin.write(json.dumps({"cmd": cmd}) + "\n")
                self.proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def selfcheck(self, timeout: float = 12.0) -> Optional[dict]:
        """GET /health through this node's own tailnet address."""
        with self._cond:
            self.st.selfcheck = None
        if not self.send("selfcheck"):
            return None
        self.wait_for(lambda s: s.selfcheck is not None, timeout)
        return self.snapshot().selfcheck

    def stop(self, timeout: float = 6.0) -> None:
        if self.proc is None:
            return
        if self.alive:
            self.send("quit")
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(2)

    def logout(self, timeout: float = 20.0) -> bool:
        """Remove this PC from the tailnet; the helper exits afterwards."""
        if not self.send("logout"):
            return False
        try:
            self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        return True


class ClientHelper(NetHelper):
    """dictate-net in client mode, on a PC that uses a workstation: a node in
    the workstation's network and a port on 127.0.0.1 that reaches exactly
    the workstation's Dictate server (pinned by node key, and by certificate
    when the code has one). Same events as the server mode, plus local_port
    in "running" and "dial_error"."""

    def __init__(self, exe, state_dir: Path, hostname: str, control_url: str, target: str,
                 local_port: int = 0, pin: str = "", tls: str = "", auth_key: str = "",
                 on_event: Optional[Callable[[dict], None]] = None, extra_args: Optional[List[str]] = None):
        super().__init__(exe, state_dir, hostname, control_url, listen_port=0, target_port=0,
                         auth_key=auth_key, on_event=on_event, extra_args=extra_args)
        self.target, self.local_port, self.pin, self.tls = target, local_port, pin, tls

    def args(self) -> List[str]:
        a = self.cmd + ["client", "--dir", str(self.state_dir), "--hostname", self.hostname,
                        "--target", self.target, "--local-port", str(self.local_port)]
        if self.control_url:
            a += ["--control-url", self.control_url]
        if self.pin:
            a += ["--pin", self.pin]
        if self.tls:
            a += ["--tls", self.tls]
        return a + self.extra_args
