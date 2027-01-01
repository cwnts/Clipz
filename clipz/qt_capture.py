"""Self-contained Wayland & cross-platform screen capture fallback using bundled PyQt6.QtMultimedia.

When gpu-screen-recorder is installed on Linux, Clipz uses it for zero-copy GPU capture.
When a user runs the standalone Clipz AppImage on a stock Wayland desktop without gpu-screen-recorder,
this helper captures the screen through Qt 6's native XDG ScreenCast Portal + PipeWire backend and
streams steady-cadence raw RGBA frames over stdout straight into the bundled ffmpeg replay ring buffer.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from typing import Any

from . import sysinfo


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
    fps = max(1, min(120, int(rec.get("fps", 60))))
    w, h = _target_dimensions(str(rec.get("resolution", "0x0")))
    return [*helper_executable(), "--fps", str(fps), "--size", f"{w}x{h}"]


def ffmpeg_input_args(cfg: dict[str, Any]) -> list[str]:
    """FFmpeg input arguments reading the raw RGBA stream produced by build_capture_command(cfg)."""
    rec = cfg.get("recorder", {})
    fps = max(1, min(120, int(rec.get("fps", 60))))
    w, h = _target_dimensions(str(rec.get("resolution", "0x0")))
    return [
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
                QtCore.Qt.AspectRatioMode.IgnoreAspectRatio,
                QtCore.Qt.TransformationMode.FastTransformation,
            )
        if img.format() != QtGui.QImage.Format.Format_RGBA8888:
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
            while sys.stdin.buffer.read(256):
                pass
        except OSError:
            pass
        stopping.set()
        QtCore.QMetaObject.invokeMethod(app, "quit", QtCore.Qt.ConnectionType.QueuedConnection)

    def writer_loop() -> None:
        out = sys.stdout.buffer
        interval = 1.0 / fps
        next_tick = time.monotonic()
        while not stopping.is_set():
            with latest_lock:
                payload = latest_bytes[0] if latest_bytes else None
            if payload is not None:
                try:
                    out.write(payload)
                    out.flush()
                except BrokenPipeError:
                    stopping.set()
                    QtCore.QMetaObject.invokeMethod(app, "quit", QtCore.Qt.ConnectionType.QueuedConnection)
                    return
                except OSError:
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
    capture.errorOccurred.connect(
        lambda _err, msg: (
            sys.stderr.write(f"clipz-qt-capture: {msg}\n"),
            stopping.set(),
            app.exit(1),
        )
    )
    threading.Thread(target=watch_stdin, daemon=True, name="clipz-qtcap-stdin").start()
    threading.Thread(target=writer_loop, daemon=True, name="clipz-qtcap-out").start()
    capture.start()
    code = app.exec()
    stopping.set()
    capture.stop()
    return code


if __name__ == "__main__":
    sys.exit(run_capture_helper())
