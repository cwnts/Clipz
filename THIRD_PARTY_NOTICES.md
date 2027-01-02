# Third-party notices

Clipz itself is MIT licensed, see `LICENSE`. It is built on the work of others, listed here with their licences.

| Download | Contains |
| --- | --- |
| Source, Arch package | Clipz and its fonts. Everything else comes from your distribution. |
| Windows installer and zip | Clipz, its fonts, Python, Qt, PyQt6, FFmpeg |
| macOS disk images | Clipz, its fonts, Python, Qt, PyQt6, FFmpeg |
| Linux AppImage | Clipz, its fonts, Python, Qt, PyQt6, FFmpeg, the AppImage runtime |

## Fonts (every download)

`Clipz Sans` (Regular, Medium, Bold) and `Clipz Title` (Heavy) are subset, renamed builds of Fira Sans and Fira Sans
Compressed 4.301. Digitized data copyright 2012-2018, The Mozilla Foundation and Telefonica S.A., bBox Type GmbH and
Carrois Corporate GbR, with Reserved Font Name "Fira". The originals and these builds are licensed under the SIL Open
Font License 1.1; the text is in `OFL.txt`, next to the fonts in `clipz/ui/fonts`. Changes: glyphs reduced to Latin,
Greek and Cyrillic, hinting removed, fonts renamed as the licence requires.

## Qt and PyQt6 (Windows, macOS, AppImage)

The desktop app uses Qt 6 (https://www.qt.io, LGPL v3 and GPL) through PyQt6
(https://www.riverbankcomputing.com/software/pyqt/, GPL v3). Because these downloads include PyQt6, **each of them as a
whole is distributed under the GPL v3**. The complete source of the Clipz parts is at https://github.com/cwnts/Clipz,
with one tag per release. The sources of PyQt6 are on https://pypi.org/project/PyQt6/#files and those of Qt on
https://download.qt.io. The Qt libraries are separate files that you can replace with your own build.

Qt Multimedia brings its own copy of the FFmpeg libraries for playback, built without GPL parts (LGPL v2.1 or later).

## FFmpeg (Windows, macOS, AppImage)

The `ffmpeg` and `ffprobe` programs are GPL v3 builds of FFmpeg (https://ffmpeg.org). Clipz runs them as separate
programs and doesn't link against them. Their licence text is included next to them.

- Windows and Linux: build `autobuild-2026-11-30-12-45` (FFmpeg n9.1) of https://github.com/BtbN/FFmpeg-Builds
- macOS: `v8.1.3-2` of https://github.com/jellyfin/jellyfin-ffmpeg

Both projects publish the build scripts and exact sources under those tags. `packaging/fetch_ffmpeg.py` holds the
addresses and checksums of the files that were used.

## Python (Windows, macOS, AppImage)

The Python runtime (https://www.python.org) is included under the Python Software Foundation License. The programs are
put together with PyInstaller (https://pyinstaller.org), whose start-up code is GPL v2 with an exception that allows it
in programs under any licence.

## AppImage runtime (AppImage)

The first part of the AppImage is the runtime from https://github.com/AppImage/type2-runtime (MIT), which contains
squashfuse (BSD), libfuse (LGPL v2.1), zstd (BSD), zlib (zlib licence) and musl (MIT). The AppImage also carries the small X11, Wayland and
sound libraries that Qt needs, taken unmodified from AlmaLinux 9; their sources are at
https://repo.almalinux.org/vault/.

## Blood

Clipz's screen recorder for Linux is written in Blood and contains parts of its standard library and runtime:
https://github.com/anomalyco/blood (copyright (c) 2026 Anomaly, under the MIT License, whose text is below).

## Reading Rainbow Six Siege's match replays

`clipz/games_live/siege.py` finds the kills of a round in the replay file that the game saves. How such a file is built
was worked out by two projects, and the reader follows them:

- r6-dissect (https://github.com/redraskal/r6-dissect, and its fork https://github.com/prestonwillis10/r6-dissect),
  Copyright (c) 2022 Benjamin Ryan
- r6-rec-reverse (https://github.com/SorrowXXX/r6-rec-reverse), Copyright (c) 2026 SorrowXXX and contributors

Both are under the MIT License:

> Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
> documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
> rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit
> persons to whom the Software is furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
> Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
> WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
> COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
> OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

## Used, but not included

- gpu-screen-recorder (https://git.dec05eba.com/gpu-screen-recorder, GPL v3) can record the screen on Linux
  instead of Clipz's own recorder. Clipz runs it as a separate program.
- LayerShellQt (https://invent.kde.org/plasma/layer-shell-qt, LGPL v2.1 or later) puts the in-game overlay above
  fullscreen games on Wayland. The Arch package depends on it and loads it when the overlay opens.

Clipz is not affiliated with Valve, Riot Games, Ubisoft, Psyonix, Mojang or any other maker of the games it recognises. Their names belong
to them.
