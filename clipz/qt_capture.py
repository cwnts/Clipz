"""Self-contained Wayland & cross-platform screen capture fallback using bundled PyQt6.QtMultimedia.

On Wayland, Clipz records with its own recorder (see linux_capture.py). Where that can't run, this helper
captures the screen through Qt 6's native XDG ScreenCast Portal + PipeWire backend and streams steady-cadence raw RGBA
frames over stdout straight into the bundled ffmpeg replay ring buffer.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from typing import Any

from . import sysinfo
from .config import recorded_fps

NO_SCREEN = 77  # exit code: the desktop gave no picture, most likely because the user said no


def helper_executable() -> list[str]:
    """Command prefix that invokes the GUI-capable Clipz binary in capture-helper mode."""
    if appimage := sysinfo.appimage_path():
        return [appimage, "app", "--capture-helper"]
    if sysinfo.is_frozen():
        gui = sysinfo.install_dir() / ("Clipz.exe" if sysinfo.IS_WINDOWS else "Clipz")
        if gui.is_file():
            return [str(gui), "--capture-helper"]
    return [sys.executable, "-m", "clipz.qt_capture"]


def can_capture_wayland() -> bool:
    """True when bundled PyQt6 QScreenCapture can serve as a zero-dependency Wayland fallback."""
    if not sysinfo.IS_LINUX or not os.environ.get("WAYLAND_DISPLAY"):
        return False
    if sysinfo.is_frozen():
        return (sysinfo.install_dir() / "Clipz").is_file() or bool(sysinfo.appimage_path())
    try:
        from importlib.util import find_spec

        return find_spec("PyQt6.QtMultimedia") is not None
    except ImportError:
        return False


def _target_dimensions(resolution: str) -> tuple[int, int]:
    if resolution and resolution != "0x0" and "x" in resolution.lower():
        w_str, _, h_str = resolution.lower().partition("x")
        if w_str.strip().isdigit() and h_str.strip().isdigit():
            w, h = int(w_str.strip()), int(h_str.strip())
            return max(2, (w // 2) * 2), max(2, (h // 2) * 2)
    return 1920, 1080


def build_capture_command(cfg: dict[str, Any]) -> list[str]:
    """Command line for the self-contained Qt screen capture streamer."""
    rec = cfg.get("recorder", {})
    fps = max(1, min(120, recorded_fps(rec)))
    w, h = _target_dimensions(str(rec.get("resolution", "0x0")))
    return [*helper_executable(), "--fps", str(fps), "--size", f"{w}x{h}"]


def ffmpeg_input_args(cfg: dict[str, Any]) -> list[str]:
    """FFmpeg input arguments reading the raw RGBA stream produced by build_capture_command(cfg)."""
    rec = cfg.get("recorder", {})
    fps = max(1, min(120, recorded_fps(rec)))
    w, h = _target_dimensions(str(rec.get("resolution", "0x0")))
    return [
        # Frames are late when the computer is busy. Their real time keeps the picture together with the sound.
        "-use_wallclock_as_timestamps",
        "1",
        "-f",
        "rawvideo",
        "-pixel_format",
        "rgba",
        "-video_size",
        f"{w}x{h}",
        "-framerate",
        str(fps),
        "-i",
        "pipe:0",
    ]


def run_capture_helper(argv: list[str] | None = None) -> int:
    """Capture the primary screen via QScreenCapture and write fixed-size RGBA frames to stdout."""
    argv = sys.argv[1:] if argv is None else argv
    if "--portal" in argv:
        from .linux_capture import run_portal_helper

        return run_portal_helper(argv)
    parser = argparse.ArgumentParser(prog="clipz-qt-capture")
    parser.add_argument("--capture-helper", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--size", default="1920x1080")
    args, _ = parser.parse_known_args(argv)

    width, height = _target_dimensions(args.size)
    fps = max(1, min(120, args.fps))

    from PyQt6 import QtCore, QtGui, QtMultimedia

    app = QtGui.QGuiApplication([sys.argv[0]])
    screen = app.primaryScreen()
    if screen is None:
        sys.stderr.write("clipz-qt-capture: no screen found\n")
        return 1

    session = QtMultimedia.QMediaCaptureSession()
    capture = QtMultimedia.QScreenCapture()
    sink = QtMultimedia.QVideoSink()
    capture.setScreen(screen)
    if hasattr(capture, "setMaximumFrameRate"):
        capture.setMaximumFrameRate(float(fps))
    session.setScreenCapture(capture)
    session.setVideoSink(sink)

    frame_bytes_len = width * height * 4
    latest_lock = threading.Lock()
    latest_bytes: list[bytes] = []
    stopping = threading.Event()

    def on_frame(frame: QtMultimedia.QVideoFrame) -> None:
        if not frame.isValid() or stopping.is_set():
            return
        img = frame.toImage()
        if img.isNull():
            return
        if img.width() != width or img.height() != height:
            img = img.scaled(
                width,
                height,
                QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.FastTransformation,
            )
        if img.width() != width or img.height() != height:  # black bars instead of a distorted picture
            whole = QtGui.QImage(width, height, QtGui.QImage.Format.Format_RGBA8888)
            whole.fill(QtCore.Qt.GlobalColor.black)
            painter = QtGui.QPainter(whole)
            painter.drawImage((width - img.width()) // 2, (height - img.height()) // 2, img)
            painter.end()
            img = whole
        elif img.format() != QtGui.QImage.Format.Format_RGBA8888:
            img = img.convertToFormat(QtGui.QImage.Format.Format_RGBA8888)
        ptr = img.constBits()
        if ptr is None:
            return
        # Copy row by row if bytesPerLine has padding, else single slice
        stride = img.bytesPerLine()
        row_bytes = width * 4
        if stride == row_bytes:
            raw = ptr.asstring(frame_bytes_len)
        else:
            full = ptr.asstring(stride * height)
            raw = b"".join(full[row * stride : row * stride + row_bytes] for row in range(height))
        with latest_lock:
            if latest_bytes:
                latest_bytes[0] = raw
            else:
                latest_bytes.append(raw)

    def watch_stdin() -> None:
        try:
            # Not sys.stdin.buffer: Python aborts when it ends while a thread holds that lock.
            while os.read(0, 256):
                pass
        except OSError:
            pass
        stopping.set()
        QtCore.QMetaObject.invokeMethod(app, "quit", QtCore.Qt.ConnectionType.QueuedConnection)

    def writer_loop() -> None:
        interval = 1.0 / fps
        next_tick = time.monotonic()
        while not stopping.is_set():
            with latest_lock:
                payload = memoryview(latest_bytes[0] if latest_bytes else b"")
            try:
                while payload:
                    payload = payload[os.write(1, payload) :]
            except OSError:  # nobody reads any more
                stopping.set()
                QtCore.QMetaObject.invokeMethod(app, "quit", QtCore.Qt.ConnectionType.QueuedConnection)
                return
            next_tick += interval
            sleep_for = next_tick - time.monotonic()
            if sleep_for > 0:
                stopping.wait(sleep_for)
            else:
                next_tick = time.monotonic()

    sink.videoFrameChanged.connect(on_frame)

    def on_error(_error: object, message: str) -> None:
        sys.stderr.write(f"clipz-qt-capture: {message}\n")
        stopping.set()
        # Starting the capture can already fail, before there is an event loop to leave.
        QtCore.QTimer.singleShot(0, lambda: app.exit(NO_SCREEN))

    capture.errorOccurred.connect(on_error)
    threading.Thread(target=watch_stdin, daemon=True, name="clipz-qtcap-stdin").start()
    threading.Thread(target=writer_loop, daemon=True, name="clipz-qtcap-out").start()
    capture.start()
    code = app.exec()
    stopping.set()
    capture.stop()
    return code


if __name__ == "__main__":
    sys.exit(run_capture_helper())
