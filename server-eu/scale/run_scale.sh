#!/bin/bash
# Scale test against the separate compose project "dictate-eu-scale"
# (Headscale limited to 2 CPUs / 3.5 GB, like a 2 vCPU / 4 GB VPS).
# Writes results/scale-<time>.jsonl (one line per step), docker stats every
# 10 s, and stops the load if the PC's free RAM drops below 7 GB.
#   STEPS=100,500,1000,2000 ./run_scale.sh
set -u
cd "$(dirname "$0")/.."
mkdir -p results
ts=$(date +%Y%m%d-%H%M%S)
out=results/scale-$ts.jsonl
stats=results/dockerstats-$ts.log
CLIENT=${CLIENT:-../dictatenet/bin/eu/dictate-scale-v2.exe}

"$CLIENT" -control http://127.0.0.1:28080 -metrics http://127.0.0.1:29090/metrics \
  -derp-port 28080 -api-key-file secrets/scale_api_key \
  -steps "${STEPS:-100,500,1000,2000}" -probes "${PROBES:-15}" -settle "${SETTLE:-30s}" \
  -parallel "${PARALLEL:-16}" ${EXTRA:-} > "$out" 2> "results/scale-$ts.err" &
pid=$!
echo "client pid $pid -> $out"

while kill -0 $pid 2>/dev/null; do
  free=$(powershell -NoProfile -c "[math]::Round((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1MB,2)" | tr -d '\r' | tr ',' '.')
  line=$(docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}' dictate-eu-scale-headscale-1 2>/dev/null)
  echo "$(date +%H:%M:%S) free_ram_gb=$free $line" >> "$stats"
  if awk "BEGIN{exit !($free < 7.0)}"; then
    echo "free RAM $free GB < 7 GB: stopping the load" | tee -a "$stats"
    kill $pid
    break
  fi
  sleep 10
done
wait $pid 2>/dev/null
echo "done: $out"
cat "$out"
