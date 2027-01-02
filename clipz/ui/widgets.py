"""Reusable, custom-painted widgets for the Clipz desktop app."""

from __future__ import annotations

from PyQt6 import QtCore, QtGui, QtWidgets

from ..theme import PALETTE
from . import icons, motion

Qt = QtCore.Qt


def repolish(widget: QtWidgets.QWidget) -> None:
    """Re-evaluate stylesheet rules after a dynamic property changed."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def quiet_focus(root: QtWidgets.QWidget) -> None:
    """Buttons take focus from the Tab key only, so a mouse click never leaves a focus ring behind."""
    for button in root.findChildren(QtWidgets.QAbstractButton):
        if button.focusPolicy() == Qt.FocusPolicy.StrongFocus:
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)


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


class ToggleSwitch(QtWidgets.QAbstractButton):
    """Animated on/off switch."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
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
        self._animation.setDuration(motion.ms(150))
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
        track = _mix(QtGui.QColor(PALETTE["control_hover"]), QtGui.QColor(PALETTE["text_primary"]), self._offset)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(rect, radius, radius)
        knob = rect.height() - 6
        x = rect.left() + 3 + self._offset * (rect.width() - 6 - knob)
        painter.setBrush(_mix(QtGui.QColor(PALETTE["text_secondary"]), QtGui.QColor(PALETTE["bg_chrome"]), self._offset))
        painter.drawEllipse(QtCore.QRectF(x, rect.top() + 3, knob, knob))
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QtGui.QPen(QtGui.QColor(PALETTE["text_primary"]), 2))
            painter.drawRoundedRect(rect, radius, radius)
            painter.setPen(QtGui.QPen(QtGui.QColor(PALETTE["bg_base"]), 1.5))
            painter.drawRoundedRect(rect.adjusted(1.8, 1.8, -1.8, -1.8), radius - 1.8, radius - 1.8)


class StatusDot(QtWidgets.QWidget):
    """Small status light."""

    _COLORS = {
        "ok": PALETTE["success"],
        "warn": PALETTE["warning"],
        "error": PALETTE["accent_hover"],
        "off": "#7d7d7d",
    }

    def __init__(self, diameter: int = 9, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._diameter = diameter
        self._kind = "off"
        self.setFixedSize(diameter + 4, diameter + 4)

    @classmethod
    def color(cls, kind: str) -> str:
        return cls._COLORS.get(kind, cls._COLORS["off"])

    def set_kind(self, kind: str) -> None:
        if kind != self._kind:
            self._kind = kind
            self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        center = QtCore.QPointF(self.width() / 2, self.height() / 2)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(self.color(self._kind)))
        painter.drawEllipse(center, self._diameter / 2, self._diameter / 2)


class ElidedLabel(QtWidgets.QLabel):
    """Single-line label that truncates with an ellipsis instead of forcing the layout wider."""

    def minimumSizeHint(self) -> QtCore.QSize:  # noqa: N802
        return QtCore.QSize(24, super().minimumSizeHint().height())

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # noqa: N802
        painter = QtGui.QPainter(self)
        painter.setPen(self.palette().color(QtGui.QPalette.ColorRole.WindowText))
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        painter.drawText(self.rect(), self.alignment().value, text)


class EmptyState(QtWidgets.QFrame):
    def __init__(self, icon_name: str, title: str, text: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("emptyState")
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(32, 40, 32, 40)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        glyph = QtWidgets.QLabel()
        glyph.setPixmap(icons.pixmap(icon_name, "#808080", 40, 1.6))
        glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        heading = ElidedLabel(title)  # it can quote a search of any length
        heading.setToolTip(title)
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
        glyph = {"success": "check", "error": "alert"}.get(kind, "info")
        self.setProperty("kind", kind)
        repolish(self)
        colour = {"success": "success", "error": "accent_hover"}.get(kind, "text_secondary")
        self._icon.setPixmap(icons.pixmap(glyph, PALETTE[colour], 20, 2.2))
        self._text.setText(text)
        self._text.setFixedWidth(min(520, self._text.fontMetrics().horizontalAdvance(text) + 24))
        self.layout().activate()
        self.adjustSize()
        self._reposition()
        self.raise_()
        self.show()
        self._fade.stop()
        self._fade.setDuration(motion.ms(180))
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


class Number(QtWidgets.QSpinBox):
    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        event.ignore()


class Decimal(QtWidgets.QDoubleSpinBox):
    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        event.ignore()


class SettingsCard(QtWidgets.QFrame):
    """Titled group that stacks setting rows separated by hairlines."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self._layout = QtWidgets.QVBoxLayout(self)
        self._layout.setContentsMargins(22, 20, 22, 8)
        self._layout.setSpacing(0)
        header = QtWidgets.QHBoxLayout()
        titles = QtWidgets.QVBoxLayout()
        titles.setSpacing(4)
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
        self.edit.setFixedWidth(250)  # room for four modifiers and a long key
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


class Slider(QtWidgets.QSlider):
    """A slider that jumps to where you click and leaves the wheel to the page it is on."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:  # noqa: N802
        event.ignore()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            share = (event.position().x() - 7) / max(1, self.width() - 14)
            self.setValue(round(self.minimum() + share * (self.maximum() - self.minimum())))
        super().mousePressEvent(event)  # the handle is under the pointer now, so dragging goes on from here

    def event(self, event: QtCore.QEvent) -> bool:
        if event.type() == QtCore.QEvent.Type.ShortcutOverride and isinstance(event, QtGui.QKeyEvent):
            if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End):
                event.accept()  # while it has the focus, the arrow keys belong to the slider
                return True
        return super().event(event)


class SegmentBar(QtWidgets.QFrame):
    """A few choices side by side, of which one is on."""

    changed = QtCore.pyqtSignal(int)

    def __init__(self, labels: list[str], parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("segmentBar")
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)
        self._group = QtWidgets.QButtonGroup(self)
        self._group.setExclusive(True)
        for index, label in enumerate(labels):
            button = QtWidgets.QPushButton(label)
            button.setObjectName("segment")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            self._group.addButton(button, index)
            row.addWidget(button, 1)
        self._group.idClicked.connect(self.changed)
        first = self._group.button(0)
        if first:
            first.setChecked(True)

    def set_index(self, index: int) -> None:
        """Show another choice. Only the user's own clicks emit `changed`."""
        button = self._group.button(index)
        if button:
            button.setChecked(True)

    def index(self) -> int:
        return self._group.checkedId()
