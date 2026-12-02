"""Another PC uses a workstation: the always-on PC with Dictate does the
work, this one only records and types.

The workstation's "Connect a device" makes a code for a computer, the same
kind the phone scans:

    dictate://setup?server=…&token=…&name=…      the workstation uses the Tailscale app:
                                                 this PC needs it too, same account, and
                                                 talks to the server address directly
    dictate://join?control=…&key=…&pin=…&tls=…&server=…&token=…&name=…
                                                 Dictate's built-in network: this PC
                                                 runs dictate-net in client mode, which
                                                 joins that network (with the key, or a
                                                 browser sign-in) and opens a port on
                                                 127.0.0.1 that reaches exactly the
                                                 workstation (its node key and
                                                 certificate pinned from the code)

Three switches decide what goes to the workstation; each is a preset of
settings this PC already has, so nothing else in Dictate needs to know:

    speech recognition   provider "dictate_server", the workstation's address, the token
    written text         polish source "external", <address>/llm/v1, the token as key
    bot                  bot address <address>/v1, the token as key

The workstation passes its model and its bot on (server/app.py); the bot's
own address and key never leave it.

No Qt in here: the dialogs call these from worker threads.
"""
import socket
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import parse_qs, urlparse

import core
import net_helper

STATE_DIR = core.DATA_DIR / "net-client"
WAIT_S = 45.0                 # joining the network: until running, a sign-in link or an error
KIND_DIRECT, KIND_NET = "direct", "net"
SWITCHES = ("stt", "polish", "bot")


class LinkError(Exception):
    """code: badcode, helper, login, net, pin, unreachable, token, old.
    url: the sign-in page for "login"."""

    def __init__(self, code: str, detail: str = "", url: str = ""):
        super().__init__(detail or code)
        self.code, self.detail, self.url = code, detail, url


@dataclass
class Code:
    kind: str                 # direct | net
    server: str               # the workstation's Dictate server, as the code names it
    token: str
    name: str = ""            # the workstation's name
    control: str = ""         # net: the network ("" never: Tailscale is its full address)
    key: str = ""             # net: a key to join with, used once
    pin: str = ""             # net: the workstation's node key
    tls: str = ""             # net: the workstation's certificate


@dataclass
class Offer:
    """What the workstation offers this PC."""
    who: str = ""             # the name this PC has there
    polish: bool = False
    bot: bool = False
    modes: list = field(default_factory=list)


def parse_code(text: str) -> Code:
    """A code from the workstation, or LinkError("badcode")."""
    text = (text or "").strip()
    low = text.lower()
    if low.startswith("dictate://setup"):
        q = parse_qs(urlparse(text.replace("dictate://", "http://", 1)).query)
        get = lambda k: (q.get(k) or [""])[0].strip()  # noqa: E731
        code = Code(KIND_DIRECT, get("server").rstrip("/"), get("token"), get("name"))
    elif low.startswith("dictate://join"):
        try:
            j = net_helper.parse_join(text)
        except ValueError as e:
            raise LinkError("badcode", str(e))
        code = Code(KIND_NET, j.server.rstrip("/"), j.token, j.name, j.control, j.key, j.pin, j.tls)
    else:
        raise LinkError("badcode", "not a Dictate code")
    p = urlparse(code.server)
    if p.scheme not in ("http", "https") or not p.hostname or not code.token:
        raise LinkError("badcode", "the code has no server or no token")
    return code


def target_of(server_url: str) -> str:
    """host:port of a server address, the port from the scheme when missing."""
    p = urlparse(server_url)
    return f"{p.hostname}:{p.port or (443 if p.scheme == 'https' else 80)}"


def presets(base: str, token: str, stt: bool, polish: bool, bot: bool, cfg=None) -> dict:
    """The settings that send each switched-on part to the workstation at
    base. A part switched off goes back to this PC's own setting when it
    pointed at the workstation before (cfg), and is left alone otherwise."""
    cfg = cfg or {}
    base = base.rstrip("/")
    old = (cfg.get("link") or {}).get("base", "")
    ours = lambda url: bool(old) and str(url or "").rstrip("/").startswith(old)  # noqa: E731
    out = {}
    if stt:
        out.update(provider="dictate_server", server_url=base, server_token=token)
    elif cfg.get("provider") == "dictate_server" and ours(cfg.get("server_url")):
        out.update(provider=core.FRESH_PROVIDER, server_url=core.DEFAULT_CONFIG["server_url"], server_token="")
    if polish:
        out.update(polish_enabled=True, polish_backend="external", polish_external_url=base + "/llm/v1",
                   polish_external_key=token, polish_external_model="")
    elif ours(cfg.get("polish_external_url")):
        out.update(polish_enabled=False, polish_backend="builtin", polish_external_url=core.DEFAULT_CONFIG[
            "polish_external_url"], polish_external_key="", polish_external_model="")
    if bot:
        out.update(bot_url=base + "/v1", bot_key=token, bot_model="")
    elif ours(cfg.get("bot_url")):
        out.update(bot_url="", bot_key="", bot_model="")
    return out


def unlink(cfg) -> dict:
    """Settings that stop using the workstation (everything back to this PC)."""
    out = presets("", "", False, False, False, cfg)
    out["link"] = None
    return out


def _session():
    import requests
    s = requests.Session()
    s.trust_env = False           # a tailnet name or 127.0.0.1 means nothing to a company proxy
    return s


def check(base: str, token: str, timeout: float = 8.0) -> Offer:
    """Ask the workstation at base who this PC is and what it offers."""
    import requests
    s = _session()
    auth = {"Authorization": f"Bearer {token}"}
    try:
        r = s.get(base.rstrip("/") + "/api/tokens", headers=auth, timeout=timeout)
    except requests.RequestException as e:
        raise LinkError("unreachable", str(e))
    if r.status_code == 401:
        raise LinkError("token", "the workstation does not know this code (removed?)")
    if r.status_code != 200:
        raise LinkError("unreachable", f"HTTP {r.status_code}")
    try:
        who = (r.json().get("tokens") or [{}])[0].get("name", "")
        m = s.get(base.rstrip("/") + "/api/modes", headers=auth, timeout=timeout).json()
    except (requests.RequestException, ValueError, AttributeError, IndexError) as e:
        raise LinkError("unreachable", str(e))
    if "bot" not in m:
        raise LinkError("old", "the workstation runs an older Dictate: update it first")
    return Offer(who=who, polish=bool(m.get("polish")), bot=bool(m.get("bot")),
                 modes=[x for x in m.get("modes") or [] if isinstance(x, dict)])


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Link:
    """This PC's way to the workstation. For a direct code the server
    address itself; for a network code a dictate-net client process that
    lives as long as Dictate runs. Thread-safe enough for one worker at a
    time; call from workers."""

    def __init__(self, cfg, state_dir=STATE_DIR):
        self.cfg = cfg
        self.state_dir = state_dir
        self.helper: Optional[net_helper.ClientHelper] = None
        self.base = ""

    def start(self, code: Code, local_port: int = 0) -> str:
        """Reach the workstation; returns the base address this PC uses
        (the server itself, or http://127.0.0.1:<port>). Raises LinkError."""
        self.stop()
        if code.kind == KIND_DIRECT:
            self.base = code.server
            return self.base
        exe = net_helper.find_helper(self.cfg)
        if not exe:
            raise LinkError("helper", net_helper.HELPER_NAME)
        port = local_port or free_port()
        helper = net_helper.ClientHelper(
            exe, self.state_dir, "dictate-client",     # no PC name for the coordination server
            "" if code.control == net_helper.TAILSCALE_CONTROL else code.control,
            target_of(code.server), local_port=port, pin=code.pin, tls=code.tls, auth_key=code.key)
        try:
            helper.start()
        except OSError as e:
            raise LinkError("helper", str(e))
        self.helper = helper
        st = helper.wait_settled(WAIT_S)
        if st.state == "login":
            raise LinkError("login", url=st.login_url)
        if st.state != "running":
            detail = st.error or st.state
            self.stop()
            raise LinkError("net", detail)
        self.base = f"http://127.0.0.1:{st.local_port or port}"
        return self.base

    def wait_login(self, timeout: float = WAIT_S) -> str:
        """After a sign-in in the browser: the base address, or LinkError."""
        if self.helper is None:
            raise LinkError("net", "not started")
        self.helper.wait_for(lambda s: s.state in ("running", "error", "stopped"), timeout)
        st = self.helper.snapshot()
        if st.state == "login":
            raise LinkError("login", url=st.login_url)
        if st.state != "running":
            raise LinkError("net", st.error or st.state)
        self.base = f"http://127.0.0.1:{st.local_port}"
        return self.base

    def check(self, token: str) -> Offer:
        try:
            return check(self.base, token)
        except LinkError as e:
            snap = self.helper.snapshot() if self.helper is not None else None
            if snap is not None and snap.pin_refused:
                raise LinkError("pin", snap.dial_error)
            raise e

    def stop(self) -> None:
        helper, self.helper = self.helper, None
        if helper is not None:
            helper.stop()

    def forget(self) -> None:
        """Leave the network for good (this PC's node is removed)."""
        helper, self.helper = self.helper, None
        if helper is not None and helper.alive:
            helper.logout()
        net_helper.forget(self.state_dir)


def saved_code(cfg) -> Optional[Code]:
    """The code this PC was linked with (without its one-time key)."""
    link = cfg.get("link") or {}
    if not link.get("server") or not link.get("token"):
        return None
    return Code(link.get("kind", KIND_DIRECT), link["server"], link["token"], link.get("name", ""),
                link.get("control", ""), "", link.get("pin", ""), link.get("tls", ""))


def remember(code: Code, base: str, local_port: int, switches: dict) -> dict:
    """cfg["link"]: everything to reach the workstation again after a restart."""
    return {"kind": code.kind, "server": code.server, "token": code.token, "name": code.name,
            "control": code.control, "pin": code.pin, "tls": code.tls, "base": base.rstrip("/"),
            "local_port": local_port, **{k: bool(switches.get(k)) for k in SWITCHES}}
