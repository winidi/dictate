"""Load test against a running Dictate server: `python -m server loadtest`.

For each level N, N clients send their recordings at the same moment, each
`rounds` times back to back, while a probe asks /health every 0.2 s. Prints
latency (p50/p95/max), throughput, errors and what /health saw at its peak
(busy recognizers, queue, polish slots, server RAM).
"""
import json
import statistics
import threading
import time
from pathlib import Path
from typing import List, Optional

import requests


def _percentile(xs: List[float], q: float) -> float:
    if not xs:
        return float("nan")
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def _wav_seconds(data: bytes) -> float:
    import io
    import wave
    try:
        with wave.open(io.BytesIO(data), "rb") as wf:
            return wf.getnframes() / wf.getframerate()
    except Exception:
        return 0.0


class _Probe(threading.Thread):
    """Polls /health and keeps the worst latency and the peaks."""

    def __init__(self, url: str):
        super().__init__(daemon=True)
        self.url = url.rstrip("/") + "/health"
        self.stop = threading.Event()
        self.max_latency = 0.0
        self.failures = 0
        self.peak = {"busy": 0, "loaded": 0, "queue": 0, "inside": 0, "polish_busy": 0,
                     "polish_waiting": 0, "rss_mb": 0}
        self.total = 0
        self.last = {}

    def run(self):
        s = requests.Session()
        s.trust_env = False
        while not self.stop.is_set():
            t = time.monotonic()
            try:
                b = s.get(self.url, timeout=5).json()
                self.max_latency = max(self.max_latency, time.monotonic() - t)
                pool, q, ps = b.get("pool", {}), b.get("queue", {}), b.get("polish_slots", {})
                for k, v in (("busy", pool.get("busy")), ("loaded", pool.get("loaded")),
                             ("queue", q.get("length")), ("inside", q.get("inside")),
                             ("polish_busy", ps.get("busy")), ("polish_waiting", ps.get("waiting")),
                             ("rss_mb", b.get("rss_mb"))):
                    if isinstance(v, (int, float)):
                        self.peak[k] = max(self.peak[k], v)
                self.total = pool.get("total", self.total)
                self.last = b
            except Exception:
                self.failures += 1
                self.max_latency = max(self.max_latency, time.monotonic() - t)
            self.stop.wait(0.2)


def run_level(url: str, tokens: List[str], clips: List[bytes], clients: int, rounds: int, polish: bool,
              retry: bool, timeout: float) -> dict:
    endpoint = url.rstrip("/") + "/v1/audio/transcriptions"
    results = []            # (status, latency, polished, retried)
    lock = threading.Lock()
    barrier = threading.Barrier(clients)

    def client(i: int):
        s = requests.Session()
        s.trust_env = False
        s.headers["Authorization"] = f"Bearer {tokens[i % len(tokens)]}"
        barrier.wait()
        for r in range(rounds):
            clip = clips[(i + r) % len(clips)]
            t0 = time.monotonic()
            retried = False
            while True:
                try:
                    resp = s.post(endpoint, files={"file": ("a.wav", clip, "audio/wav")},
                                  data={"response_format": "json", "polish": "1" if polish else "0"},
                                  timeout=timeout)
                    status = resp.status_code
                    body = resp.json() if status == 200 else {}
                except requests.RequestException:
                    status, body, resp = 0, {}, None
                if status in (429, 503) and retry and not retried and resp is not None:
                    retried = True
                    time.sleep(float(resp.headers.get("Retry-After", "1")))
                    continue
                break
            with lock:
                results.append((status, time.monotonic() - t0, bool(body.get("polished")), retried,
                                body.get("polish_skipped", "")))

    probe = _Probe(url)
    probe.start()
    t0 = time.monotonic()
    threads = [threading.Thread(target=client, args=(i,)) for i in range(clients)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.monotonic() - t0
    probe.stop.set()
    probe.join()
    ok = [lat for st, lat, *_ in results if st == 200]
    return {
        "clients": clients, "requests": len(results), "ok": len(ok),
        "503": sum(1 for r in results if r[0] == 503), "429": sum(1 for r in results if r[0] == 429),
        "errors": sum(1 for r in results if r[0] not in (200, 429, 503)),
        "retried": sum(1 for r in results if r[3]),
        "polished": sum(1 for r in results if r[2]),
        "polish_skipped": sum(1 for r in results if r[4]),
        "p50": statistics.median(ok) if ok else float("nan"),
        "p95": _percentile(ok, 0.95), "max": max(ok) if ok else float("nan"),
        "wall": wall, "throughput": len(ok) / wall if wall else 0.0,
        "health_max_s": probe.max_latency, "health_failures": probe.failures,
        "peak": probe.peak, "total_recognizers": probe.total,
    }


def main(url: str, tokens: List[str], levels: List[int], wavs: List[Path], rounds: int = 2,
         polish_modes=(False,), retry: bool = False, timeout: float = 60.0,
         json_out: Optional[Path] = None) -> List[dict]:
    clips = [Path(w).read_bytes() for w in wavs]
    secs = statistics.mean(_wav_seconds(c) for c in clips)
    print(f"{url}: {len(clips)} clip(s), {secs:.1f} s of audio each on average, {rounds} request(s) per client, "
          f"{len(tokens)} token(s)"
          f"{', one retry after Retry-After' if retry else ''}")
    rows = []
    for polish in polish_modes:
        print(f"\npolish {'on' if polish else 'off'}")
        print(" par  reqs   ok  503  429  err   p50 s   p95 s   max s   req/s  audio-x  health-max  "
              "busy/total  queue  polished  slots  rss MB")
        for n in levels:
            r = run_level(url, tokens, clips, n, rounds, polish, retry, timeout)
            r["polish"] = polish
            rows.append(r)
            pk = r["peak"]
            print(f"{n:4d}  {r['requests']:4d} {r['ok']:4d} {r['503']:4d} {r['429']:4d} {r['errors']:4d}  "
                  f"{r['p50']:6.2f}  {r['p95']:6.2f}  {r['max']:6.2f}  {r['throughput']:6.2f}  "
                  f"{r['throughput'] * secs:6.1f}x  {r['health_max_s']:7.3f} s  "
                  f"{pk['busy']:4d}/{r['total_recognizers']:<4d}  {pk['queue']:5d}  "
                  f"{r['polished']:4d}/{r['ok']:<4d} {pk['polish_busy']:4d}  {pk['rss_mb']:6d}", flush=True)
            time.sleep(1.0)
    if json_out:
        Path(json_out).write_text(json.dumps(rows, indent=1))
    return rows
