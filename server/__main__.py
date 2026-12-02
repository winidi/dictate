"""Command line of the Dictate server.

    python -m server serve [--host auto|tailscale|0.0.0.0|IP] [--port 8000] [--threads 4,2]
                           [--queue N] [--per-token N] [--polish-slots N] [--min-free-mb N] [--preload N]
    python -m server token add <name>      print a new token for a person or device
    python -m server token list
    python -m server token remove <name>
    python -m server token set <name> vocabulary|notes <text>   per-person dictionary / notes
    python -m server download-model        fetch Parakeet without the GUI
    python -m server bench [wav]           RAM per recognizer, decode times, throughput of the plan
    python -m server loadtest --token T    concurrency test against a running server

The server reads the same config.json as the desktop app of the user it runs
as (~/.config/dictate on Linux). On your PC that means your vocabulary, your
written-text settings and your Gemma model serve the phone as well; on a VPS
the service user has its own, with polishing off.
"""
import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import core  # noqa: E402


def tailscale_ip():
    """This machine's Tailscale IPv4, or None."""
    if not shutil.which("tailscale"):
        return None
    try:
        out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5).stdout
        return out.strip().splitlines()[0] if out.strip() else None
    except (OSError, subprocess.SubprocessError):
        return None


def cmd_serve(args):
    import uvicorn

    import local_stt
    from server.app import create_app
    from server.pool import RecognizerPool
    from server.tokens import TokenStore

    cfg = core.load_config()
    if core.PROVIDERS.get(cfg.get("provider"), {}).get("is_local"):
        local_stt.select(cfg.get("model", ""))          # the local model this PC dictates with
    if not local_stt.model_installed():
        print("The Parakeet model is not installed; run: python -m server download-model", file=sys.stderr)
        sys.exit(1)
    tokens = TokenStore()
    if not len(tokens):
        print("No tokens yet; nobody could log in. Create one: python -m server token add <name>", file=sys.stderr)
    host = args.host
    if host == "tailscale":
        # A service at boot: Tailscale may still be coming up. Wait a while,
        # then fail so systemd restarts us; never fall back to a wider bind.
        for _ in range(60):
            host = tailscale_ip()
            if host:
                break
            time.sleep(1)
        else:
            print("No Tailscale address after 60 s; is tailscaled running and logged in?", file=sys.stderr)
            sys.exit(1)
    elif host == "auto":
        host = tailscale_ip() or "127.0.0.1"
        if host == "127.0.0.1":
            print("No Tailscale address found, listening on 127.0.0.1 only. Use --host 0.0.0.0 "
                  "to serve the LAN.", file=sys.stderr)
    from server.app import PER_TOKEN, default_queue
    from server.pool import available_ram_mb, logical_cpus, physical_cores, total_ram_mb

    sizes = [int(x) for x in args.threads.split(",")] if args.threads else None
    pool = RecognizerPool(sizes, min_free_mb=args.min_free_mb)
    pool.preload(max(1, args.preload))
    queue = args.queue if args.queue is not None else int(cfg.get("server_queue") or default_queue(pool.capacity))
    per_token = args.per_token or int(cfg.get("server_per_token") or PER_TOKEN)
    polish_on = bool(cfg.get("polish_enabled"))
    if polish_on:
        import polish
        # Several people at once: llama-server batches this many requests,
        # each slot with its own context.
        cfg["polish_parallel"] = args.polish_slots
        polish.get_server(cfg)      # bring llama-server up in the background
    core.log.info("dictate server on %s:%d, recognizers %s, queue %d, %d per token, polish %s", host, args.port,
                  pool.sizes, queue, per_token, f"on ({args.polish_slots} slots)" if polish_on else "off")
    print(f"{physical_cores()} cores / {logical_cpus()} threads, {total_ram_mb()} MB RAM ({available_ram_mb()} MB free) -> "
          f"recognizers {pool.sizes} (loaded now: {min(len(pool.sizes), max(1, args.preload))}, "
          f"the rest on demand), queue {queue}, {per_token} per token"
          + (f", polish {args.polish_slots} slots" if polish_on else ""))
    print(f"Dictate server listening on http://{host}:{args.port}")
    app = create_app(cfg, tokens, pool, queue=queue, per_token=per_token,
                     polish_slots=args.polish_slots if polish_on else None)
    uvicorn.run(app, host=host, port=args.port, log_level="warning")


def cmd_token(args):
    from server.tokens import TokenStore
    store = TokenStore()
    if args.action == "add":
        token = store.add(args.name)
        print(token)
    elif args.action == "list":
        from server.usage import TOTAL, Usage
        use = Usage().summary()
        for name, n in sorted(store.names().items()):
            u = use.get(name, {"dictations": 0, "seconds": 0, "words": 0})
            print(f"{name}  ({n} token{'s' if n != 1 else ''})  last 30 days: {u['dictations']} dictations, "
                  f"{u['seconds']:.0f} s of audio, {u['words']} words")
        if TOTAL in use:
            u = use[TOTAL]
            print(f"everybody (usage_per_person off)  last 30 days: {u['dictations']} dictations, "
                  f"{u['seconds']:.0f} s of audio, {u['words']} words")
        if not len(store):
            print("(no tokens)")
    elif args.action == "set":
        n = store.set_setting(args.name, args.key, args.value)
        print(f"set {args.key} on {n} token(s) of {args.name}")
    elif args.action == "remove":
        print(f"removed {store.remove(args.name)} token(s) of {args.name}")


def cmd_download(args):
    import local_stt
    if local_stt.model_installed():
        print("model already installed in", local_stt.MODEL_DIR)
        return
    local_stt.download_model(lambda m: print("\r" + m.ljust(78), end="", flush=True))
    print("\ninstalled in", local_stt.MODEL_DIR)


def cmd_bench(args):
    """What one recognizer costs in RAM, how fast one decode is per thread
    count, and how much audio the planned pool gets through with every
    instance busy: the numbers to look at on a new machine (server/README.md)."""
    import threading

    import local_stt
    from server.pool import (INSTANCE_MB, available_ram_mb, compute_threads, decode_audio, logical_cpus,
                             physical_cores, plan_workers, process_rss_mb, total_ram_mb)

    wav = Path(args.wav) if args.wav else Path(__file__).resolve().parent.parent / "windows-setup" / "testsatz.wav"
    audio = decode_audio(wav.read_bytes())
    secs = len(audio) / core.SAMPLE_RATE
    cores, ram = physical_cores(), total_ram_mb()
    print(f"{cores} physical cores ({logical_cpus()} logical), {ram} MB RAM, {available_ram_mb()} MB free")
    print(f"audio: {secs:.1f} s from {wav.name}")
    before = process_rss_mb()
    rec = local_stt.LocalRecognizer(min(4, cores))
    rec.wait_ready()
    rec.transcribe(audio)
    after = process_rss_mb()
    per_mb = INSTANCE_MB
    if before is not None and after is not None:
        print(f"one recognizer instance: +{after - before} MB resident "
              f"(the plan assumes {INSTANCE_MB} MB including a decode's working memory)")
        per_mb = max(INSTANCE_MB, after - before + 150)
    plan = plan_workers(compute_threads(), ram, per_mb)
    print(f"planned recognizers (threads each): {plan}")
    del rec
    for threads in sorted(set([1, 2, min(4, cores)])):
        rec = local_stt.LocalRecognizer(threads)
        rec.wait_ready()
        times = []
        for _ in range(3):
            t = time.monotonic(); text = rec.transcribe(audio); times.append(time.monotonic() - t)
        print(f"  {threads} thread(s): {min(times):.2f} s per decode ({secs / min(times):.0f}x real time)  "
              f"-> {text[:50]}")
        del rec
    if args.instances:
        plan = plan[:args.instances]
    free = available_ram_mb()
    if free is not None and free - len(plan) * per_mb < 1000:
        n = max(1, (free - 1000) // per_mb)
        print(f"  only {free} MB free: measuring the first {n} of {len(plan)} instances")
        plan = plan[:n]
    recs = [local_stt.LocalRecognizer(t) for t in plan]
    for r in recs:
        r.wait_ready()
    rounds, lat = 3, []

    def worker(r):
        for _ in range(rounds):
            t = time.monotonic(); r.transcribe(audio); lat.append(time.monotonic() - t)

    t0 = time.monotonic()
    ts = [threading.Thread(target=worker, args=(r,)) for r in recs]
    [x.start() for x in ts]; [x.join() for x in ts]
    wall = time.monotonic() - t0
    lat.sort()
    print(f"  all {len(recs)} instances busy: {len(lat) / wall:.1f} decodes/s "
          f"({len(lat) * secs / wall:.0f}x real time), one decode {lat[len(lat) // 2]:.2f} s "
          f"(max {lat[-1]:.2f} s); process RAM {process_rss_mb()} MB")


def cmd_loadtest(args):
    from server import loadtest
    levels = [int(x) for x in args.levels.split(",") if x.strip()]
    wavs = args.wav or [str(Path(__file__).resolve().parent.parent / "windows-setup" / "testsatz.wav")]
    modes = {"off": (False,), "on": (True,), "both": (False, True)}[args.polish]
    tokens = []
    for part in args.token.split(","):
        part = part.strip()
        if part.startswith("@"):            # a file with one token per line
            tokens += [t.strip() for t in Path(part[1:]).read_text().split() if t.strip()]
        elif part:
            tokens.append(part)
    loadtest.main(args.url, tokens, levels, [Path(w) for w in wavs], rounds=args.rounds,
                  polish_modes=modes, retry=args.retry, timeout=args.timeout,
                  json_out=Path(args.json) if args.json else None)


def main():
    p = argparse.ArgumentParser(prog="python -m server", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the server")
    s.add_argument("--host", default="auto", help="auto = this machine's Tailscale address, else 127.0.0.1 (default); "
                   "tailscale = wait for the Tailscale address, fail without one (for a service); or an IP")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--threads", default="", help="recognizer sizes, e.g. 4,2,2 (default: planned from cores and RAM)")
    s.add_argument("--queue", type=int, default=None,
                   help="requests that may wait beyond the recognizers; more get 503 (default: 4 per recognizer, min. 8)")
    s.add_argument("--per-token", type=int, default=0,
                   help="requests one token may have at once; more get 429 (default 2)")
    s.add_argument("--polish-slots", type=int, default=4,
                   help="written text: requests the language model works on at once (default 4)")
    s.add_argument("--min-free-mb", type=int, default=1000,
                   help="no further recognizer is loaded while less RAM than this would stay free (default 1000)")
    s.add_argument("--preload", type=int, default=1,
                   help="recognizers to load at start (default 1; the rest load when requests overlap)")
    s.set_defaults(fn=cmd_serve)
    t = sub.add_parser("token", help="manage tokens")
    t.add_argument("action", choices=["add", "list", "remove", "set"])
    t.add_argument("name", nargs="?", default="")
    t.add_argument("key", nargs="?", default="", help="for set: vocabulary or notes")
    t.add_argument("value", nargs="?", default="", help="for set: the text (empty removes it)")
    t.set_defaults(fn=cmd_token)
    d = sub.add_parser("download-model", help="fetch the Parakeet model")
    d.set_defaults(fn=cmd_download)
    b = sub.add_parser("bench", help="measure decode times on this machine")
    b.add_argument("wav", nargs="?", default="")
    b.add_argument("--instances", type=int, default=0,
                   help="measure the throughput with only the first N planned instances (default: all that fit)")
    b.set_defaults(fn=cmd_bench)
    lt = sub.add_parser("loadtest", help="concurrency test against a running server")
    lt.add_argument("--url", default="http://127.0.0.1:8000")
    lt.add_argument("--token", required=True,
                    help="token, several separated by commas, or @file with one per line; client i uses token i "
                         "(one token for all runs into the per-token limit)")
    lt.add_argument("--levels", default="1,4,8,16,32", help="parallel clients per step (default 1,4,8,16,32)")
    lt.add_argument("--rounds", type=int, default=2, help="requests per client, back to back (default 2)")
    lt.add_argument("--polish", choices=["off", "on", "both"], default="off")
    lt.add_argument("--retry", action="store_true", help="retry once after Retry-After, as the phone app does")
    lt.add_argument("--timeout", type=float, default=60.0)
    lt.add_argument("--json", default="", help="also write the results to this file")
    lt.add_argument("wav", nargs="*", help="recordings to send (default: windows-setup/testsatz.wav)")
    lt.set_defaults(fn=cmd_loadtest)
    args = p.parse_args()
    if args.cmd == "token" and args.action in ("add", "remove", "set") and not args.name:
        p.error("token add/remove/set needs a name")
    if args.cmd == "token" and args.action == "set" and args.key not in ("vocabulary", "notes"):
        p.error("token set needs: <name> vocabulary|notes <text>")
    core.setup_logging()
    args.fn(args)


if __name__ == "__main__":
    main()
