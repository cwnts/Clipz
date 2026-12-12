"""Render share/clipz.svg to packaging/windows/clipz.ico (run in CI before PyInstaller)."""

import sys
from pathlib import Path

from PyQt6 import QtCore, QtGui, QtSvg

root = Path(__file__).resolve().parents[2]
app = QtGui.QGuiApplication(sys.argv[:1])
renderer = QtSvg.QSvgRenderer(str(root / "share" / "clipz.svg"))
image = QtGui.QImage(256, 256, QtGui.QImage.Format.Format_ARGB32)
image.fill(QtCore.Qt.GlobalColor.transparent)
painter = QtGui.QPainter(image)
renderer.render(painter)
painter.end()
target = root / "packaging" / "windows" / "clipz.ico"
if not image.save(str(target)):
    raise SystemExit("could not write the icon")
print("wrote", target, target.stat().st_size, "bytes")
