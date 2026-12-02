"""Markdown table from a dictate-scale JSONL file (and the docker stats log next to it)."""
import json
import re
import sys
from pathlib import Path

f = Path(sys.argv[1])
rows = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
stats = f.with_name(f.name.replace("scale-", "dockerstats-").replace(".jsonl", ".log"))
peak_cpu = peak_mem = 0.0
if stats.exists():
    for line in stats.read_text(encoding="utf-8").splitlines():
        m = re.search(r"headscale-1 ([\d.]+)% ([\d.]+)(MiB|GiB)", line)
        if m:
            peak_cpu = max(peak_cpu, float(m.group(2 - 1)))
            mem = float(m.group(2)) * (1024 if m.group(3) == "GiB" else 1)
            peak_mem = max(peak_mem, mem)
print("| nodes | users | ramp s | join p50/p95 ms | update p50/p95/max ms | maps to other users per join | ramp CPU s | CPU s per join | idle CPU % | HS RSS MB | HS heap MB |")
print("|---|---|---|---|---|---|---|---|---|---|---|")
for r in rows:
    if r.get("event") != "step":
        continue
    print(f"| {r['nodes']} | {r['users']} | {r['ramp_s']:.0f} | {r['join_ms_p50']:.0f} / {r['join_ms_p95']:.0f} | "
          f"{r['update_ms_p50']:.0f} / {r['update_ms_p95']:.0f} / {r['update_ms_max']:.0f} | {r['fanout_maps_median']} | "
          f"{r['ramp_cpu_s']:.1f} | {r['probe_cpu_s_each']:.2f} | {r['idle_cpu_pct']:.1f} | {r['hs_rss_mb']:.0f} | {r['hs_heap_mb']:.0f} |")
if any("reconnect_ms_p50" in r for r in rows):
    print("\n| nodes | reconnect p50/max ms | maps to others: offline / online | CPU s per offline+online cycle |")
    print("|---|---|---|---|")
    for r in rows:
        if r.get("event") == "step" and "reconnect_ms_p50" in r:
            print(f"| {r['nodes']} | {r['reconnect_ms_p50']:.0f} / {r['reconnect_ms_max']:.0f} | "
                  f"{r['offline_fanout_median']} / {r['online_fanout_median']} | {r['cpu_s_per_offline_online_cycle']:.2f} |")
print(f"\npeak docker stats: CPU {peak_cpu:.0f}% (200% = both cores), memory {peak_mem:.0f} MiB")
