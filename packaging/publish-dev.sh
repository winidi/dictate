#!/bin/bash
# Builds a development .deb and publishes it into the local dev update feed
# packaging/dist/dev/ (see docs/updates.md):
#
#   packaging/publish-dev.sh
#
# The version is <base>+devN: base from the last v* tag (else 0.9.3), N one
# more than the previous dev build in latest.json (the first one is dev6).
# The .deb is built like the release workflow does it, in a fresh
# ubuntu:22.04 container (needs docker, takes a few minutes). Older dev .debs
# in the feed are removed. SHA256SUMS is signed with
# ~/.config/brepper/update-signing-key.pem, which never leaves that file.
# Point Dictate's update_feed at the URL printed at the end.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
FEED="$ROOT/packaging/dist/dev"
KEY="$HOME/.config/brepper/update-signing-key.pem"

[ -r "$KEY" ] || { echo "publish-dev: signing key $KEY not found" >&2; exit 1; }
command -v docker >/dev/null || { echo "publish-dev: docker is needed" >&2; exit 1; }
mkdir -p "$FEED"

TAG=$(git -C "$ROOT" describe --tags --abbrev=0 --match 'v*' 2>/dev/null || true)
BASE=${TAG#v}
BASE=${BASE:-0.9.3}
PREV=""
if [ -f "$FEED/latest.json" ]; then
    PREV=$(sed -n 's/.*"version": *"[^"]*+dev\([0-9][0-9]*\)".*/\1/p' "$FEED/latest.json" | head -n1)
fi
N=$(( ${PREV:-5} + 1 ))
VERSION="$BASE+dev$N"
DEB="dictate_${VERSION}_amd64.deb"
echo "== Dictate $VERSION"

# The container runs as root; hand the result back to the calling user.
BUILD=$(mktemp -d "$ROOT/packaging/dist/dev-build.XXXXXX")
trap 'rm -rf "$BUILD" 2>/dev/null || true' EXIT
docker run --rm -e DICTATE_VERSION="$VERSION" -v "$ROOT:/src:ro" -v "$BUILD:/out" ubuntu:22.04 \
    bash -c "sed 's/\r$//' /src/packaging/linux/build-deb.sh > /tmp/b.sh && bash /tmp/b.sh /src /out && chown $(id -u):$(id -g) /out/*"
[ -f "$BUILD/$DEB" ] || { echo "publish-dev: the build made no $DEB" >&2; exit 1; }

echo "== feed $FEED"
mv "$BUILD/$DEB" "$FEED/$DEB"
cd "$FEED"
sha256sum "$DEB" > SHA256SUMS.new
openssl pkeyutl -sign -inkey "$KEY" -rawin -in SHA256SUMS.new -out SHA256SUMS.sig.new
mv SHA256SUMS.new SHA256SUMS
mv SHA256SUMS.sig.new SHA256SUMS.sig
printf '{"version": "%s", "notes": "Development build of %s", "files": {"deb": "%s"}}\n' \
    "$VERSION" "$(date '+%Y-%m-%d %H:%M')" "$DEB" > latest.json.new
mv latest.json.new latest.json
find . -maxdepth 1 -name 'dictate_*_amd64.deb' ! -name "$DEB" -print -delete

# The feed must pass the same checks as the root helper does on install,
# against the public key built into it.
if [ "$(id -u)" != 0 ]; then
    DICTATE_UPDATE_VERIFY_ONLY=1 DICTATE_UPDATE_PUBKEY="" sh "$ROOT/packaging/linux/dictate-update" "$FEED"
fi
ls -l "$FEED"
echo "feed: file://$FEED/"
