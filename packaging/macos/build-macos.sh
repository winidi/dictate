#!/bin/bash
# Builds "Brepper Dictate.app" and Dictate-<version>.dmg on a Mac.  UNTESTED: written
# without a Mac at hand; the CI job (.github/workflows/release.yml) is its
# first real run.
#
#   packaging/macos/build-macos.sh [version]
#
# Needs Python 3.12 (python3.12 on PATH, or PYTHON=/path/to/python3).
# Optional signing and notarization (both skipped when unset):
#   MACOS_SIGN_IDENTITY   "Developer ID Application: Name (TEAMID)" in the keychain
#   MACOS_NOTARY_PROFILE  a profile stored with `xcrun notarytool store-credentials`
# Output: "packaging/dist/Brepper Dictate.app" and packaging/dist/Dictate-<version>.dmg
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
VERSION=${1:-${DICTATE_VERSION:-0.0.0}}
PYTHON=${PYTHON:-python3.12}
BUILD=packaging/build
DIST=packaging/dist
mkdir -p "$BUILD" "$DIST"
printf '%s' "$VERSION" > "$BUILD/dictate_version.txt"

echo "== venv"
VENV="$ROOT/.build-venv"
[ -x "$VENV/bin/python" ] || "$PYTHON" -m venv "$VENV"
"$VENV/bin/pip" install -q --upgrade pip
"$VENV/bin/pip" install -q -r requirements.txt -r server/requirements-server.txt pyinstaller

echo "== icons + bundle"
QT_QPA_PLATFORM=offscreen "$VENV/bin/python" packaging/make_icons.py "$BUILD"
rm -rf "$DIST/Brepper Dictate.app" "$DIST/Dictate"
"$VENV/bin/python" -m PyInstaller packaging/dictate.spec --noconfirm --log-level WARN \
    --distpath "$DIST" --workpath "$BUILD/pyi"
APP="$DIST/Brepper Dictate.app"

if [ -n "${MACOS_SIGN_IDENTITY:-}" ]; then
    echo "== codesign"
    # Hardened runtime is required for notarization; the entitlements keep
    # the microphone and the Python runtime working under it.
    codesign --deep --force --timestamp --options runtime \
        --entitlements packaging/macos/entitlements.plist \
        --sign "$MACOS_SIGN_IDENTITY" "$APP"
    codesign --verify --deep --strict --verbose=2 "$APP"
fi

echo "== dmg"
STAGE="$BUILD/dmg"
rm -rf "$STAGE"; mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
DMG="$DIST/Dictate-$VERSION.dmg"
rm -f "$DMG"
hdiutil create -volname "Brepper Dictate" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null

if [ -n "${MACOS_SIGN_IDENTITY:-}" ]; then
    codesign --force --timestamp --sign "$MACOS_SIGN_IDENTITY" "$DMG"
fi
if [ -n "${MACOS_SIGN_IDENTITY:-}" ] && [ -n "${MACOS_NOTARY_PROFILE:-}" ]; then
    echo "== notarize"
    xcrun notarytool submit "$DMG" --keychain-profile "$MACOS_NOTARY_PROFILE" --wait
    xcrun stapler staple "$DMG"
fi
echo "$DMG ($(du -h "$DMG" | cut -f1))"
