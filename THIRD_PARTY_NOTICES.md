# Third-party notices

Clipz itself is MIT licensed (see LICENSE). The Windows download also ships these separate programs, each under
its own license:

## FFmpeg
The Windows installer and zip bundle `ffmpeg.exe` and `ffprobe.exe` from the BtbN FFmpeg-Builds project
(https://github.com/BtbN/FFmpeg-Builds), a GPL build of FFmpeg (https://ffmpeg.org). Clipz runs them as separate
programs; it does not link against them. FFmpeg is licensed under the GNU General Public License v3 (or later);
the license text and the complete corresponding source code for the bundled build are available from
https://github.com/BtbN/FFmpeg-Builds and https://ffmpeg.org/download.html.

## Qt and PyQt6
The desktop app is built on Qt 6 through PyQt6 (https://www.riverbankcomputing.com/software/pyqt/), which is
available under the GNU GPL v3. Because the Windows download bundles PyQt6, **the Windows download as a whole is
distributed under the GPL v3**. Clipz's own source code (MIT) is available in full at
https://github.com/dillonjohnson729-byte/Clipz, which satisfies the source requirement for the Clipz parts; the
Qt libraries are included as separate, replaceable files.

## Python
The Windows download contains the Python runtime (Python Software Foundation License).
