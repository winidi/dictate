#!/bin/bash
# Builds dictate_<version>_amd64.deb (and with --appimage also
# Dictate-<version>-x86_64.AppImage) from a Dictate working tree.
#
#   build-deb.sh SRC_DIR OUT_DIR [--appimage]
#
# Meant to run as root in a fresh ubuntu:22.04 container (glibc 2.35, so the
# package runs on Ubuntu 22.04+, Debian 12+, Mint 21+):
#
#   docker run --rm -v "$PWD:/src:ro" -v "$PWD/packaging/dist:/out" ubuntu:22.04 \
#       bash -c "sed 's/\r$//' /src/packaging/linux/build-deb.sh > /tmp/b.sh && bash /tmp/b.sh /src /out --appimage"
#
# SRC_DIR is only read: it is copied (CRLF turned into LF) to /tmp/dictate-build.
# The dictate-net helper is built from dictatenet/ (Go is downloaded for it)
# unless SRC_DIR/bin/dictate-net exists already.
# DICTATE_VERSION sets the version, otherwise packaging/build/dictate_version.txt
# or 0.0.0.
set -euo pipefail
SRC=${1:?source dir}
OUT=${2:?output dir}
APPIMAGE=${3:-}
WORK=/tmp/dictate-build
export DEBIAN_FRONTEND=noninteractive
SUDO=""; [ "$(id -u)" = 0 ] || SUDO=sudo

echo "== system packages"
$SUDO apt-get update -qq
# python3-dev: PyInstaller needs libpython3.10.so; gcc + headers: evdev has no wheel.
# The X/GL/audio libraries let PyInstaller resolve what Qt and PortAudio link to.
$SUDO apt-get install -y -qq --no-install-recommends \
    python3 python3-venv python3-dev gcc linux-libc-dev ca-certificates curl file \
    binutils dpkg-dev libportaudio2 libsndfile1 \
    libgl1 libegl1 libxkbcommon0 libxkbcommon-x11-0 libfontconfig1 libfreetype6 libdbus-1-3 libglib2.0-0 \
    libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-randr0 libxcb-render-util0 \
    libxcb-shape0 libxcb-xinerama0 libxcb-xkb1 libxcb-xfixes0 libx11-xcb1 libwayland-client0 \
    libwayland-cursor0 libwayland-egl1 >/dev/null

echo "== copy sources"
rm -rf "$WORK"; mkdir -p "$WORK"
tar -C "$SRC" --exclude=./.git --exclude=./.venv --exclude=./.build-venv --exclude=./.tools \
    --exclude=./packaging/dist --exclude=./packaging/build --exclude=__pycache__ --exclude=.pytest_cache \
    -cf - . | tar -C "$WORK" -xf -
# The Windows working copy has CRLF; scripts and desktop files must not.
find "$WORK" -type f \( -name '*.py' -o -name '*.sh' -o -name '*.txt' -o -name '*.spec' -o -name '*.desktop' \
    -o -name '*.policy' -o -name 'dictate-input-group' -o -name 'dictate-update' -o -name 'AppRun' \) -exec sed -i 's/\r$//' {} +
cd "$WORK"
mkdir -p packaging/build
VERSION=${DICTATE_VERSION:-}
if [ -z "$VERSION" ] && [ -f "$SRC/packaging/build/dictate_version.txt" ]; then
    VERSION=$(tr -d '\r\n' < "$SRC/packaging/build/dictate_version.txt")
fi
VERSION=${VERSION:-0.0.0}
printf '%s' "$VERSION" > packaging/build/dictate_version.txt
echo "   version $VERSION"

echo "== dictate-net helper"
# Built from the dictatenet module in this repository unless bin/ already has
# one that is newer than every source file (a stale one would ship old code).
# Go comes as the official tarball of the version go.mod asks for.
if [ -x bin/dictate-net ] && [ -d dictatenet ] && \
        [ -n "$(find dictatenet -name '*.go' -newer bin/dictate-net -print -quit)" ]; then
    echo "   bin/dictate-net is older than dictatenet/: rebuilding"
    rm -f bin/dictate-net
fi
if [ ! -x bin/dictate-net ] && [ -d dictatenet ]; then
    GOVER=$(awk '$1 == "go" {print $2; exit}' dictatenet/go.mod)
    curl -fsSL "https://go.dev/dl/go${GOVER}.linux-amd64.tar.gz" | tar -C /tmp -xzf -
    mkdir -p bin
    (cd dictatenet && CGO_ENABLED=0 GOFLAGS=-buildvcs=false /tmp/go/bin/go build -trimpath -ldflags='-s -w' \
        -o ../bin/dictate-net ./cmd/dictate-net)
fi
[ -x bin/dictate-net ] && echo "   $(du -h bin/dictate-net | cut -f1) bin/dictate-net"

echo "== python venv"
python3 -m venv /tmp/venv
/tmp/venv/bin/pip install -q --upgrade pip
/tmp/venv/bin/pip install -q -r requirements.txt -r server/requirements-server.txt pyinstaller

echo "== icons + bundle"
QT_QPA_PLATFORM=offscreen /tmp/venv/bin/python packaging/make_icons.py packaging/build
PYNPUT_BACKEND=dummy /tmp/venv/bin/python -m PyInstaller packaging/dictate.spec --noconfirm --log-level WARN \
    --distpath packaging/dist --workpath packaging/build/pyi
BUNDLE="$WORK/packaging/dist/dictate"
install -m 755 packaging/linux/dictate-input-group "$BUNDLE/dictate-input-group"
install -m 755 packaging/linux/dictate-update "$BUNDLE/dictate-update"

echo "== .deb"
PKG="$WORK/deb"
rm -rf "$PKG"
mkdir -p "$PKG/DEBIAN" "$PKG/opt" "$PKG/usr/bin" "$PKG/usr/share/applications" \
    "$PKG/usr/share/icons/hicolor/256x256/apps" "$PKG/usr/share/icons/hicolor/512x512/apps" \
    "$PKG/usr/share/polkit-1/actions" "$PKG/usr/share/doc/dictate"
cp -a "$BUNDLE" "$PKG/opt/dictate"
ln -s /opt/dictate/dictate "$PKG/usr/bin/dictate"
install -m 644 packaging/linux/dictate.desktop "$PKG/usr/share/applications/dictate.desktop"
install -m 644 packaging/build/dictate.png "$PKG/usr/share/icons/hicolor/256x256/apps/dictate.png"
install -m 644 packaging/build/dictate-512.png "$PKG/usr/share/icons/hicolor/512x512/apps/dictate.png"
install -m 644 packaging/linux/com.github.winidi.dictate.policy "$PKG/usr/share/polkit-1/actions/"
cat LICENSE-ADDITIONAL-TERMS LICENSE > "$PKG/usr/share/doc/dictate/copyright"
chmod 644 "$PKG/usr/share/doc/dictate/copyright"
install -m 644 THIRD_PARTY_LICENSES.md "$PKG/usr/share/doc/dictate/THIRD_PARTY_LICENSES.md"
find "$PKG/opt/dictate" -type d -exec chmod 755 {} +
find "$PKG/opt/dictate" -type f -exec chmod u+rw,go+r {} +
SIZE_KB=$(du -sk "$PKG" --exclude=DEBIAN | cut -f1)
cat > "$PKG/DEBIAN/control" <<EOF
Package: dictate
Version: $VERSION
Architecture: amd64
Maintainer: winidi <https://github.com/winidi/dictate>
Installed-Size: $SIZE_KB
Section: utils
Priority: optional
Homepage: https://github.com/winidi/dictate
Depends: libc6 (>= 2.35), libstdc++6, libportaudio2, libasound2 | libasound2t64, libglib2.0-0 | libglib2.0-0t64, libfontconfig1, libfreetype6, libx11-6, libx11-xcb1, libxcb1, libxcb-cursor0, libxkbcommon0, libxkbcommon-x11-0, libdbus-1-3, libegl1, libgl1, openssl
Recommends: xdotool, xclip, wtype, ydotool, libnotify-bin, pkexec | policykit-1
Description: Voice dictation to the keyboard, offline or through a server
 Hold a hotkey, speak, release: the text is typed where the cursor is.
 Works on X11 and Wayland. Speech recognition runs offline with the
 Parakeet model (German, downloaded on first use, about 640 MB) or through
 a Dictate server, Groq or OpenAI.
 .
 On Wayland the hotkey needs membership in group "input"; Dictate offers
 to set it up on its first start.
EOF
cat > "$PKG/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = configure ]; then
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q /usr/share/applications || true
    command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true
fi
exit 0
EOF
cat > "$PKG/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = remove ] || [ "$1" = purge ]; then
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q /usr/share/applications || true
    command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true
fi
exit 0
EOF
chmod 755 "$PKG/DEBIAN/postinst" "$PKG/DEBIAN/postrm"
mkdir -p "$OUT"
DEB="$OUT/dictate_${VERSION}_amd64.deb"
dpkg-deb --root-owner-group -Zxz --build "$PKG" "$DEB" >/dev/null
echo "   $DEB ($(du -h "$DEB" | cut -f1))"

if [ "$APPIMAGE" = "--appimage" ]; then
    echo "== AppImage"
    APPDIR="$WORK/AppDir"
    rm -rf "$APPDIR"; mkdir -p "$APPDIR/usr/share/icons/hicolor/256x256/apps"
    cp -a "$BUNDLE" "$APPDIR/dictate"
    cp packaging/linux/dictate.desktop "$APPDIR/dictate.desktop"
    cp packaging/build/dictate.png "$APPDIR/dictate.png"
    cp packaging/build/dictate.png "$APPDIR/usr/share/icons/hicolor/256x256/apps/dictate.png"
    cp packaging/build/dictate.png "$APPDIR/.DirIcon"
    cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/dictate/dictate" "$@"
EOF
    chmod 755 "$APPDIR/AppRun"
    TOOL=/tmp/appimagetool-x86_64.AppImage
    [ -x "$TOOL" ] || { curl -fsSL -o "$TOOL" \
        https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage && chmod 755 "$TOOL"; }
    IMG="$OUT/Dictate-${VERSION}-x86_64.AppImage"
    APPIMAGE_EXTRACT_AND_RUN=1 ARCH=x86_64 VERSION="$VERSION" "$TOOL" --no-appstream "$APPDIR" "$IMG" >/dev/null
    echo "   $IMG ($(du -h "$IMG" | cut -f1))"
fi
echo "== done"
