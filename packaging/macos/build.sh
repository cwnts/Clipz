#!/usr/bin/env bash
# Builds dist/Clipz-<version>-macos-<apple-silicon|intel>.dmg for the kind of Mac it runs on.
#
#   python3.14 -m venv .venv && .venv/bin/pip install -r packaging/requirements.txt
#   PYTHON=.venv/bin/python packaging/macos/build.sh
#
# Use a Python from python.org: Homebrew's only runs on the macOS version it was made for. The app is signed "ad hoc",
# which Apple Silicon insists on, but not by a registered developer. "Read me first.txt" explains what that means.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

python=${PYTHON:-python3}
machine=$(uname -m)
case "$machine" in
    arm64) kind=apple-silicon ;;
    *) kind=intel ;;
esac
version=$("$python" -c 'import clipz; print(clipz.__version__)')
app=dist/Clipz.app
dmg="dist/Clipz-${version}-macos-${kind}.dmg"

rm -rf "$app" "$dmg" build/ffmpeg build/dmg
"$python" packaging/make_icons.py
"$python" -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging/clipz.spec
oldest=$(plutil -extract LSMinimumSystemVersion raw "$app/Contents/Info.plist")
if [ "$(plutil -extract LSBackgroundOnly raw "$app/Contents/Info.plist")" != false ]; then
    echo "LSBackgroundOnly is set: the app would have no Dock icon and could never come to the front."
    exit 1
fi

echo "==> Adding ffmpeg and the capture helper"
"$python" packaging/fetch_ffmpeg.py build/ffmpeg
mkdir -p "$app/Contents/MacOS/bin"
cp build/ffmpeg/bin/ffmpeg build/ffmpeg/bin/ffprobe "$app/Contents/MacOS/bin/"
if [ -f packaging/macos/clipz-audio.swift ]; then
    swiftc -O -swift-version 5 -target "${machine}-apple-macos${oldest}" \
        -o "$app/Contents/MacOS/bin/clipz-audio" packaging/macos/clipz-audio.swift
fi
if [ -f build/ffmpeg/LICENSE.txt ]; then
    cp build/ffmpeg/LICENSE.txt "$app/Contents/Resources/ffmpeg-LICENSE.txt"
fi
cp LICENSE "$app/Contents/Resources/LICENSE.txt"
cp THIRD_PARTY_NOTICES.md clipz/ui/fonts/OFL.txt "$app/Contents/Resources/"

echo "==> Checking that everything runs on macOS ${oldest} and is made for ${machine}"
"$python" packaging/macos/check_binaries.py "$app" "$oldest" "$machine"

echo "==> Signing"
codesign --force --sign - "$app"/Contents/MacOS/bin/*
codesign --force --sign - "$app"
codesign --verify --deep --strict "$app"

echo "==> Packing ${dmg}"
mkdir -p build/dmg
cp -R "$app" build/dmg/
cp "packaging/macos/Read me first.txt" build/dmg/
ln -s /Applications build/dmg/Applications
for attempt in 1 2 3 4 5; do  # hdiutil now and then finds the disk "busy" on build machines
    if hdiutil create -volname "Clipz" -srcfolder build/dmg -fs HFS+ -format ULMO -ov -quiet "$dmg"; then
        break
    fi
    [ "$attempt" -lt 5 ] || exit 1
    sleep 5
done
hdiutil verify -quiet "$dmg"
ls -lh "$dmg"
