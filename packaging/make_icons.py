"""Draw share/clipz.svg as clipz.ico (Windows), clipz.png (Linux) and, on a Mac, clipz.icns into packaging/icons/."""

import struct
import subprocess
import sys
from pathlib import Path

from PyQt6 import QtCore, QtGui, QtSvg

root = Path(__file__).resolve().parents[1]
target = root / "packaging" / "icons"
app = QtGui.QGuiApplication([*sys.argv[:1], "-platform", "offscreen"])
drawing = QtSvg.QSvgRenderer(str(root / "share" / "clipz.svg"))


def png(size: int, scale: float = 1.0) -> bytes:
    image = QtGui.QImage(size, size, QtGui.QImage.Format.Format_ARGB32)
    image.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(image)
    margin = size * (1 - scale) / 2
    drawing.render(painter, QtCore.QRectF(margin, margin, size * scale, size * scale))
    painter.end()
    data = QtCore.QByteArray()
    buffer = QtCore.QBuffer(data)
    buffer.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data)


def ico(sizes: list[int]) -> bytes:
    """An .ico is a small table followed by one PNG per size."""
    pictures = [png(size) for size in sizes]
    offset = 6 + 16 * len(sizes)
    table = struct.pack("<HHH", 0, 1, len(sizes))
    for size, picture in zip(sizes, pictures):
        table += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(picture), offset)
        offset += len(picture)
    return table + b"".join(pictures)


target.mkdir(exist_ok=True)
(target / "clipz.ico").write_bytes(ico([16, 20, 24, 32, 40, 48, 64, 128, 256]))
(target / "clipz.png").write_bytes(png(256))
if sys.platform == "darwin":
    iconset = target / "clipz.iconset"
    iconset.mkdir(exist_ok=True)
    for points in (16, 32, 128, 256, 512):
        # Apple's grid leaves a margin around the artwork, so the icon lines up with its neighbours in the Dock.
        (iconset / f"icon_{points}x{points}.png").write_bytes(png(points, 0.89))
        (iconset / f"icon_{points}x{points}@2x.png").write_bytes(png(points * 2, 0.89))
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(target / "clipz.icns")], check=True)
print("icons:", ", ".join(f"{file.name} {file.stat().st_size} bytes" for file in sorted(target.glob("clipz.*")) if file.is_file()))
