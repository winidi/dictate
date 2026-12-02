#!/bin/sh
# One-time setup after `docker compose up -d headscale`: create the API key
# that only dictate-register holds, then start dictate-register.
# The key is printed by Headscale once and stored in ./secrets (chmod 600).
set -eu
cd "$(dirname "$0")"
mkdir -p secrets
if [ ! -s secrets/headscale_api_key ]; then
  docker compose exec -T headscale headscale apikeys create --expiration 365d | tail -n 1 | tr -d '\r\n' > secrets/headscale_api_key
  chmod 600 secrets/headscale_api_key || true
fi
# dictate-register runs as 65532 and the file is mounted with its owner (Linux).
if [ "$(uname -s)" = Linux ] && [ "$(stat -c %u secrets/headscale_api_key)" != 65532 ]; then
  sudo chown 65532:65532 secrets/headscale_api_key && sudo chmod 400 secrets/headscale_api_key
fi
docker compose up -d dictate-register
echo "dictate-register started; health:"
sleep 2
curl -fsS "http://127.0.0.1:${REG_PORT:-18090}/healthz"
