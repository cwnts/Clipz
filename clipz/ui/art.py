"""Clip artwork: finds a good frame for every clip once, keeps it on disk, and serves ready-to-paint pixmaps.

Everything slow (ffmpeg, JPEG decoding, scaling) happens off the UI thread. Painting code asks for a picture, gets
None until it is ready, and repaints when `ready` fires.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any

from PyQt6 import QtCore, QtGui

from .. import catalog, tools
from ..config import cache_dir

Qt = QtCore.Qt
_NAME_RE = re.compile(r"^(\d+)-(\d+)-(\d+)(-wide)?\.jpg$")
CARD_WIDTH = 640
WIDE_WIDTH = 1920


def finish(image: QtGui.QImage, radius: float, shade: bool) -> QtGui.QImage:
    """Bake rounded corners and the dark foot behind a card's title into the picture, so scrolling stays cheap."""
    if image.isNull():
        return image
    result = QtGui.QImage(image.size(), QtGui.QImage.Format.Format_ARGB32_Premultiplied)
    result.fill(Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(result)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    rect = QtCore.QRectF(result.rect())
    painter.setBrush(QtGui.QBrush(image))
    painter.drawRoundedRect(rect, radius, radius)
    if shade:
        foot = QtGui.QLinearGradient(0, rect.height() * 0.42, 0, rect.height())
        foot.setColorAt(0.0, QtGui.QColor(0, 0, 0, 0))
        foot.setColorAt(0.55, QtGui.QColor(0, 0, 0, 130))
        foot.setColorAt(1.0, QtGui.QColor(0, 0, 0, 215))
        painter.setBrush(foot)
        painter.drawRoundedRect(rect, radius, radius)
    painter.end()
    return result


def cover(image: QtGui.QImage, width: int, height: int) -> QtGui.QImage:
    """`image` scaled and centre-cropped to exactly fill width x height."""
    if image.isNull() or width < 1 or height < 1:
        return QtGui.QImage()
    scaled = image.scaled(
        width, height, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation
    )
    return scaled.copy((scaled.width() - width) // 2, (scaled.height() - height) // 2, width, height)


class _Decode(QtCore.QRunnable):
    def __init__(self, store: "ArtStore", key: tuple[Any, ...]) -> None:
        super().__init__()
        self._store, self._key = store, key
        self._clip_id = int(key[0])

    def run(self) -> None:
        _clip_id, path, width, height, ratio, radius, shade = self._key
        image = cover(QtGui.QImage(path), round(width * ratio), round(height * ratio))
        image = finish(image, radius * ratio, shade)
        try:
            self._store._decoded.emit(self._key, self._clip_id, image)  # noqa: SLF001
        except RuntimeError:  # the app is shutting down
            pass


class ArtStore(QtCore.QObject):
    ready = QtCore.pyqtSignal(int)  # clip id: a sharper or better picture can be painted now
    wide_ready = QtCore.pyqtSignal(int)  # clip id: the billboard-size picture exists

    _decoded = QtCore.pyqtSignal(object, int, QtGui.QImage)
    _generated = QtCore.pyqtSignal(int, int, int, str, bool)  # id, size_bytes, ms, path, wide

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._folder = cache_dir() / "art"
        self._art: dict[int, tuple[int, int, str]] = {}  # id -> (size_bytes, ms, path)
        self._wide: dict[int, tuple[int, str]] = {}  # id -> (size_bytes, path)
        self._pixmaps: OrderedDict[tuple[Any, ...], QtGui.QPixmap] = OrderedDict()
        self._latest: dict[tuple[Any, ...], QtGui.QPixmap] = {}
        self._pending: set[tuple[Any, ...]] = set()
        self._queue: deque[tuple[dict[str, Any], bool]] = deque()
        self._queued: set[tuple[int, bool]] = set()
        self._missing: set[int] = set()
        self._wake = threading.Condition()
        self._active = False
        self._closing = False
        self._decoded.connect(self._on_decoded)
        self._generated.connect(self._on_generated)
        self._pool = QtCore.QThreadPool(self)
        self._pool.setMaxThreadCount(3)
        self._scan()
        self._thread = threading.Thread(target=self._generate_loop, name="clipz-art", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ life cycle

    def set_active(self, active: bool) -> None:
        """New artwork is only made while the window is on screen, never behind a running game."""
        with self._wake:
            self._active = active
            self._wake.notify_all()

    def shutdown(self) -> None:
        with self._wake:
            self._closing = True
            self._queue.clear()
            self._wake.notify_all()
        self._pool.clear()
        self._pool.waitForDone(3000)
        self._thread.join(timeout=35.0)

    def _scan(self) -> None:
        try:
            files = list(self._folder.iterdir()) if self._folder.is_dir() else []
        except OSError:
            return
        for file in files:
            found = _NAME_RE.match(file.name)
            if not found:
                continue
            clip_id, size, ms = int(found.group(1)), int(found.group(2)), int(found.group(3))
            if found.group(4):
                self._wide[clip_id] = (size, str(file))
            else:
                self._art[clip_id] = (size, ms, str(file))

    def forget_except(self, clip_ids: set[int]) -> None:
        """Remove artwork of clips that are gone."""
        for store in (self._art, self._wide):
            for clip_id in [i for i in store if i not in clip_ids]:
                path = store.pop(clip_id)[-1]
                try:
                    Path(str(path)).unlink(missing_ok=True)
                except OSError:
                    pass

    # ------------------------------------------------------------------ asking for pictures

    def is_missing(self, clip: dict[str, Any]) -> bool:
        """True when the clip's video file is known to be gone from the disk."""
        return int(clip["id"]) in self._missing

    def _source(self, clip: dict[str, Any]) -> str:
        found = self._art.get(int(clip["id"]))
        if found and found[0] == int(clip.get("size_bytes") or 0):
            return found[2]
        self.request(clip)
        return str(clip.get("thumbnail_path") or "")

    def pixmap(
        self, clip: dict[str, Any], width: int, height: int, ratio: float = 1.0, *, radius: float = 4.0, shade: bool = False
    ) -> QtGui.QPixmap | None:
        """The clip's picture, cropped to fill width x height, or None while it loads."""
        clip_id = int(clip["id"])
        source = self._source(clip)
        look = (width, height, ratio, radius, shade)
        if not source:
            return self._latest.get((clip_id, *look))
        key = (clip_id, source, *look)
        cached = self._pixmaps.get(key)
        if cached is not None:
            self._pixmaps.move_to_end(key)
            return cached
        if key not in self._pending:
            self._pending.add(key)
            self._pool.start(_Decode(self, key))
        return self._latest.get((clip_id, *look))

    def wide_path(self, clip: dict[str, Any]) -> str:
        """Path of the billboard-size still, or '' while it is being made (`wide_ready` follows)."""
        found = self._wide.get(int(clip["id"]))
        if found and found[0] == int(clip.get("size_bytes") or 0) and Path(found[1]).is_file():
            return found[1]
        self.request(clip, wide=True)
        return ""

    def request(self, clip: dict[str, Any], *, wide: bool = False) -> None:
        key = (int(clip["id"]), wide)
        with self._wake:
            if key in self._queued or key[0] in self._missing or self._closing:
                return
            self._queued.add(key)
            # The billboard comes first, then whatever was asked for last: that is what is on screen.
            self._queue.append((dict(clip), wide))
            self._wake.notify_all()

    # ------------------------------------------------------------------ results (UI thread)

    def _on_decoded(self, key: tuple[Any, ...], clip_id: int, image: QtGui.QImage) -> None:
        self._pending.discard(key)
        if image.isNull():
            return
        pixmap = QtGui.QPixmap.fromImage(image)
        pixmap.setDevicePixelRatio(key[4])
        self._pixmaps[key] = pixmap
        self._latest[(clip_id, *key[2:])] = pixmap
        while len(self._pixmaps) > 420:
            old_key, _old = self._pixmaps.popitem(last=False)
            self._latest.pop((old_key[0], *old_key[2:]), None)
        self.ready.emit(clip_id)

    def _on_generated(self, clip_id: int, size: int, ms: int, path: str, wide: bool) -> None:
        if not path:
            self._missing.add(clip_id)
            self.ready.emit(clip_id)
        elif wide:
            self._wide[clip_id] = (size, path)
            self.wide_ready.emit(clip_id)
        else:
            self._art[clip_id] = (size, ms, path)
            self.ready.emit(clip_id)

    # ------------------------------------------------------------------ making pictures (own thread)

    def cached(self, clip: dict[str, Any]) -> str:
        """Path of the best picture available right now, without asking for a new one."""
        found = self._art.get(int(clip["id"]))
        return found[2] if found else str(clip.get("thumbnail_path") or "")

    def _next_job(self) -> tuple[dict[str, Any], bool] | None:
        with self._wake:
            while not self._closing and (not self._queue or not self._active):
                self._wake.wait()
            if self._closing:
                return None
            for index, (_clip, wide) in enumerate(self._queue):
                if wide:
                    job = self._queue[index]
                    del self._queue[index]
                    return job
            return self._queue.popleft()

    def _generate_loop(self) -> None:
        while True:
            job = self._next_job()
            if job is None:
                return
            clip, wide = job
            clip_id, size = int(clip["id"]), int(clip.get("size_bytes") or 0)
            source = Path(str(clip.get("filepath") or ""))
            path, ms = "", 0
            try:
                if source.is_file():
                    duration = float(clip.get("duration_sec") or 0.0)
                    known = self._art.get(clip_id)
                    if known and known[0] == size:
                        at = known[1] / 1000.0
                    else:
                        at = tools.pick_still_time(source, duration, catalog.key_moment(clip))
                    ms = int(at * 1000)
                    name = f"{clip_id}-{size}-{ms}{'-wide' if wide else ''}.jpg"
                    target = self._folder / name
                    made = tools.extract_still(
                        source, at, target, width=WIDE_WIDTH if wide else CARD_WIDTH, quality=3 if wide else 4
                    )
                    # A clip that exists but can't be read keeps its plain thumbnail instead of being "missing".
                    path = str(made) if made else str(clip.get("thumbnail_path") or " ")
                self._generated.emit(clip_id, size, ms, path, wide)
            except RuntimeError:  # the app is shutting down
                return
            except Exception:  # noqa: BLE001 (a picture is never worth a crash)
                continue
            finally:
                with self._wake:
                    self._queued.discard((clip_id, wide))
