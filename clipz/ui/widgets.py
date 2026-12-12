"""Reusable, custom-painted widgets for the Clipz desktop app."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PyQt6 import QtCore, QtGui, QtWidgets

from ..theme import PALETTE
from . import icons
from .status import format_ago, format_bytes, format_duration

Qt = QtCore.Qt


def repolish(widget: QtWidgets.QWidget) -> None:
    """Re-evaluate stylesheet rules after a dynamic property changed."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def separator() -> QtWidgets.QFrame:
    line = QtWidgets.QFrame()
    line.setObjectName("separator")
    line.setFixedHeight(1)
    return line


def _mix(a: QtGui.QColor, b: QtGui.QColor, t: float) -> QtGui.QColor:
    return QtGui.QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t),
    )


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class ToggleSwitch(QtWidgets.QAbstractButton):
    """Animated on/off switch."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
        self._offset = 0.0
        self._animation = QtCore.QPropertyAnimation(self, b"offset", self)
        self._animation.setDuration(150)
        self._animation.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def _get_offset(self) -> float:
        return self._offset

    def _set_offset(self, value: float) -> None:
        self._offset = value
        self.update()

    offset = QtCore.pyqtProperty(float, _get_offset, _set_offset)

    def sizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(44, 26)

    def minimumSizeHint(self) -> QtCore.QSize:
        return self.sizeHint()

    def setChecked(self, checked: bool) -> None:  # noqa: N802 (Qt API)
        super().setChecked(checked)
        self._animation.stop()
        self._offset = 1.0 if self.isChecked() else 0.0
        self.update()

    def _animate(self, checked: bool) -> None:
        self._animation.stop()
        self._animation.setStartValue(self._offset)
        self._animation.setEndValue(1.0 if checked else 0.0)
        self._animation.start()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(0.45)
        rect = QtCore.QRectF(self.rect()).adjusted(1, 1, -1, -1)
        radius = rect.height() / 2
        track = _mix(QtGui.QColor("#2c2c36"), QtGui.QColor(PALETTE["accent"]), self._offset)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(rect, radius, radius)
        knob = rect.height() - 6
        x = rect.left() + 3 + self._offset * (rect.width() - 6 - knob)
        painter.setBrush(QtGui.QColor("#ffffff"))
        painter.drawEllipse(QtCore.QRectF(x, rect.top() + 3, knob, knob))
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QtGui.QPen(QtGui.QColor(239, 68, 68, 150), 2))
            painter.drawRoundedRect(rect.adjusted(-1, -1, 1, 1), radius + 1, radius + 1)


class StatusDot(QtWidgets.QWidget):
    """Small status light; a live ("ok") dot gently pulses."""

    _COLORS = {
        "ok": PALETTE["success"],
        "warn": PALETTE["warning"],
        "error": PALETTE["accent_hover"],
        "off": "#4a4a55",
    }

    def __init__(self, diameter: int = 9, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._diameter = diameter
        self._kind = "off"
        self._phase = 0.0
        self.setFixedSize(diameter + 12, diameter + 12)
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(60)
        self._timer.timeout.connect(self._advance)

    def set_kind(self, kind: str) -> None:
        kind = kind if kind in self._COLORS else "off"
        if kind == self._kind:
            return
        self._kind = kind
        self._phase = 0.0
        self._sync_timer()
        self.update()

    def _sync_timer(self) -> None:
        # No animation wake-ups while the window is hidden in the tray.
        if self._kind == "ok" and self.isVisible():
            self._timer.start()
        else:
            self._timer.stop()

    def showEvent(self, event: QtGui.QShowEvent) -> None:  # noqa: N802
        self._sync_timer()
        super().showEvent(event)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:  # noqa: N802
        self._sync_timer()
        super().hideEvent(event)

    def _advance(self) -> None:
        self._phase = (self._phase + 0.035) % 1.0
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        color = QtGui.QColor(self._COLORS[self._kind])
        center = QtCore.QPointF(self.width() / 2, self.height() / 2)
        radius = self._diameter / 2
        if self._kind == "ok":
            ring = QtGui.QColor(color)
            ring.setAlphaF(0.45 * (1.0 - self._phase))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(ring)
            painter.drawEllipse(center, radius + self._phase * 6, radius + self._phase * 6)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(center, radius, radius)


class ElidedLabel(QtWidgets.QLabel):
    """Single-line label that truncates with an ellipsis instead of forcing the layout wider."""

    def minimumSizeHint(self) -> QtCore.QSize:  # noqa: N802
        return QtCore.QSize(24, super().minimumSizeHint().height())

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setPen(self.palette().color(QtGui.QPalette.ColorRole.WindowText))
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        flags = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        painter.drawText(self.rect(), flags.value, text)


_PIXMAP_CACHE: dict[str, tuple[float, QtGui.QPixmap]] = {}


def load_thumbnail(path: str) -> QtGui.QPixmap | None:
    """Load a thumbnail once; reload only if the file changed on disk."""
    if not path:
        return None
    file = Path(path)
    try:
        mtime = file.stat().st_mtime
    except OSError:
        return None
    cached = _PIXMAP_CACHE.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    pixmap = QtGui.QPixmap(path)
    if pixmap.isNull():
        return None
    if len(_PIXMAP_CACHE) > 400:
        _PIXMAP_CACHE.clear()
    _PIXMAP_CACHE[path] = (mtime, pixmap)
    return pixmap


class ThumbLabel(QtWidgets.QWidget):
    """Cover-fit clip thumbnail with rounded corners, duration pill, favorite star and hover play button."""

    def __init__(self, radius_top: int = 13, radius_bottom: int = 0, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._radius_top = radius_top
        self._radius_bottom = radius_bottom
        self._pixmap: QtGui.QPixmap | None = None
        self._duration = ""
        self._favorite = False
        self._hover = False
        self._show_play = True

    def set_content(self, pixmap: QtGui.QPixmap | None, duration: str = "", favorite: bool = False) -> None:
        self._pixmap = pixmap
        self._duration = duration
        self._favorite = favorite
        self.update()

    def set_favorite(self, favorite: bool) -> None:
        self._favorite = favorite
        self.update()

    def set_show_play(self, show: bool) -> None:
        self._show_play = show

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setRenderHints(
            QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.SmoothPixmapTransform
        )
        rect = QtCore.QRectF(self.rect())
        path = QtGui.QPainterPath()
        path.addRoundedRect(rect, self._radius_top, self._radius_top)
        if self._radius_bottom < self._radius_top:
            bottom = QtGui.QPainterPath()
            bottom.addRoundedRect(
                QtCore.QRectF(0, rect.height() / 2, rect.width(), rect.height() / 2),
                self._radius_bottom,
                self._radius_bottom,
            )
            bottom.addRect(QtCore.QRectF(0, rect.height() / 2, rect.width(), rect.height() / 4))
            path = path.united(bottom)
        painter.setClipPath(path)

        backdrop = QtGui.QLinearGradient(0, 0, rect.width(), rect.height())
        backdrop.setColorAt(0.0, QtGui.QColor("#15151b"))
        backdrop.setColorAt(1.0, QtGui.QColor("#0b0b0f"))
        painter.fillRect(rect, backdrop)

        if self._pixmap is not None and not self._pixmap.isNull():
            pw, ph = self._pixmap.width(), self._pixmap.height()
            ratio = max(rect.width() / pw, rect.height() / ph)
            src_w, src_h = rect.width() / ratio, rect.height() / ratio
            source = QtCore.QRectF((pw - src_w) / 2, (ph - src_h) / 2, src_w, src_h)
            painter.drawPixmap(rect, self._pixmap, source)
        else:
            glyph = icons.pixmap("film", "#33333d", 34)
            painter.drawPixmap(
                round((rect.width() - 34) / 2), round((rect.height() - 34) / 2), glyph
            )

        fade = QtGui.QLinearGradient(0, rect.height() * 0.55, 0, rect.height())
        fade.setColorAt(0.0, QtGui.QColor(0, 0, 0, 0))
        fade.setColorAt(1.0, QtGui.QColor(0, 0, 0, 170))
        painter.fillRect(rect, fade)

        if self._hover and self._show_play:
            painter.fillRect(rect, QtGui.QColor(0, 0, 0, 70))
            diameter = min(54.0, rect.height() * 0.42)
            center = rect.center()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(220, 38, 38, 240))
            painter.drawEllipse(center, diameter / 2, diameter / 2)
            glyph_size = int(diameter * 0.46)
            painter.drawPixmap(
                round(center.x() - glyph_size / 2 + 2),
                round(center.y() - glyph_size / 2),
                icons.pixmap("play", "#ffffff", glyph_size),
            )

        painter.setClipping(False)
        if self._duration:
            font = painter.font()
            font.setPixelSize(11)
            font.setBold(True)
            painter.setFont(font)
            metrics = QtGui.QFontMetrics(font)
            width = metrics.horizontalAdvance(self._duration) + 14
            pill = QtCore.QRectF(rect.width() - width - 9, rect.height() - 27, width, 19)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(0, 0, 0, 190))
            painter.drawRoundedRect(pill, 7, 7)
            painter.setPen(QtGui.QColor("#f4f4f6"))
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter.value, self._duration)
        if self._favorite:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(0, 0, 0, 170))
            painter.drawEllipse(QtCore.QRectF(9, 9, 26, 26))
            painter.drawPixmap(15, 15, icons.pixmap("star_filled", PALETTE["warning"], 14))


class ClipCard(QtWidgets.QFrame):
    clicked = QtCore.pyqtSignal(dict)
    activated = QtCore.pyqtSignal(dict)

    def __init__(self, clip: dict[str, Any], selected: bool = False, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.clip = clip
        self.setObjectName("clipCard")
        self.setProperty("selected", "true" if selected else "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(1, 1, 1, 0)
        outer.setSpacing(0)

        self.thumb = ThumbLabel(13, 0)
        self.thumb.set_content(
            load_thumbnail(str(clip.get("thumbnail_path") or "")),
            format_duration(float(clip.get("duration_sec") or 0.0)),
            bool(clip.get("favorite")),
        )
        outer.addWidget(self.thumb)

        body = QtWidgets.QVBoxLayout()
        body.setContentsMargins(13, 11, 13, 13)
        body.setSpacing(7)
        title = ElidedLabel(str(clip.get("filename", "")))
        title.setObjectName("clipTitle")
        title.setToolTip(str(clip.get("filename", "")))
        title.setFixedHeight(20)
        body.addWidget(title)

        badges = QtWidgets.QHBoxLayout()
        badges.setSpacing(6)
        game = QtWidgets.QLabel(_short(str(clip.get("game", "")), 20))
        game.setObjectName("badgeGame")
        trigger = QtWidgets.QLabel(_short(str(clip.get("trigger_type", "")), 18))
        trigger.setObjectName("badgeTrigger")
        badges.addWidget(game)
        badges.addWidget(trigger)
        badges.addStretch()
        body.addLayout(badges)

        width, height = int(clip.get("width") or 0), int(clip.get("height") or 0)
        parts = [f"{width}×{height}" if width and height else "", format_bytes(int(clip.get("size_bytes") or 0))]
        created = float(clip.get("created_at") or 0.0)
        if created:
            parts.append(format_ago(created))
        meta = QtWidgets.QLabel("  ·  ".join(p for p in parts if p))
        meta.setObjectName("clipMeta")
        body.addWidget(meta)
        outer.addLayout(body)

    def set_card_width(self, width: int) -> None:
        self.setFixedWidth(width)
        self.thumb.setFixedHeight(round((width - 2) * 9 / 16))

    def set_selected(self, selected: bool) -> None:
        value = "true" if selected else "false"
        if self.property("selected") != value:
            self.setProperty("selected", value)
            repolish(self)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.clip)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit(self.clip)
        super().mouseDoubleClickEvent(event)


class EmptyState(QtWidgets.QFrame):
    def __init__(self, icon_name: str, title: str, text: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("emptyState")
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(32, 40, 32, 40)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        glyph = QtWidgets.QLabel()
        glyph.setPixmap(icons.pixmap(icon_name, PALETTE["accent_hover"], 40, 1.6))
        glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        heading = QtWidgets.QLabel(title)
        heading.setObjectName("cardTitle")
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body = QtWidgets.QLabel(text)
        body.setObjectName("mutedText")
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.setFixedWidth(440)
        body.setMinimumHeight(body.heightForWidth(440))
        self.setMinimumHeight(280)
        layout.addWidget(glyph)
        layout.addWidget(heading)
        layout.addWidget(body, alignment=Qt.AlignmentFlag.AlignCenter)
        self._layout = layout

    def add_button(self, button: QtWidgets.QPushButton) -> None:
        self._layout.addSpacing(6)
        self._layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignCenter)


class ClipGrid(QtWidgets.QScrollArea):
    """Responsive grid of clip cards; resizes columns to the available width."""

    clip_selected = QtCore.pyqtSignal(dict)
    clip_activated = QtCore.pyqtSignal(dict)

    _MIN_CARD = 238
    _MAX_CARD = 340
    _GAP = 16

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._host = QtWidgets.QWidget()
        self._grid = QtWidgets.QGridLayout(self._host)
        self._grid.setContentsMargins(0, 0, 10, 12)
        self._grid.setSpacing(self._GAP)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.setWidget(self._host)
        self._cards: list[ClipCard] = []
        self._empty: EmptyState | None = None
        self._columns = 0
        self._card_width = 0

    def set_clips(self, clips: list[dict[str, Any]], selected_id: int | None, empty: EmptyState | None = None) -> None:
        for card in self._cards:
            self._grid.removeWidget(card)
            card.deleteLater()
        self._cards = []
        if self._empty is not None:
            self._grid.removeWidget(self._empty)
            self._empty.deleteLater()
            self._empty = None
        self._columns = 0
        if not clips:
            self._empty = empty
            if empty is not None:
                self._grid.addWidget(empty, 0, 0, 1, 1)
                self._grid.setColumnStretch(0, 1)
            return
        self._grid.setColumnStretch(0, 0)
        for clip in clips:
            card = ClipCard(clip, selected=selected_id is not None and int(clip["id"]) == selected_id)
            card.clicked.connect(self.clip_selected)
            card.activated.connect(self.clip_activated)
            self._cards.append(card)
        self._relayout()

    def set_selected(self, clip_id: int | None) -> None:
        for card in self._cards:
            card.set_selected(clip_id is not None and int(card.clip["id"]) == clip_id)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self) -> None:
        if not self._cards:
            return
        available = max(self._MIN_CARD, self.viewport().width() - 10)
        columns = max(1, (available + self._GAP) // (self._MIN_CARD + self._GAP))
        width = min(self._MAX_CARD, (available - (columns - 1) * self._GAP) // columns)
        if columns == self._columns and width == self._card_width:
            return
        if columns != self._columns:
            for card in self._cards:
                self._grid.removeWidget(card)
            for index, card in enumerate(self._cards):
                self._grid.addWidget(card, index // columns, index % columns)
        for card in self._cards:
            card.set_card_width(width)
        self._columns, self._card_width = columns, width


class Toast(QtWidgets.QFrame):
    """Transient message that floats over the window and fades out on its own."""

    def __init__(self, parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("toast")
        self.setProperty("kind", "info")
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(16, 12, 18, 12)
        row.setSpacing(11)
        self._icon = QtWidgets.QLabel()
        self._icon.setFixedSize(20, 20)
        self._text = QtWidgets.QLabel()
        self._text.setObjectName("toastText")
        self._text.setWordWrap(True)
        self._text.setMaximumWidth(520)
        row.addWidget(self._icon)
        row.addWidget(self._text, 1)

        self._effect = QtWidgets.QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)
        self._fade = QtCore.QPropertyAnimation(self._effect, b"opacity", self)
        self._fade.setDuration(180)
        self._fade.finished.connect(self._after_fade)
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._fade_out)
        parent.installEventFilter(self)
        self.hide()

    def show_message(self, text: str, kind: str = "info", duration_ms: int = 3800) -> None:
        glyph, color = {
            "success": ("check", PALETTE["success"]),
            "error": ("alert", PALETTE["accent_hover"]),
        }.get(kind, ("bolt", PALETTE["accent_text"]))
        self.setProperty("kind", kind)
        repolish(self)
        self._icon.setPixmap(icons.pixmap(glyph, color, 20, 2.1))
        self._text.setText(text)
        self._text.setFixedWidth(min(520, self._text.fontMetrics().horizontalAdvance(text) + 24))
        self.layout().activate()
        self.adjustSize()
        self._reposition()
        self.raise_()
        self.show()
        self._fade.stop()
        self._fade.setStartValue(self._effect.opacity())
        self._fade.setEndValue(1.0)
        self._fade.start()
        self._timer.start(max(1200, duration_ms))

    def _fade_out(self) -> None:
        self._fade.stop()
        self._fade.setStartValue(self._effect.opacity())
        self._fade.setEndValue(0.0)
        self._fade.start()

    def _after_fade(self) -> None:
        if self._effect.opacity() <= 0.01:
            self.hide()

    def _reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.move((parent.width() - self.width()) // 2, parent.height() - self.height() - 28)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802
        if watched is self.parentWidget() and event.type() == QtCore.QEvent.Type.Resize and self.isVisible():
            self._reposition()
        return super().eventFilter(watched, event)


class SettingsCard(QtWidgets.QFrame):
    """Titled card that stacks setting rows separated by hairlines."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        icon_name: str | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self._layout = QtWidgets.QVBoxLayout(self)
        self._layout.setContentsMargins(22, 18, 22, 6)
        self._layout.setSpacing(0)
        header = QtWidgets.QHBoxLayout()
        header.setSpacing(12)
        if icon_name:
            glyph = QtWidgets.QLabel()
            glyph.setPixmap(icons.pixmap(icon_name, PALETTE["accent_hover"], 20, 2.0))
            glyph.setFixedWidth(22)
            header.addWidget(glyph, alignment=Qt.AlignmentFlag.AlignTop)
        titles = QtWidgets.QVBoxLayout()
        titles.setSpacing(2)
        heading = QtWidgets.QLabel(title)
        heading.setObjectName("cardTitle")
        titles.addWidget(heading)
        if subtitle:
            sub = QtWidgets.QLabel(subtitle)
            sub.setObjectName("mutedText")
            sub.setWordWrap(True)
            titles.addWidget(sub)
        header.addLayout(titles, 1)
        self._layout.addLayout(header)
        self._layout.addSpacing(8)
        self._rows = 0

    def add_row(self, row: QtWidgets.QWidget) -> None:
        if self._rows:
            self._layout.addWidget(separator())
        self._layout.addWidget(row)
        self._rows += 1


def setting_row(
    title: str,
    hint: str = "",
    control: QtWidgets.QWidget | None = None,
    *,
    control_width: int = 0,
) -> QtWidgets.QWidget:
    """A label + optional hint on the left and its control on the right."""
    row = QtWidgets.QWidget()
    layout = QtWidgets.QHBoxLayout(row)
    layout.setContentsMargins(0, 13, 0, 13)
    layout.setSpacing(24)
    text = QtWidgets.QVBoxLayout()
    text.setSpacing(3)
    title_label = QtWidgets.QLabel(title)
    title_label.setObjectName("settingTitle")
    text.addWidget(title_label)
    hint_label = QtWidgets.QLabel(hint)
    hint_label.setObjectName("settingHint")
    hint_label.setWordWrap(True)
    hint_label.setVisible(bool(hint))
    text.addWidget(hint_label)
    layout.addLayout(text, 1)
    if control is not None:
        if control_width:
            control.setFixedWidth(control_width)
        layout.addWidget(control, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    row.title_label = title_label  # type: ignore[attr-defined]
    row.hint_label = hint_label  # type: ignore[attr-defined]
    return row


class ShortcutRow(QtWidgets.QWidget):
    """One configurable hotkey: label, status chip, explanation, and a key-sequence recorder."""

    changed = QtCore.pyqtSignal()

    def __init__(self, action: str, title: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.action = action
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 12, 0, 12)
        layout.setSpacing(16)
        text = QtWidgets.QVBoxLayout()
        text.setSpacing(3)
        head = QtWidgets.QHBoxLayout()
        head.setSpacing(10)
        title_label = QtWidgets.QLabel(title)
        title_label.setObjectName("settingTitle")
        self.chip = QtWidgets.QLabel("")
        self.chip.setObjectName("statusChip")
        head.addWidget(title_label)
        head.addWidget(self.chip)
        head.addStretch()
        text.addLayout(head)
        self.hint = QtWidgets.QLabel("")
        self.hint.setObjectName("settingHint")
        self.hint.setWordWrap(True)
        text.addWidget(self.hint)
        layout.addLayout(text, 1)
        self.edit = QtWidgets.QKeySequenceEdit()
        self.edit.setMaximumSequenceLength(1)
        self.edit.setClearButtonEnabled(True)
        self.edit.setFixedWidth(210)
        self.edit.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.edit.keySequenceChanged.connect(lambda _seq: self.changed.emit())
        layout.addWidget(self.edit, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def sequence(self) -> str:
        return self.edit.keySequence().toString(QtGui.QKeySequence.SequenceFormat.PortableText).strip()

    def set_sequence(self, text: str) -> None:
        self.edit.blockSignals(True)
        self.edit.setKeySequence(QtGui.QKeySequence(text, QtGui.QKeySequence.SequenceFormat.PortableText))
        self.edit.blockSignals(False)

    def set_status(self, state: str, chip_text: str, hint: str = "", *, warn: bool = False) -> None:
        self.chip.setText(chip_text)
        self.chip.setProperty("state", state)
        repolish(self.chip)
        self.chip.setVisible(bool(chip_text))
        self.hint.setText(hint)
        self.hint.setObjectName("warnText" if warn else "settingHint")
        repolish(self.hint)
        self.hint.setVisible(bool(hint))


class SegmentBar(QtWidgets.QFrame):
    """Pill-style tab selector."""

    changed = QtCore.pyqtSignal(int)

    def __init__(self, labels: list[str], parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("segmentBar")
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(4, 4, 4, 4)
        row.setSpacing(2)
        self._group = QtWidgets.QButtonGroup(self)
        self._group.setExclusive(True)
        for index, label in enumerate(labels):
            button = QtWidgets.QPushButton(label)
            button.setObjectName("segment")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self._group.addButton(button, index)
            row.addWidget(button, 1)
        self._group.idClicked.connect(self.changed)
        first = self._group.button(0)
        if first:
            first.setChecked(True)

    def set_index(self, index: int) -> None:
        button = self._group.button(index)
        if button:
            button.setChecked(True)
            self.changed.emit(index)


class ChipBar(QtWidgets.QScrollArea):
    """Horizontally scrolling row of filter pills."""

    selected = QtCore.pyqtSignal(str)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(42)
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._host = QtWidgets.QWidget()
        self._row = QtWidgets.QHBoxLayout(self._host)
        self._row.setContentsMargins(0, 3, 0, 3)
        self._row.setSpacing(8)
        self.setWidget(self._host)
        self._group: QtWidgets.QButtonGroup | None = None

    def set_options(self, options: list[tuple[str, str]], current: str) -> None:
        while self._row.count():
            item = self._row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if self._group is not None:
            self._group.deleteLater()
        self._group = QtWidgets.QButtonGroup(self)
        self._group.setExclusive(True)
        for key, label in options:
            chip = QtWidgets.QPushButton(label)
            chip.setObjectName("chip")
            chip.setCheckable(True)
            chip.setChecked(key == current)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _checked=False, k=key: self.selected.emit(k))
            self._group.addButton(chip)
            self._row.addWidget(chip)
        self._row.addStretch()

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        bar = self.horizontalScrollBar()
        bar.setValue(bar.value() - event.angleDelta().y() // 2)
        event.accept()


class StatCard(QtWidgets.QFrame):
    """Overview tile: caption, a status dot, a headline value and a one-line explanation."""

    def __init__(self, caption: str, icon_name: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("statCard")
        self.setProperty("kind", "off")
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 15)
        layout.setSpacing(5)
        head = QtWidgets.QHBoxLayout()
        head.setSpacing(8)
        glyph = QtWidgets.QLabel()
        glyph.setPixmap(icons.pixmap(icon_name, PALETTE["text_muted"], 15, 2.0))
        label = QtWidgets.QLabel(caption.upper())
        label.setObjectName("cardCaption")
        self.dot = StatusDot(8)
        head.addWidget(glyph)
        head.addWidget(label)
        head.addStretch()
        head.addWidget(self.dot)
        layout.addLayout(head)
        self.value = QtWidgets.QLabel("—")
        self.value.setObjectName("statValue")
        self.detail = QtWidgets.QLabel("")
        self.detail.setObjectName("statDetail")
        self.detail.setWordWrap(True)
        self.detail.setMinimumHeight(30)
        self.detail.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.value)
        layout.addWidget(self.detail)

    def set_content(self, headline: str, detail: str, kind: str) -> None:
        self.value.setText(headline)
        self.detail.setText(detail)
        self.detail.setToolTip(detail)
        self.dot.set_kind(kind)
        if self.property("kind") != kind:
            self.setProperty("kind", kind)
            repolish(self)
