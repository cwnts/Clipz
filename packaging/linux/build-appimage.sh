#!/usr/bin/env bash
# Builds dist/Clipz-<version>-linux-x86_64.AppImage.
#
# Runs in an AlmaLinux 9 container: PyQt6 needs glibc 2.34, and building on that version is what lets the result
# start on every distribution since 2022.
#   docker run --rm -v "$PWD:/src" -w /src almalinux:9 packaging/linux/build-appimage.sh
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

# The small program in front of the file system image. Address and checksum belong together.
RUNTIME=https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64
RUNTIME_SHA256=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d

echo "==> Installing build tools"
dnf -y -q install epel-release
dnf -y -q install python3.14 python3.14-devel binutils squashfs-tools xz findutils \
    glib2 dbus-libs fontconfig freetype libglvnd-glx libglvnd-egl pulseaudio-libs alsa-lib libwayland-client \
    libwayland-cursor libwayland-egl libxkbcommon libxkbcommon-x11 xcb-util-cursor xcb-util-image xcb-util-keysyms \
    xcb-util-renderutil xcb-util-wm libXext libXrandr libva libdrm \
    clang pipewire-devel libglvnd-devel
work=$(mktemp -d)
python3.14 -m venv "$work/venv"
python="$work/venv/bin/python"
"$python" -m pip install -q -r packaging/requirements.txt
version=$("$python" -c 'import clipz; print(clipz.__version__)')
appimage="dist/Clipz-${version}-linux-x86_64.AppImage"

echo "==> Building Clipz ${version}"
"$python" packaging/make_icons.py
"$python" -m PyInstaller --noconfirm --clean --distpath "$work/dist" --workpath "$work/build" packaging/clipz.spec

echo "==> Building the screen recorder"
packaging/linux/build-recorder.sh

echo "==> Putting the AppImage together"
appdir="$work/AppDir"
install -d "$appdir/usr/lib" "$appdir/usr/share/applications" "$appdir/usr/share/icons/hicolor/scalable/apps" \
    "$appdir/usr/share/icons/hicolor/256x256/apps" "$appdir/usr/share/licenses/clipz"
cp -a "$work/dist/Clipz" "$appdir/usr/lib/clipz"
"$python" packaging/fetch_ffmpeg.py "$appdir/usr/lib/clipz/ffmpeg"
mv "$appdir/usr/lib/clipz/ffmpeg/LICENSE.txt" "$appdir/usr/share/licenses/clipz/ffmpeg-LICENSE.txt"
install -m755 packaging/linux/recorder/build/clipz-capture "$appdir/usr/lib/clipz/clipz-capture"
install -m755 packaging/linux/clipz-hook "$appdir/usr/lib/clipz/clipz-hook"
install -m755 packaging/linux/AppRun "$appdir/AppRun"
sed 's|@BIN_DIR@/clipz-app|AppRun|; s|@BIN_DIR@/clipz |AppRun |' share/clipz.desktop > "$appdir/clipz.desktop"
cp "$appdir/clipz.desktop" "$appdir/usr/share/applications/clipz.desktop"
cp share/clipz.svg "$appdir/usr/share/icons/hicolor/scalable/apps/clipz.svg"
cp packaging/icons/clipz.png "$appdir/usr/share/icons/hicolor/256x256/apps/clipz.png"
cp packaging/icons/clipz.png "$appdir/clipz.png"
ln -s clipz.png "$appdir/.DirIcon"
cp LICENSE THIRD_PARTY_NOTICES.md clipz/ui/fonts/OFL.txt "$appdir/usr/share/licenses/clipz/"

curl -fsSL -o "$work/runtime" "$RUNTIME"
echo "$RUNTIME_SHA256  $work/runtime" | sha256sum -c -
mkdir -p dist
mksquashfs "$appdir" "$work/image" -quiet -no-progress -root-owned -noappend -comp zstd -Xcompression-level 19 -b 1M
cat "$work/runtime" "$work/image" > "$appimage"
chmod 755 "$appimage"
ls -lh "$appimage"
