#!/usr/bin/env bash
# Builds Clipz's screen recorder for Linux: packaging/linux/recorder/build/clipz-capture.
#
# It is written in Blood (https://github.com/anomalyco/blood). A `blood` of the right version on the PATH is used,
# otherwise the compiler is downloaded into the cache. Blood needs Clang 16 or newer, and the recorder the development
# files of PipeWire, EGL and OpenGL.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/recorder"

# Version and checksum belong together.
VERSION=0.0.28
SHA256=6722f48ec0407017595c0539682077132385607710f1657e3766884a6483365b

blood=$(command -v blood || true)
if [ -z "$blood" ] || ! "$blood" --version 2>/dev/null | grep -qF "$VERSION"; then
    cache="${XDG_CACHE_HOME:-$HOME/.cache}/clipz-build/blood-$VERSION"
    if [ ! -x "$cache/blood" ]; then
        echo "==> Downloading the Blood compiler $VERSION"
        mkdir -p "$cache"
        archive="$cache/archive.tar.gz"
        curl -fsSL --retry 3 -o "$archive" \
            "https://github.com/anomalyco/blood/releases/download/v$VERSION/blood-$VERSION-linux-x86_64.tar.gz"
        echo "$SHA256  $archive" | sha256sum -c -
        tar -xzf "$archive" -C "$cache" --no-same-owner
        rm "$archive"
    fi
    blood="$cache/blood"
fi
mkdir -p build
"$blood" test
# Any 64-bit computer since 2009 can run this. The newer default would save nothing: the graphics card does the work.
BLOOD_CPU=x86-64-v2 "$blood" build --release -o build/clipz-capture
strip build/clipz-capture
# It starts, and finds its libraries: then it says what it doesn't know.
said=$(build/clipz-capture --nonsense 1 2>&1 || true)
if [ "$said" != "clipz-capture: --nonsense is not known" ]; then
    echo "The recorder doesn't start: $said" >&2
    exit 1
fi
