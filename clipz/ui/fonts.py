"""The two bundled type families: Clipz Sans for reading, Clipz Title (heavy, compressed) for title art."""

from __future__ import annotations

from pathlib import Path

from PyQt6 import QtGui

_FALLBACKS = ["Noto Sans", "Segoe UI", "Helvetica Neue", "Arial"]
_loaded = False


def load_fonts() -> None:
    """Register the bundled fonts with Qt. Text still renders with a system font if a file is missing."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    for file in sorted((Path(__file__).parent / "fonts").glob("*.ttf")):
        QtGui.QFontDatabase.addApplicationFont(str(file))


def text(pixels: float, weight: int = 400, *, tabular: bool = False) -> QtGui.QFont:
    font = QtGui.QFont()
    font.setFamilies(["Clipz Sans", *_FALLBACKS])
    font.setPixelSize(max(1, round(pixels)))
    font.setWeight(QtGui.QFont.Weight(weight))
    if tabular and hasattr(font, "setFeature"):  # digits that don't wobble in running clocks (Qt 6.7+)
        try:
            font.setFeature(QtGui.QFont.Tag("tnum"), 1)
        except (AttributeError, TypeError, ValueError):
            pass
    return font


def title(pixels: float) -> QtGui.QFont:
    font = QtGui.QFont()
    font.setFamilies(["Clipz Title", "Clipz Sans", *_FALLBACKS])
    font.setPixelSize(max(1, round(pixels)))
    font.setWeight(QtGui.QFont.Weight.Black)
    return font
