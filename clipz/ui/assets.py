"""Generated raster assets (arrows, checkmark) that Qt stylesheets can reference by file path."""

from __future__ import annotations

from pathlib import Path

from PyQt6 import QtCore, QtGui

from ..config import cache_dir

_ARROW_COLOR = "#a3a3b0"


def _draw_chevron(size: int, up: bool, color: str) -> QtGui.QImage:
    image = QtGui.QImage(size, size, QtGui.QImage.Format.Format_ARGB32)
    image.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(image)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    pen = QtGui.QPen(QtGui.QColor(color), size * 0.16)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    mid = size / 2
    reach = size * 0.28
    drop = size * 0.14
    if up:
        points = [QtCore.QPointF(mid - reach, mid + drop), QtCore.QPointF(mid, mid - drop), QtCore.QPointF(mid + reach, mid + drop)]
    else:
        points = [QtCore.QPointF(mid - reach, mid - drop), QtCore.QPointF(mid, mid + drop), QtCore.QPointF(mid + reach, mid - drop)]
    painter.drawPolyline(QtGui.QPolygonF(points))
    painter.end()
    return image


def _draw_check(size: int) -> QtGui.QImage:
    image = QtGui.QImage(size, size, QtGui.QImage.Format.Format_ARGB32)
    image.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(image)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    pen = QtGui.QPen(QtGui.QColor("#ffffff"), size * 0.14)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.drawPolyline(
        QtGui.QPolygonF(
            [
                QtCore.QPointF(size * 0.24, size * 0.52),
                QtCore.QPointF(size * 0.43, size * 0.70),
                QtCore.QPointF(size * 0.76, size * 0.32),
            ]
        )
    )
    painter.end()
    return image


def ensure_assets() -> str:
    """Write the stylesheet images (1x and @2x) and return their directory."""
    directory = cache_dir() / "ui"
    directory.mkdir(parents=True, exist_ok=True)
    for scale, suffix in ((1, ""), (2, "@2x")):
        _draw_chevron(14 * scale, False, _ARROW_COLOR).save(str(directory / f"arrow_down{suffix}.png"))
        _draw_chevron(14 * scale, True, _ARROW_COLOR).save(str(directory / f"arrow_up{suffix}.png"))
        _draw_check(18 * scale).save(str(directory / f"check{suffix}.png"))
    return str(Path(directory))
