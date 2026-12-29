#!/bin/bash
# Build dist/llama-panel_<version>_all.deb
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
LINUX_DIR="$ROOT/packaging/linux"
VERSION=$(python3 -c "import sys; sys.path.insert(0, '$ROOT'); import llama_panel; print(llama_panel.__version__)")
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
APP="$STAGE/llama-panel_${VERSION}_all"

install -d \
  "$APP/DEBIAN" \
  "$APP/usr/bin" \
  "$APP/usr/lib/llama-panel" \
  "$APP/usr/share/applications" \
  "$APP/usr/share/icons/hicolor/scalable/apps" \
  "$APP/usr/share/doc/llama-panel"

cp -r "$ROOT/llama_panel" "$APP/usr/lib/llama-panel/"
find "$APP/usr/lib/llama-panel" -name '__pycache__' -type d -prune -exec rm -rf {} +
find "$APP/usr/lib/llama-panel" -name '*.pyc' -delete

sed 's|__LIBDIR__|/usr/lib/llama-panel|g' "$LINUX_DIR/launcher.sh" > "$APP/usr/bin/llama-panel"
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
Architecture: all
Installed-Size: ${SIZE}
Homepage: https://github.com/exrun/llama-panel
Depends: python3 (>= 3.10), python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1
Recommends: git, cmake, ninja-build, glslc, libvulkan-dev
Maintainer: exrun <exrun@users.noreply.github.com>
Description: desktop manager for llama.cpp
 Manage llama.cpp repositories and builds, register runnable versions,
 scan model directories, keep run presets and supervise llama-server.
EOF
printf '\n' >> "$APP/DEBIAN/control"

mkdir -p "$ROOT/dist"
dpkg-deb --build --root-owner-group "$APP" "$ROOT/dist/llama-panel_${VERSION}_all.deb"
echo "Built: $ROOT/dist/llama-panel_${VERSION}_all.deb"
