"""Phone access: the Dictate server runs inside the desktop app and Tailscale
Serve hands it to the phone.

    PC: 127.0.0.1:<port>  <-  tailscale serve --http=<port>  <-  phone over the tailnet
                              http://<this PC's MagicDNS name>:<port>

The server listens on 127.0.0.1 only, so neither the LAN nor the internet
sees it and no firewall rule is needed; Tailscale's own service forwards the
phone's requests. Each phone gets its own token, which goes into the setup
code (dictate://setup?server=…&token=…&name=…) the phone scans.

Second network mode, "builtin" (cfg["phone_net"]): instead of the system
Tailscale app, Dictate runs its own tailnet node (net_helper.py, the
dictate-net helper built on tsnet). The phone then gets a join code with
the network (control URL), optionally a key, the server and the token:

    PC: 127.0.0.1:<port>  <-  dictate-net (tsnet, user space)  <-  phone's own node
                              http://<node's MagicDNS name>:<port>

No Qt in here: the assistant (phone_dialog.py) calls these from worker
threads and shows the outcome.
"""
import os
import socket
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Callable, List, Optional
from urllib.parse import quote, urlencode

import core
import net_helper
import tailscale_util as ts

DEFAULT_PORT = 8000
PORT_TRIES = 20              # 8000 busy (another program) -> 8001 … 8020, before any phone used it
PHONE_KIND = "phone"
PC_KIND = "pc"               # another computer that uses this one (device_link.py on its side)
# The public download of the Android app (Play Store). While this is empty the
# assistant says "link follows".
DICTATE_APP_URL = "https://play.google.com/store/apps/details?id=com.brepper.dictate"
HEALTH_WAIT_S = 20.0         # Serve can need a few seconds before the name answers
NET_WAIT_S = 30.0            # built-in network: until running, a sign-in link, or an error
LOGIN_POLL_S = 4.0           # built-in network: a repeated check while the sign-in is open
MODE_SYSTEM, MODE_BUILTIN = "system", "builtin"
# The Dictate test network: sign-up without an account, coordination server in Germany
# (https://net.brepper.com). Offered as one choice next to a Tailscale account and an own
# server, never preselected, and shown with a notice that it is a free test service without
# any guarantee. cfg "net_dictate_url" points it elsewhere ("-" hides it).
DICTATE_NET_URL = "https://net.brepper.com"


def dictate_net_url(cfg) -> str:
    url = str(cfg.get("net_dictate_url") or DICTATE_NET_URL)
    return "" if url == "-" else url


def port_free(port: int) -> bool:
    """True when nothing listens on 127.0.0.1:port and we may bind it."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return False          # somebody answers
    except OSError:
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if core.IS_WINDOWS:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # Bind the way the server (uvicorn) does: a port whose last
            # connection still sits in TIME_WAIT after a stop is free for it.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def missing_packages() -> List[str]:
    """Packages the server needs that this installation lacks."""
    import importlib.util
    missing = [m for m in ("fastapi", "uvicorn") if importlib.util.find_spec(m) is None]
    if importlib.util.find_spec("python_multipart") is None and importlib.util.find_spec("multipart") is None:
        missing.append("python-multipart")
    return missing


def phone_url(dns_name: str, port: int) -> str:
    return f"http://{dns_name}:{port}"


def setup_code(server_url: str, token: str, name: str) -> str:
    """What the phone scans. Spaces become %20: the app reads "+" literally."""
    return "dictate://setup?" + urlencode({"server": server_url, "token": token, "name": name},
                                          quote_via=quote, safe="")


def node_hostname() -> str:
    """dictate-<this PC's name>, as a tailnet host name allows it."""
    import re
    name = re.sub(r"[^a-z0-9-]+", "-", socket.gethostname().lower()).strip("-")[:40] or "pc"
    return f"dictate-{name}"


def unique_name(taken, base: str) -> str:
    base = (base or "").strip() or "Handy"
    taken = set(taken)
    if base not in taken:
        return base
    n = 2
    while f"{base} {n}" in taken:
        n += 1
    return f"{base} {n}"


def health(url: str, timeout: float = 4.0) -> Optional[dict]:
    """/health of a Dictate server, or None. Proxies are skipped: a tailnet
    name means nothing to a company proxy."""
    import requests
    s = requests.Session()
    s.trust_env = False
    try:
        r = s.get(url.rstrip("/") + "/health", timeout=timeout)
        if r.status_code == 200:
            body = r.json()
            if isinstance(body, dict) and body.get("status") == "ok":
                return body
    except (requests.RequestException, ValueError):
        pass
    return None


class PhoneServer:
    """The Dictate server (server/app.py) on 127.0.0.1:port in a background
    thread of this process, sharing the desktop's recognizer and Gemma."""

    def __init__(self, cfg, store, port: int, instance: str):
        self.cfg, self.store, self.port, self.instance = cfg, store, port, instance
        self._server = None
        self._thread = None

    def start(self, timeout: float = 15.0) -> None:
        """Raises OSError when the port is taken, RuntimeError otherwise."""
        import uvicorn

        import local_stt
        from server.app import create_app
        from server.pool import shared_pool

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if core.IS_WINDOWS:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", self.port))
        except OSError:
            sock.close()
            raise
        threads = int(self.cfg.get("local_stt_num_threads", local_stt.DEFAULT_THREADS))
        pool = shared_pool(threads)         # the desktop's own recognizer first, loaded once
        app = create_app(self.cfg, self.store, pool, instance=self.instance)
        self._app = app
        config = uvicorn.Config(app, log_config=None, log_level="warning", access_log=False,
                                lifespan="off", timeout_graceful_shutdown=2)
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._run, args=(sock,), name="phone-server", daemon=True)
        self._thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._server.started:
                core.log.info("phone server on 127.0.0.1:%d", self.port)
                return
            if not self._thread.is_alive():
                break
            time.sleep(0.05)
        self.stop()
        raise RuntimeError("the server did not start")

    def _run(self, sock):
        try:
            self._server.run(sockets=[sock])
        except BaseException:          # SystemExit from uvicorn included: never take the app down
            core.log.exception("phone server stopped")
        finally:
            try:
                sock.close()
            except OSError:
                pass

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and self._server and self._server.started)

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(5)
        app, self._app = getattr(self, "_app", None), None
        if app is not None:
            app.state.shutdown()       # its worker threads
        self._server = self._thread = None


@dataclass
class Result:
    ok: bool
    code: str = ""        # what went wrong, for the GUI's sentence: tailscale, deps, model, port,
                          # server, enable, operator, stopped, serve, selfcheck;
                          # built-in network: helper, netsetup, netkey, login, net
    detail: str = ""      # the tool's own words, shown small
    url: str = ""         # enable / login: the page to open
    port: int = 0
    status: Optional[ts.Status] = None


class PhoneAccess:
    """Step 2 of the assistant and the automatic start: server up, Serve on,
    checked through the MagicDNS name. Thread-safe; call from workers."""

    def __init__(self, cfg, store=None):
        self.cfg = cfg
        self._store = store
        self.server: Optional[PhoneServer] = None
        self.url = ""
        self.pc_name = ""
        self.instance = uuid.uuid4().hex
        self._lock = threading.Lock()
        self.net: Optional[net_helper.NetHelper] = None
        self.net_state_dir = net_helper.STATE_DIR
        self._pc_key = ""            # built-in network: a key for this PC, used once

    # --- network mode -------------------------------------------------------------
    @property
    def mode(self) -> str:
        return MODE_BUILTIN if self.cfg.get("phone_net") == MODE_BUILTIN else MODE_SYSTEM

    @property
    def control_url(self) -> str:
        """Built-in network: "" = Tailscale, otherwise the Headscale address."""
        return str(self.cfg.get("net_control_url") or "")

    def net_configured(self) -> bool:
        """The built-in network knows where to go: a node exists, or a choice was made."""
        return net_helper.registered(self.net_state_dir) or bool(self.cfg.get("net_chosen"))

    def net_setup(self, control_url: str = "", pc_key: str = "", phone_key: str = "") -> None:
        """Choose the built-in network: Tailscale (control "") or a Headscale
        with a key for this PC and, optionally, one for the phone's code.
        Raises ValueError for an unusable address. Switching networks drops
        the old node."""
        control = net_helper.check_control(control_url)
        with self._lock:
            if control and not pc_key.strip() and (control != self.control_url
                                                   or not net_helper.registered(self.net_state_dir)):
                raise ValueError("a key for this PC is needed")
            if control != self.control_url or pc_key.strip() or not self.cfg.get("net_chosen"):
                self._stop_net()
                net_helper.forget(self.net_state_dir)
            self.cfg["phone_net"] = MODE_BUILTIN
            self.cfg["net_chosen"] = True
            self.cfg["net_control_url"] = control
            self.cfg["net_phone_key"] = phone_key.strip()
            self._pc_key = pc_key.strip()

    def net_register(self, register_url: str) -> None:
        """Join a Dictate network without an account ("variant 2"): the
        registration service creates an anonymous account and hands out a
        key for this PC and one for the phone. Raises ValueError for a bad
        address, net_helper.RegistrationError / OSError when the service
        refuses or cannot be reached."""
        reg = net_helper.register(register_url)
        self.net_setup(reg.control, reg.pc_key, reg.phone_key)
        self.cfg["net_register_url"] = net_helper.check_control(register_url)
        self.cfg["net_account"] = reg.account
        self.cfg["net_account_secret"] = reg.account_secret
        self.cfg["net_phone_key_expires"] = reg.phone_key_expires

    def refresh_phone_key(self, force: bool = False) -> bool:
        """A registered account: get a fresh single-use phone key when the
        current one has expired (or force, e.g. for a second phone)."""
        url, acct = self.cfg.get("net_register_url"), self.cfg.get("net_account")
        if not (url and acct):
            return False
        if not force and self.cfg.get("net_phone_key") and not net_helper.expired(
                str(self.cfg.get("net_phone_key_expires") or "")):
            return False
        key, expires = net_helper.new_phone_key(url, acct, str(self.cfg.get("net_account_secret") or ""))
        self.cfg["net_phone_key"], self.cfg["net_phone_key_expires"] = key, expires
        return True

    def net_forget(self) -> None:
        """Leave the built-in network: sign this PC out and delete its keys
        (and, for a registered account, the account on the server)."""
        with self._lock:
            net, self.net = self.net, None
            if net is not None and net.alive:
                net.logout()
            self._stop_server()
            net_helper.forget(self.net_state_dir)
            if self.cfg.get("net_account"):
                try:
                    net_helper.forget_account(self.cfg.get("net_register_url", ""), self.cfg["net_account"],
                                              str(self.cfg.get("net_account_secret") or ""))
                except Exception as e:          # the server may be gone; the keys here are deleted anyway
                    core.log.warning("could not delete the network account: %s", e)
                for k in ("net_register_url", "net_account", "net_account_secret", "net_phone_key_expires"):
                    self.cfg.pop(k, None)
            self.cfg["net_chosen"] = False
            self.cfg["net_phone_key"] = ""
            self.url = ""

    def net_snapshot(self) -> Optional[net_helper.NetState]:
        net = self.net
        return net.snapshot() if net is not None else None

    @property
    def store(self):
        if self._store is None:
            from server.tokens import TokenStore
            self._store = TokenStore()
        return self._store

    @property
    def on(self) -> bool:
        return bool(self.server and self.server.running and self.url)

    # --- step 2 ---------------------------------------------------------------
    def ensure(self, progress: Optional[Callable[[str], None]] = None) -> Result:
        with self._lock:
            return self._ensure(progress or (lambda m: None))

    def _ensure(self, progress) -> Result:
        if self.mode == MODE_BUILTIN:
            return self._ensure_builtin(progress)
        progress("tailscale")
        st = ts.status()
        if not st.ready:
            return Result(False, "tailscale", st.message, status=st)
        missing = missing_packages()
        if missing:
            return Result(False, "deps", ", ".join(missing), status=st)
        import local_stt
        if not local_stt.model_installed():
            return Result(False, "model", status=st)

        progress("server")
        serve = ts.serve_status()
        port = self._running_port() or self._pick_port(serve)
        if port is None:
            return Result(False, "port", str(self._preferred_port()), status=st)
        if self.server is None:
            server = PhoneServer(self.cfg, self.store, port, self.instance)
            try:
                server.start()
            except OSError as e:
                return Result(False, "port", f"{port}: {e}", port=port, status=st)
            except Exception as e:
                core.log.exception("phone server failed")
                return Result(False, "server", str(e), port=port, status=st)
            self.server = server

        progress("serve")
        if ts.serve_target(serve, port) != ts.local_target(port):
            r = ts.serve_http(port, port)
            if r.kind != "ok":
                code = {"enable": "enable", "operator": "operator", "stopped": "stopped"}.get(r.kind, "serve")
                return Result(False, code, r.message, url=r.url, port=port, status=st)

        progress("selfcheck")
        url = phone_url(st.dns_name, port)
        deadline = time.monotonic() + HEALTH_WAIT_S
        body = None
        while time.monotonic() < deadline:
            body = health(url)
            if body is not None:
                break
            time.sleep(1.0)
        if body is None:
            return Result(False, "selfcheck", url, port=port, status=st)
        if body.get("instance") != self.instance:
            # The name answers, but another program sits behind this port.
            return Result(False, "selfcheck", f"{url} answers, but not from this Dictate", port=port, status=st)
        self.url = url
        self.pc_name = st.host_name or socket.gethostname()
        core.log.info("phone access on: %s", url)
        return Result(True, port=port, status=st)

    def _ensure_builtin(self, progress) -> Result:
        """The built-in network: server up, dictate-net forwarding to it,
        checked through the node's own tailnet address."""
        progress("net")
        exe = net_helper.find_helper(self.cfg)
        if not exe:
            return Result(False, "helper", net_helper.HELPER_NAME)
        if not self.net_configured():
            return Result(False, "netsetup")
        missing = missing_packages()
        if missing:
            return Result(False, "deps", ", ".join(missing))
        import local_stt
        if not local_stt.model_installed():
            return Result(False, "model")

        progress("server")
        port = self._running_port() or self._pick_port(None)
        if port is None:
            return Result(False, "port", str(self._preferred_port()))
        if self.server is None:
            server = PhoneServer(self.cfg, self.store, port, self.instance)
            try:
                server.start()
            except OSError as e:
                return Result(False, "port", f"{port}: {e}", port=port)
            except Exception as e:
                core.log.exception("phone server failed")
                return Result(False, "server", str(e), port=port)
            self.server = server

        progress("connect")
        net = self.net
        if net is None or not net.alive or net.target_port != port:
            self._stop_net()
            if self.control_url and not self._pc_key and not net_helper.registered(self.net_state_dir):
                return Result(False, "netkey", port=port)
            # A registered (anonymous) account: a generic node name, so the
            # coordination server does not learn this PC's name.
            host = "dictate-pc" if self.cfg.get("net_account") else node_hostname()
            net = net_helper.NetHelper(exe, self.net_state_dir, host, self.control_url,
                                       listen_port=port, target_port=port, auth_key=self._pc_key,
                                       tls_port=net_helper.DEFAULT_TLS_PORT)
            self._pc_key = ""
            try:
                net.start()
            except OSError as e:
                return Result(False, "helper", str(e), port=port)
            self.net = net
        elif net.snapshot().state == "login":
            # Asked again while the person signs in: give the browser a moment.
            net.wait_for(lambda s: s.state != "login", LOGIN_POLL_S)
        st = net.wait_settled(NET_WAIT_S)
        if st.state == "login":
            return Result(False, "login", url=st.login_url, port=port)
        if st.state != "running":
            detail = st.error or st.state
            if net_helper.is_key_error(detail):
                self._stop_net()                     # it would retry the bad key forever
                net_helper.forget(self.net_state_dir)
                return Result(False, "netkey", detail, port=port)
            return Result(False, "net", detail, port=port)

        progress("selfcheck")
        body = net.selfcheck()
        if not body or not body.get("ok"):
            return Result(False, "selfcheck", (body or {}).get("message", "no answer"), port=port)
        if body.get("instance") != self.instance:
            return Result(False, "selfcheck", "answers, but not from this Dictate", port=port)
        self.url = phone_url(st.name, port)
        self.pc_name = st.host or socket.gethostname()
        core.log.info("phone access on (built-in network): %s", self.url)
        return Result(True, port=port)

    def _stop_net(self) -> None:
        net, self.net = self.net, None
        if net is not None:
            net.stop()

    def _stop_server(self) -> None:
        server, self.server = self.server, None
        if server is not None:
            server.stop()

    def _preferred_port(self) -> int:
        try:
            return int(self.cfg.get("phone_port") or DEFAULT_PORT)
        except (TypeError, ValueError):
            return DEFAULT_PORT

    def _running_port(self) -> Optional[int]:
        if self.server is not None and self.server.running:
            return self.server.port
        if self.server is not None:      # died: start over
            self.server.stop()
            self.server = None
        return None

    def phones_in_use(self) -> bool:
        """A device set up by the assistant has connected: its code holds the port."""
        return any(e.get("kind") in (PHONE_KIND, PC_KIND) and e.get("used") for e in self.store.entries())

    def _pick_port(self, serve) -> Optional[int]:
        preferred = self._preferred_port()
        candidates = [preferred]
        if not self.phones_in_use():
            candidates += [preferred + i for i in range(1, PORT_TRIES + 1)]
        for p in candidates:
            target = ts.serve_target(serve, p)
            if target is not None and target != ts.local_target(p):
                continue                 # the tailnet port serves something else; leave it alone
            if port_free(p):
                return p
        return None

    def stop(self, unmap: bool = False) -> None:
        """Server off; with unmap also the Serve mapping of our port. Waits
        only briefly for a running check, so quitting Dictate stays quick."""
        locked = self._lock.acquire(timeout=3)
        try:
            server, self.server = self.server, None
            self.url = ""
            self._stop_net()
            if server is not None:
                server.stop()
            if unmap and server is not None and self.mode == MODE_SYSTEM:
                ts.serve_off(server.port)
        finally:
            if locked:
                self._lock.release()

    # --- step 3: devices ----------------------------------------------------------
    def pending_device(self, kind: str = PHONE_KIND, base: str = "Handy"):
        """(name, token) of a code of this kind nobody used yet; made when there is none."""
        for e in sorted(self.store.entries(), key=lambda e: e.get("created", ""), reverse=True):
            if e.get("kind") == kind and not e.get("used"):
                return e.get("name", ""), e["token"]
        return self.new_device(kind, base)

    def new_device(self, kind: str = PHONE_KIND, base: str = "Handy"):
        name = unique_name(self.store.names(), base)
        return name, self.store.add(name, kind=kind)

    def pending_phone(self, base: str = "Handy"):
        return self.pending_device(PHONE_KIND, base)

    def new_phone(self, base: str = "Handy"):
        return self.new_device(PHONE_KIND, base)

    def rename(self, token: str, wanted: str) -> str:
        current = {e["token"]: e.get("name", "") for e in self.store.entries()}
        if wanted.strip() == current.get(token):
            return wanted.strip()
        taken = [n for t, n in current.items() if t != token]
        name = unique_name(taken, wanted)
        self.store.rename(token, name)
        return name

    def phones(self) -> List[dict]:
        """One entry per name (phones and computers): name, kind, used (latest), created, tokens."""
        out = {}
        for e in self.store.entries():
            n = e.get("name", "?")
            cur = out.setdefault(n, {"name": n, "kind": e.get("kind", ""), "used": None,
                                     "created": e.get("created", ""), "tokens": 0})
            cur["tokens"] += 1
            if e.get("used") and (cur["used"] is None or e["used"] > cur["used"]):
                cur["used"] = e["used"]
        return sorted(out.values(), key=lambda d: d["created"])

    def remove(self, name: str) -> int:
        return self.store.remove(name)

    def used(self, token: str) -> Optional[str]:
        return self.store.used(token)

    def code_for(self, token: str, fresh: bool = False) -> str:
        """The code a device scans. fresh: a new key even for the same device,
        for a code shown again: the key in the code shown before may be used
        already (a scan that joined the network but never reached this PC),
        and a used key keeps the phone from joining ("authkey used")."""
        if self.mode == MODE_BUILTIN:
            if self.cfg.get("net_account"):
                # A key joins one device: every device's code gets its own.
                try:
                    if self.refresh_phone_key(force=fresh or self.cfg.get("net_phone_key_for") != token):
                        self.cfg["net_phone_key_for"] = token
                except Exception as e:
                    core.log.warning("no fresh phone key: %s", e)
            snap = self.net_snapshot()
            # The helper's TLS port listens: the phone gets the https address and
            # pins this PC's certificate (end to end); otherwise plain http as before.
            server, tls = self.url, ""
            if self.url and snap and snap.tls_fingerprint and snap.name:
                server = f"https://{snap.name}:{snap.tls_port or net_helper.DEFAULT_TLS_PORT}"
                tls = snap.tls_fingerprint
            return net_helper.join_code(self.control_url, str(self.cfg.get("net_phone_key") or ""),
                                        server, token, self.pc_name or "PC",
                                        pin=snap.node_key if snap else "", tls=tls)
        return setup_code(self.url, token, self.pc_name or "PC")
