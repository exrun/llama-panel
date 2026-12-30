#!/bin/bash
# Build dist/llama-panel_<version>_amd64.deb from the PyInstaller bundle (dist/llama-panel).
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
LINUX_DIR="$ROOT/packaging/linux"
VERSION=$(python3 -c "import sys; sys.path.insert(0, '$ROOT'); import llama_panel; print(llama_panel.__version__)")
BUNDLE="$ROOT/dist/llama-panel"
if [ ! -x "$BUNDLE/llama-panel" ]; then
  echo "error: PyInstaller bundle not found at $BUNDLE. Run 'make bundle' first." >&2
  exit 1
fi

STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
APP="$STAGE/llama-panel_${VERSION}_amd64"

install -d \
  "$APP/DEBIAN" \
  "$APP/usr/bin" \
  "$APP/usr/lib/llama-panel" \
  "$APP/usr/share/applications" \
  "$APP/usr/share/icons/hicolor/scalable/apps" \
  "$APP/usr/share/doc/llama-panel"

cp -a "$BUNDLE/." "$APP/usr/lib/llama-panel/"
cat > "$APP/usr/bin/llama-panel" <<'EOF'
#!/bin/sh
exec /usr/lib/llama-panel/llama-panel "$@"
EOF
chmod 0755 "$APP/usr/bin/llama-panel"
install -m 0644 "$LINUX_DIR/llama-panel.desktop" "$APP/usr/share/applications/llama-panel.desktop"
install -m 0644 "$LINUX_DIR/llama-panel.svg" "$APP/usr/share/icons/hicolor/scalable/apps/llama-panel.svg"
[ -f "$ROOT/README.md" ] && install -m 0644 "$ROOT/README.md" "$APP/usr/share/doc/llama-panel/README.md"
[ -f "$ROOT/README.zh-CN.md" ] && install -m 0644 "$ROOT/README.zh-CN.md" "$APP/usr/share/doc/llama-panel/README.zh-CN.md"

SIZE=$(du -sk "$APP/usr" | cut -f1)
cat > "$APP/DEBIAN/control" <<EOF
Package: llama-panel
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: amd64
Installed-Size: ${SIZE}
Homepage: https://github.com/exrun/llama-panel
Depends: libc6 (>= 2.35), libfontconfig1, libfreetype6, libgl1, libegl1, libxkbcommon0, libxkbcommon-x11-0, libxcb-cursor0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-randr0, libxcb-render-util0, libxcb-shape0, libxcb-xfixes0, libxcb-xinerama0, libxcb-xkb1, libdbus-1-3, libx11-6, libxext6, libxi6
Recommends: git, cmake, ninja-build, glslc, libvulkan-dev
Maintainer: exrun <exrun@users.noreply.github.com>
Description: desktop manager for llama.cpp
 Manage llama.cpp repositories and builds, register runnable versions,
 scan model directories, keep run presets and supervise llama-server.
EOF
printf '\n' >> "$APP/DEBIAN/control"

mkdir -p "$ROOT/dist"
dpkg-deb --build --root-owner-group "$APP" "$ROOT/dist/llama-panel_${VERSION}_amd64.deb"
echo "Built: $ROOT/dist/llama-panel_${VERSION}_amd64.deb"
