"""Draws the texts of an edit. The preview and the finished clip both go through here, so they look the same."""

from __future__ import annotations

from pathlib import Path

from PyQt6 import QtCore, QtGui

from ..edit import Caption
from . import fonts

Qt = QtCore.Qt

STYLES = (("outline", "Outline"), ("box", "Box"), ("plain", "Shadow"))
COLOURS = (
    ("#ffffff", "White"),
    ("#ffd23f", "Yellow"),
    ("#45c486", "Green"),
    ("#4cb8ff", "Blue"),
    ("#ff5a6a", "Red"),
    ("#111214", "Black"),
)
_WIDEST = 0.92  # of the picture; longer lines are wrapped


def _dark(colour: QtGui.QColor) -> bool:
    return colour.red() * 0.299 + colour.green() * 0.587 + colour.blue() * 0.114 < 140


def _in_colour(raw: QtGui.QRawFont) -> bool:
    """Whether a font brings its own colours, as emoji do."""
    return any(not raw.fontTable(table).isEmpty() for table in ("CBDT", "COLR", "sbix", "SVG "))


class Block:
    """A caption laid out for a picture of a certain size. Everything is in that picture's pixels."""

    def __init__(self, caption: Caption, width: float, height: float) -> None:
        self.caption = caption
        self.line = max(4.0, caption.size * min(width, height))
        self.font = fonts.title(self.line * 0.94)
        metrics = QtGui.QFontMetricsF(self.font)
        self.layouts = [self._lay_out(line) for line in self._wrap(caption.text, metrics, width * _WIDEST)]
        widths = [layout.lineAt(0).naturalTextWidth() for layout in self.layouts]
        pad_x, pad_y = (self.line * 0.32, self.line * 0.16) if caption.style == "box" else (0.0, 0.0)
        block_w, block_h = max(widths, default=0.0) + 2 * pad_x, self.line * len(self.layouts) + 2 * pad_y
        # The middle is where the player put it, but the text never leaves the picture.
        x = min(max(caption.x * width, block_w / 2), max(block_w / 2, width - block_w / 2))
        y = min(max(caption.y * height, block_h / 2), max(block_h / 2, height - block_h / 2))
        self.rect = QtCore.QRectF(x - block_w / 2, y - block_h / 2, block_w, block_h)
        self.spots = [
            QtCore.QPointF(
                x - advance / 2, self.rect.top() + pad_y + index * self.line + (self.line - layout.lineAt(0).height()) / 2
            )
            for index, (layout, advance) in enumerate(zip(self.layouts, widths))
        ]

    def _lay_out(self, line: str) -> QtGui.QTextLayout:
        layout = QtGui.QTextLayout(line, self.font)
        layout.beginLayout()
        layout.createLine().setLineWidth(1e6)
        layout.endLayout()
        return layout

    @staticmethod
    def _wrap(text: str, metrics: QtGui.QFontMetricsF, widest: float) -> list[str]:
        lines: list[str] = []
        for paragraph in text.strip().split("\n"):
            line = ""
            for word in paragraph.split():
                longer = f"{line} {word}".strip()
                if line and metrics.horizontalAdvance(longer) > widest:
                    lines.append(line)
                    line = word
                else:
                    line = longer
            lines.append(line)
        return lines

    def _letters(self) -> QtGui.QPainterPath:
        """The outlines of all letters. Emoji are left out: Qt can't draw them any more once it made a path of one."""
        path = QtGui.QPainterPath()
        for layout, spot in zip(self.layouts, self.spots):
            for run in layout.glyphRuns():
                raw = run.rawFont()
                if not _in_colour(raw):
                    for glyph, place in zip(run.glyphIndexes(), run.positions()):
                        path.addPath(raw.pathForGlyph(glyph).translated(place + spot))
        path.setFillRule(Qt.FillRule.WindingFill)
        return path

    def paint(self, painter: QtGui.QPainter) -> None:
        colour = QtGui.QColor(self.caption.color)
        if not colour.isValid():
            colour = QtGui.QColor("#ffffff")
        painter.save()
        painter.setRenderHints(QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.TextAntialiasing)
        fill = colour
        if self.caption.style == "box":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(colour)
            painter.drawRoundedRect(self.rect, self.line * 0.16, self.line * 0.16)
            fill = QtGui.QColor("#ffffff" if _dark(colour) else "#0c0d0f")
        elif self.caption.style == "outline":
            edge = QtGui.QColor("#ffffff" if _dark(colour) else "#000000")
            painter.strokePath(self._letters(), QtGui.QPen(edge, self.line * 0.17, join=Qt.PenJoinStyle.RoundJoin))
        else:
            letters = self._letters()
            for reach, strength in ((0.10, 70), (0.06, 110), (0.03, 150)):
                painter.fillPath(letters.translated(0, self.line * reach), QtGui.QColor(0, 0, 0, strength))
        painter.setPen(fill)
        for layout, spot in zip(self.layouts, self.spots):
            layout.draw(painter, spot)
        painter.restore()

    def image(self, margin: float = 0.3) -> tuple[QtGui.QImage, QtCore.QPoint]:
        """The text on a transparent picture, and where its corner goes. Works in any thread."""
        spare = self.line * margin
        area = self.rect.adjusted(-spare, -spare, spare, spare).toAlignedRect()
        image = QtGui.QImage(area.size(), QtGui.QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(image)
        painter.translate(QtCore.QPointF(-area.topLeft()))
        self.paint(painter)
        painter.end()
        return image, area.topLeft()


def render(caption: Caption, width: int, height: int, target: Path) -> tuple[int, int] | None:
    """Draw `caption` into a transparent PNG for the export. Returns where its corner goes, which may be outside."""
    image, corner = Block(caption, width, height).image()
    return (corner.x(), corner.y()) if image.save(str(target), "PNG") else None
