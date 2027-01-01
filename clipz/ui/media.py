"""The one place that loads Qt Multimedia, after telling it which video decoders are worth trying.

Left alone, Qt opens every acceleration API it knows (VDPAU, CUDA, VAAPI, QSV, Vulkan) as soon as its media backend
loads. With an NVIDIA card that takes up to seven seconds, and the window cannot appear before it is over. Given a
list, Qt tries those when a clip is opened, and decodes in software if none of them works.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from .. import sysinfo

_NVIDIA = "0x10de"


def _graphics_vendors() -> set[str]:
    found = set()
    for file in Path("/sys/class/drm").glob("card*/device/vendor"):
        try:
            found.add(file.read_text(encoding="ascii").strip().lower())
        except OSError:
            continue
    return found


def decoders() -> str:
    """The acceleration APIs to try, best first, in Qt's own spelling."""
    if sys.platform == "win32":
        return "d3d11va,dxva2"
    if sys.platform == "darwin":
        return "videotoolbox"
    if _graphics_vendors() == {_NVIDIA}:
        return "vdpau,cuda"  # VDPAU shows the first picture soonest, which is what a hover preview needs
    return "vaapi,vdpau"


def _choose_audio_backend() -> None:
    """Keep Qt away from PipeWire when no PipeWire server is running; it then uses PulseAudio, or no sound.

    Qt tries PipeWire as soon as its library is installed. Without a server it starts PipeWire's thread and stops it
    again at once. Now and then the thread misses that request, and the first sound output never finishes opening.
    """
    if not sysinfo.IS_LINUX or os.environ.get("QT_AUDIO_BACKEND"):
        return
    server = os.environ.get("PIPEWIRE_REMOTE") or "pipewire-0"
    folders = [os.environ.get(name) for name in ("PIPEWIRE_RUNTIME_DIR", "XDG_RUNTIME_DIR")]
    if not any(folder and Path(folder, server).exists() for folder in folders):
        os.environ["QT_AUDIO_BACKEND"] = "pulseaudio"


_choose_audio_backend()  # before Qt Multimedia loads, whoever imports it first
# A choice the user made in the environment always wins. Clipz never encodes through Qt, so that list is empty.
os.environ.setdefault("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", decoders())
os.environ.setdefault("QT_FFMPEG_ENCODING_HW_DEVICE_TYPES", ",")

try:  # Optional: without Qt Multimedia the still pictures stay still and clips open in another player.
    from PyQt6 import QtCore
    from PyQt6.QtMultimedia import QAudioOutput as _QAudioOutput
    from PyQt6.QtMultimedia import QMediaMetaData, QVideoSink
    from PyQt6.QtMultimedia import QMediaPlayer as _QMediaPlayer
    from PyQt6.QtMultimediaWidgets import QVideoWidget

    def _ignore(*_args: object) -> None:
        pass

    class QAudioOutput(_QAudioOutput):  # type: ignore[misc,valid-type]
        """A sound output that can't freeze the app. Always use this one, never Qt's own class.

        The first time Qt's sound thread disconnects from an output that was made in Python, PyQt needs the
        interpreter lock to look for a Python disconnectNotify(). The main thread may be holding it inside stop() or
        setSource(), waiting for that very thread. PyQt remembers the answer, so asking once right here prevents it.
        """

        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self.volumeChanged.connect(_ignore)
            self.volumeChanged.disconnect(_ignore)

    class QMediaPlayer(_QMediaPlayer):  # type: ignore[misc,valid-type]
        """A player that can't freeze the app. Always use this one, never Qt's own class.

        These calls wait for Qt's own threads, and such a thread may be waiting for the interpreter lock at that moment.
        PyQt lets go of the lock in setSource(), but not in these. invokeMethod() always does.
        """

        def _unlocked(self, slot: str, *values: Any) -> None:
            QtCore.QMetaObject.invokeMethod(self, slot, QtCore.Qt.ConnectionType.DirectConnection, *values)

        def play(self) -> None:
            self._unlocked("play")

        def pause(self) -> None:
            self._unlocked("pause")

        def stop(self) -> None:
            self._unlocked("stop")

        def setPosition(self, position: int) -> None:  # noqa: N802
            self._unlocked("setPosition", QtCore.Q_ARG("qint64", position))

        def setPlaybackRate(self, rate: float) -> None:  # noqa: N802
            self._unlocked("setPlaybackRate", QtCore.Q_ARG("qreal", rate))

    HAS_MULTIMEDIA = True
except ImportError:  # pragma: no cover - depends on the installed Qt modules
    QAudioOutput = QMediaMetaData = QMediaPlayer = QVideoSink = QVideoWidget = None  # type: ignore[assignment,misc]
    HAS_MULTIMEDIA = False

__all__ = ["HAS_MULTIMEDIA", "QAudioOutput", "QMediaMetaData", "QMediaPlayer", "QVideoSink", "QVideoWidget", "decoders"]
