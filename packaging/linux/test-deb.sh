#!/bin/bash
# Installs a built .deb into a fresh container and runs the selftest:
#
#   docker run --rm -v "$PWD/packaging/dist:/dist:ro" -v "$PWD/packaging/linux:/pkg:ro" -v "<parakeet model dir>:/model:ro" ubuntu:24.04 \
#       bash -c "sed 's/\r$//' /pkg/test-deb.sh > /tmp/t.sh && bash /tmp/t.sh /dist/dictate_<version>_amd64.deb"
#
# With /model mounted the 640 MB download is skipped. Exit code 0 = passed.
set -uo pipefail
DEB=${1:?deb file}
APPIMAGE=${2:-}
export DEBIAN_FRONTEND=noninteractive
fail=0
check() { if [ "$2" = 0 ]; then echo "  [OK]   $1"; else echo "  [FAIL] $1"; fail=1; fi; }

echo "== install $(basename "$DEB")"
apt-get update -qq
cp "$DEB" /tmp/dictate.deb
apt-get install -y -qq /tmp/dictate.deb xvfb xauth desktop-file-utils >/dev/null || { echo "apt install failed"; exit 1; }
dpkg -s dictate | grep -E '^(Version|Depends)'
test -x /usr/bin/dictate; check "/usr/bin/dictate" $?
test -f /usr/share/applications/dictate.desktop; check "desktop entry" $?
test -f /usr/share/icons/hicolor/256x256/apps/dictate.png; check "icon" $?
test -f /usr/share/polkit-1/actions/com.github.winidi.dictate.policy; check "polkit action" $?
test -x /opt/dictate/dictate-input-group; check "input-group helper" $?
desktop-file-validate /usr/share/applications/dictate.desktop; check "desktop entry valid" $?

useradd -m tester
if [ -d /model ]; then
    mkdir -p /home/tester/.local/share/dictate/models
    ln -s /model /home/tester/.local/share/dictate/models/parakeet-primeline-onnx
    chown -R tester /home/tester/.local
fi

echo "== selftest, Qt offscreen, no display"
su tester -c "dictate --selftest" ; check "selftest offscreen" $?

echo "== selftest under Xvfb with the xcb platform plugin (the one a desktop uses)"
su tester -c "xvfb-run -a env QT_QPA_PLATFORM=xcb dictate --selftest --no-download" | grep -E 'Qt starts|RESULT'
check "selftest xcb" "${PIPESTATUS[0]}"

echo "== dictate server --help"
su tester -c "dictate server --help" | head -3

if [ -n "$APPIMAGE" ]; then
    echo "== AppImage $(basename "$APPIMAGE") (extract-and-run, no FUSE in a container)"
    cp "$APPIMAGE" /tmp/dictate.AppImage; chmod 755 /tmp/dictate.AppImage
    su tester -c "cd /tmp && APPIMAGE_EXTRACT_AND_RUN=1 /tmp/dictate.AppImage --selftest --no-download" | grep -E 'Bundle|OK|FAIL|RESULT'
    check "AppImage selftest" "${PIPESTATUS[0]}"
fi

echo "== remove"
apt-get remove -y -qq dictate >/dev/null
test ! -e /opt/dictate && test ! -e /usr/bin/dictate && test ! -e /usr/share/applications/dictate.desktop
check "files removed" $?

[ "$fail" = 0 ] && echo "ALL CHECKS PASSED" || echo "SOME CHECKS FAILED"
exit $fail
