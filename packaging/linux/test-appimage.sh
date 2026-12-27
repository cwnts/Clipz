#!/bin/sh
# Start the AppImage on a bare system, in a throwaway container:  test-appimage.sh <file>
# Installs only what every desktop has anyway, then opens the window on a virtual X screen.
set -eu
image=$1
if command -v apt-get >/dev/null; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends xvfb xauth libx11-6 libx11-xcb1 libxcb1 libgl1 libegl1 \
        libfontconfig1 libfreetype6 libwayland-client0 libasound2 fonts-dejavu-core >/dev/null
else
    dnf -y -q install xorg-x11-server-Xvfb xorg-x11-xauth libX11 libX11-xcb libxcb libglvnd-glx libglvnd-egl \
        fontconfig freetype libwayland-client alsa-lib dejavu-sans-fonts >/dev/null
fi
. /etc/os-release
echo "$PRETTY_NAME, $(ldd --version 2>&1 | head -n 1)"
export APPIMAGE_EXTRACT_AND_RUN=1  # containers have no FUSE
export XDG_CONFIG_HOME=/tmp/box/config XDG_DATA_HOME=/tmp/box/data XDG_CACHE_HOME=/tmp/box/cache XDG_RUNTIME_DIR=/tmp/box/run
mkdir -p "$XDG_RUNTIME_DIR" && chmod 700 "$XDG_RUNTIME_DIR"
"$image" --version
"$image" doctor
mkdir -p "$XDG_CONFIG_HOME/clipz" && printf '[general]\nautostart_replay = false\n' > "$XDG_CONFIG_HOME/clipz/config.toml"
xvfb-run -a -s "-screen 0 1440x900x24" timeout 150 "$image" --smoke-test /tmp/pictures
ls -l /tmp/pictures
[ "$(ls /tmp/pictures | wc -l)" -ge 3 ]
