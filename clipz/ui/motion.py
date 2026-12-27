"""One switch for movement, so "Animations" off in Settings really means none."""

from __future__ import annotations

from typing import Any, Callable

from PyQt6 import QtCore, QtGui, QtWidgets

from .. import sysinfo

_enabled = True

OUT = QtCore.QEasingCurve.Type.OutCubic
IN_OUT = QtCore.QEasingCurve.Type.InOutCubic


def set_enabled(enabled: bool) -> None:
    global _enabled
    _enabled = bool(enabled)


def enabled() -> bool:
    return _enabled


def system_prefers_less() -> bool:
    """True when animations are switched off for the whole system."""
    if sysinfo.IS_WINDOWS:
        import ctypes

        shown = ctypes.c_int(1)
        spi_get_client_area_animation = 0x1042
        ok = ctypes.windll.user32.SystemParametersInfoW(spi_get_client_area_animation, 0, ctypes.byref(shown), 0)  # type: ignore[attr-defined]
        return bool(ok) and not shown.value
    kde = QtCore.QSettings(
        QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.StandardLocation.GenericConfigLocation) + "/kdeglobals",
        QtCore.QSettings.Format.IniFormat,
    )
    try:
        return float(str(kde.value("KDE/AnimationDurationFactor", 1.0))) <= 0.0
    except ValueError:
        return False


def ms(duration: int) -> int:
    return duration if _enabled else 0


def animate(
    owner: QtCore.QObject,
    start: Any,
    end: Any,
    duration: int,
    step: Callable[[Any], None],
    done: Callable[[], None] | None = None,
    curve: QtCore.QEasingCurve.Type = OUT,
) -> QtCore.QVariantAnimation | None:
    """Run `step` from `start` to `end`. With animations off it jumps to the end and returns None."""
    if ms(duration) <= 0:
        step(end)
        if done is not None:
            done()
        return None
    animation = QtCore.QVariantAnimation(owner)
    animation.setStartValue(start)
    animation.setEndValue(end)
    animation.setDuration(duration)
    animation.setEasingCurve(curve)
    animation.valueChanged.connect(step)
    if done is not None:
        animation.finished.connect(done)
    animation.start(QtCore.QAbstractAnimation.DeletionPolicy.KeepWhenStopped)
    return animation


class Glide(QtCore.QObject):
    """Eases a scroll bar to where the mouse wheel wants it instead of jumping in steps."""

    def __init__(self, bar: QtWidgets.QScrollBar) -> None:
        super().__init__(bar)
        self._bar = bar
        self._animation: QtCore.QVariantAnimation | None = None
        self._target = 0

    def _running(self) -> bool:
        return self._animation is not None and self._animation.state() == QtCore.QAbstractAnimation.State.Running

    def stop(self) -> None:
        if self._animation is not None:
            self._animation.stop()

    def goal(self) -> int:
        return self._target if self._running() else self._bar.value()

    def to(self, value: float, duration: int = 320) -> None:
        target = max(self._bar.minimum(), min(round(value), self._bar.maximum()))
        self.stop()
        self._target = target
        self._animation = animate(self, self._bar.value(), target, duration, self._bar.setValue)

    def wheel(self, event: QtGui.QWheelEvent, page: int) -> None:
        """Apply a wheel event. Touchpads already scroll smoothly, so they move the bar directly."""
        pixels, angle = event.pixelDelta(), event.angleDelta()
        if not pixels.isNull() and event.phase() != QtCore.Qt.ScrollPhase.NoScrollPhase:
            self.stop()
            self._bar.setValue(self._bar.value() - pixels.y())
        else:
            step = max(90.0, min(page * 0.16, 170.0))
            self.to(self.goal() - angle.y() / 120.0 * step, 260)
        event.accept()
