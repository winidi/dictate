"""Stands in for the dictate-net helper in tests: the same JSON lines on
stdout and commands on stdin, no network. FAKE_NET_MODE picks the story:

    running   starts, runs, answers selfcheck with the real /health of the target
    login     shows a sign-in URL; runs once the file FAKE_NET_LOGIN_DONE exists
    badkey    the control server refuses the key, again and again

It notes its arguments and whether a key arrived in FAKE_NET_RECORD (JSON).
With --tls-port it reports a certificate fingerprint like the real helper;
FAKE_NET_TLS=off stands for a helper whose TLS port did not come up, =bad
for a malformed fingerprint.
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.request


def say(**ev):
    sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir")
    ap.add_argument("--hostname")
    ap.add_argument("--listen-port", type=int)
    ap.add_argument("--target-port", type=int)
    ap.add_argument("--control-url", default="")
    ap.add_argument("--tls-port", type=int, default=0)
    a = ap.parse_args()
    key = os.environ.get("DICTATE_NET_AUTHKEY", "")
    record = os.environ.get("FAKE_NET_RECORD")
    if record:
        with open(record, "w", encoding="utf-8") as f:
            json.dump({"argv": sys.argv[1:], "key": key, "control": a.control_url}, f)
    mode = os.environ.get("FAKE_NET_MODE", "running")
    name = f"{a.hostname}.tail-test.ts.net"
    say(event="starting", version="fake", tailscale="v0.0.0")
    say(event="state", state="NeedsLogin")

    tls_mode = os.environ.get("FAKE_NET_TLS", "on")
    fingerprint = "sha256:" + "cd" * 32 if tls_mode != "bad" else "sha256:1234"

    def run():
        os.makedirs(a.dir, exist_ok=True)
        open(os.path.join(a.dir, "tailscaled.state"), "w").write("{}")
        say(event="state", state="Running")
        tls = {}
        if a.tls_port and tls_mode != "off":
            say(event="tls", fingerprint=fingerprint, port=a.tls_port, created=True)
            tls = {"tls_port": a.tls_port, "tls_fingerprint": fingerprint}
        say(event="running", name=name, host=a.hostname, ips=["100.64.0.9"], tailnet="test", port=a.listen_port,
            node_key="nodekey:" + "ab" * 32, **tls)

    stop = threading.Event()
    if mode == "running":
        run()
    elif mode == "login":
        say(event="login_url", url="https://login.tailscale.com/a/abc123")

        def wait_login():
            flag = os.environ.get("FAKE_NET_LOGIN_DONE", "")
            while not stop.is_set():
                if flag and os.path.exists(flag):
                    run()
                    return
                time.sleep(0.1)
        threading.Thread(target=wait_login, daemon=True).start()
    elif mode == "badkey":
        def refuse():
            while not stop.is_set():
                say(event="error", message="invalid pre auth key", fatal=False)
                time.sleep(0.3)
        threading.Thread(target=refuse, daemon=True).start()

    for line in sys.stdin:
        cmd = json.loads(line).get("cmd") if line.strip().startswith("{") else line.strip()
        if cmd == "quit":
            break
        if cmd == "logout":
            say(event="logged_out")
            break
        if cmd == "selfcheck":
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{a.target_port}/health", timeout=5) as r:
                    body = json.loads(r.read())
                say(event="selfcheck", ok=True, status=200, instance=body.get("instance"))
            except Exception as e:
                say(event="selfcheck", ok=False, message=str(e))
    stop.set()
    say(event="stopped")


main()
