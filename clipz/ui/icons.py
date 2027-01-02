"""Stroke icon set rendered from inline SVG so the UI stays crisp on any display scale."""

from __future__ import annotations

from PyQt6 import QtCore, QtGui, QtSvg

# 24x24 viewBox bodies; stroke/fill colors are applied by the wrapper in `_svg`.
_BODIES: dict[str, str] = {
    "home": '<path d="M3.5 11L12 3.8 20.5 11"/><path d="M5.8 9.5V20h12.4V9.5"/><path d="M10 20v-5.5h4V20"/>',
    "clips": '<rect x="2.8" y="6.5" width="14" height="13.5" rx="2.6"/><path d="M7.5 3h10.2a3.5 3.5 0 0 1 3.5 3.5V15"/><path d="M8 10.6v5.3l4.6-2.65z" fill="currentColor"/>',
    "more": '<path d="M5 12h.01M12 12h.01M19 12h.01" stroke-width="3.4"/>',
    "library": '<rect x="3" y="3" width="7.5" height="7.5" rx="2"/><rect x="13.5" y="3" width="7.5" height="7.5" rx="2"/>'
    '<rect x="3" y="13.5" width="7.5" height="7.5" rx="2"/><rect x="13.5" y="13.5" width="7.5" height="7.5" rx="2"/>',
    "settings": '<path d="M4 6h8M16 6h4M4 12h3M11 12h9M4 18h9M17 18h3"/>'
    '<circle cx="14" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="15" cy="18" r="2"/>',
    "pulse": '<path d="M3 12h4l3-7 4 14 3-7h4"/>',
    "record": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="3.5" fill="currentColor"/>',
    "play": '<path d="M7 4.5v15l12-7.5z" fill="currentColor"/>',
    "save": '<path d="M12 3v12M7 10.5l5 5 5-5M4 20h16"/>',
    "camera": '<rect x="3" y="7" width="18" height="13" rx="3"/><circle cx="12" cy="13.5" r="3.5"/><path d="M8.5 7l1.5-3h4l1.5 3"/>',
    "star": '<path d="M12 3l2.7 5.8 6.3.7-4.7 4.3 1.3 6.2L12 16.8 6.4 20l1.3-6.2L3 9.5l6.3-.7z"/>',
    "star_filled": '<path d="M12 3l2.7 5.8 6.3.7-4.7 4.3 1.3 6.2L12 16.8 6.4 20l1.3-6.2L3 9.5l6.3-.7z" fill="currentColor"/>',
    "trash": '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/>',
    "folder": '<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2.5h8.5A1.5 1.5 0 0 1 21 9v9.5a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5z"/>',
    "scissors": '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M8.5 7.8L20 18M8.5 16.2L20 6"/>',
    "search": '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/>',
    "refresh": '<path d="M20 11a8 8 0 1 0-2.3 6.1"/><path d="M20 4v7h-7"/>',
    "bolt": '<path d="M13 2.5L4.5 13.5H11l-1 8 8.5-11H12z"/>',
    "keyboard": '<rect x="2.5" y="6" width="19" height="12" rx="3"/><path d="M6.5 10h.01M10 10h.01M14 10h.01M17.5 10h.01M7.5 14h9"/>',
    "drive": '<rect x="3" y="13" width="18" height="7" rx="2.5"/><path d="M5.5 13L8 4.5h8l2.5 8.5"/><path d="M7 16.5h.01"/>',
    "gamepad": '<rect x="2" y="7.5" width="20" height="11" rx="5.5"/><path d="M7 10.5v5M4.5 13h5"/><path d="M15.5 12h.01M18 14h.01"/>',
    "video": '<rect x="2.5" y="6" width="13" height="12" rx="3"/><path d="M15.5 10.5l6-3v9l-6-3z"/>',
    "check": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    "alert": '<path d="M12 3.5l9.5 16.5h-19z"/><path d="M12 10v4.5M12 17.5h.01"/>',
    "close": '<path d="M5.5 5.5l13 13M18.5 5.5l-13 13"/>',
    "x": '<path d="M6 6l12 12M18 6L6 18"/>',
    "bookmark": '<path d="M6.5 3.5h11v17l-5.5-4-5.5 4z"/>',
    "bell": '<path d="M6 16.5V11a6 6 0 0 1 12 0v5.5l1.8 2H4.2z"/><path d="M10 21h4"/>',
    "mic": '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3"/>',
    "power": '<path d="M12 3v9"/><path d="M6.4 6.8a8 8 0 1 0 11.2 0"/>',
    "film": '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M8 4v16M16 4v16M3 9h5M3 15h5M16 9h5M16 15h5"/>',
    "monitor": '<rect x="3" y="4" width="18" height="12" rx="2.5"/><path d="M9 20h6M12 16v4"/>',
    "tag": '<path d="M3.5 12.5V4.5h8l9 9-8 8z"/><circle cx="8" cy="9" r="1.2"/>',
    "pause": '<rect x="6" y="5" width="4" height="14" rx="1.2" fill="currentColor"/><rect x="14" y="5" width="4" height="14" rx="1.2" fill="currentColor"/>',
    "step_back": '<path d="M6 5v14"/><path d="M19 5.5v13L9 12z" fill="currentColor"/>',
    "step_forward": '<path d="M18 5v14"/><path d="M5 5.5v13L15 12z" fill="currentColor"/>',
    "volume": '<path d="M4 9v6h4l5 4V5L8 9z"/><path d="M16.5 8.5a5 5 0 0 1 0 7M19 6a8.5 8.5 0 0 1 0 12"/>',
    "mute": '<path d="M4 9v6h4l5 4V5L8 9z"/><path d="M17 9.5l5 5M22 9.5l-5 5"/>',
    "loop": '<path d="M17 3l4 4-4 4"/><path d="M3 11V9a3 3 0 0 1 3-3h15"/><path d="M7 21l-4-4 4-4"/><path d="M21 13v2a3 3 0 0 1-3 3H3"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5h.01"/>',
    "plus": '<path d="M12 4.5v15M4.5 12h15"/>',
    "back": '<path d="M20.5 12H4M11 4.5L3.5 12l7.5 7.5"/>',
    "chevron_left": '<path d="M15 4.5L7.5 12l7.5 7.5"/>',
    "chevron_right": '<path d="M9 4.5l7.5 7.5L9 19.5"/>',
    "chevron_down": '<path d="M4.5 9l7.5 7.5L19.5 9"/>',
    "chevron_up": '<path d="M4.5 15.5L12 8l7.5 7.5"/>',
    "gear": '<circle cx="12" cy="12" r="3.2"/><path d="M10.2 2.8h3.6l.5 2.7 1.9.8 2.3-1.6 2.5 2.6-1.5 2.2.8 2 2.7.5v3.5l-2.7.5-.8 1.9 1.6 2.3-2.6 2.5-2.2-1.6-2 .8-.5 2.7h-3.6l-.5-2.7-1.9-.8-2.3 1.6-2.5-2.6 1.6-2.2-.9-2-2.7-.5v-3.5l2.7-.5.9-1.9-1.6-2.3 2.5-2.5 2.3 1.6 1.9-.9z"/>',
    "next": '<path d="M5.5 4.5v15L16 12z" fill="currentColor"/><path d="M19 4.5v15"/>',
    "previous": '<path d="M18.5 4.5v15L8 12z" fill="currentColor"/><path d="M5 4.5v15"/>',
    "replay": '<path d="M4 12a8 8 0 1 0 2.4-5.7"/><path d="M3.5 3.5v5h5"/>',
    "fullscreen": '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
    "episodes": '<path d="M7 4h13v10"/><rect x="3" y="8" width="13" height="11.5" rx="1"/>',
    "external": '<path d="M13.5 4H20v6.5M20 4l-9 9"/><path d="M17.5 13.5V20H4V6.5h6.5"/>',
    "edit": '<path d="M4 20l1-4.5L16.5 4l3.5 3.5L8.5 19z"/><path d="M14 6.5l3.5 3.5"/>',
    "clock30": '<path d="M4 12a8 8 0 1 0 2.4-5.7"/><path d="M3.5 3.5v5h5"/><path d="M12 8v4.5l3 1.8"/>',
    "back5": '<path d="M4 12.5a8 8 0 1 0 2.4-5.7"/><path d="M3.5 4v5h5"/><path d="M14 9.6h-3.2l-.4 3c.5-.4 1-.5 1.6-.5 1.3 0 2.2.9 2.2 2.1s-1 2.2-2.3 2.2c-.9 0-1.6-.3-2.1-1" stroke-width="1.5"/>',
    "forward5": '<path d="M20 12.5a8 8 0 1 1-2.4-5.7"/><path d="M20.5 4v5h-5"/><path d="M14 9.6h-3.2l-.4 3c.5-.4 1-.5 1.6-.5 1.3 0 2.2.9 2.2 2.1s-1 2.2-2.3 2.2c-.9 0-1.6-.3-2.1-1" stroke-width="1.5"/>',
    "windowed": '<path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="1.5" fill="currentColor"/>',
    "wave": '<path d="M3 12h2M7 8v8M11 5v14M15 9v6M19 7v10M22 12h-1"/>',
    "text": '<path d="M5 7.5V5h14v2.5M12 5v14M9 19h6"/>',
    "crop": '<path d="M6.5 2.5v15h15"/><path d="M2.5 6.5h15v15"/>',
    "export": '<path d="M12 15.5V3.5M7 8l5-5 5 5"/><path d="M5 13v7.5h14V13"/>',
    "undo": '<path d="M8.5 5L4 9.5 8.5 14"/><path d="M4.5 9.5H15a5 5 0 0 1 0 10h-4"/>',
    "redo": '<path d="M15.5 5L20 9.5 15.5 14"/><path d="M19.5 9.5H9a5 5 0 0 0 0 10h4"/>',
    "split": '<path d="M12 3v18"/><path d="M8.5 7H3.5v10h5M15.5 7h5v10h-5"/>',
    "music": '<path d="M9 17.5V5l11-2v12.5"/><circle cx="6.3" cy="17.5" r="2.7"/><circle cx="17.3" cy="15.5" r="2.7"/>',
    "copy": '<rect x="8.5" y="8.5" width="12" height="12" rx="2.5"/><path d="M15.5 5.5V5A1.5 1.5 0 0 0 14 3.5H5A1.5 1.5 0 0 0 3.5 5v9A1.5 1.5 0 0 0 5 15.5h.5"/>',
    "minus": '<path d="M5 12h14"/>',
    "from_here": '<path d="M5 4.5v15"/><path d="M9.5 12H20M15.5 7.5L20 12l-4.5 4.5"/>',
    "until_here": '<path d="M19 4.5v15"/><path d="M4 12h10.5M10 7.5l4.5 4.5L10 16.5"/>',
    "slow": '<circle cx="12" cy="13" r="8"/><path d="M12 8.5V13l-3 2.5M9.5 2.5h5"/>',
    "session": '<rect x="3.5" y="4.5" width="17" height="11" rx="2.5"/><path d="M6.5 19.5h11"/><path d="M10.5 7.6v4.8l4-2.4z" fill="currentColor" stroke="none"/>',
}

_cache: dict[tuple[str, str, int, float, float], QtGui.QPixmap] = {}


def _svg(name: str, color: str, stroke: float) -> bytes:
    body = _BODIES[name].replace("currentColor", color)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" '
        f'stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
    ).encode("utf-8")


def _device_ratio() -> float:
    screen = QtGui.QGuiApplication.primaryScreen()
    return max(1.0, float(screen.devicePixelRatio())) if screen else 1.0


def pixmap(name: str, color: str = "#f4f5f7", size: int = 20, stroke: float = 1.9) -> QtGui.QPixmap:
    ratio = _device_ratio()
    key = (name, color, size, ratio, stroke)
    cached = _cache.get(key)
    if cached is not None:
        return cached
    side = max(1, round(size * ratio))
    image = QtGui.QImage(side, side, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QtCore.Qt.GlobalColor.transparent)
    if name in _BODIES:
        renderer = QtSvg.QSvgRenderer(_svg(name, color, stroke))
        painter = QtGui.QPainter(image)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        renderer.render(painter, QtCore.QRectF(0, 0, side, side))
        painter.end()
    result = QtGui.QPixmap.fromImage(image)
    result.setDevicePixelRatio(ratio)
    _cache[key] = result
    return result


def icon(name: str, color: str = "#f4f5f7", size: int = 20, checked_color: str | None = None, *, gap: int = 0) -> QtGui.QIcon:
    """A QIcon with a muted disabled variant and, optionally, a distinct checked (selected) color.

    Qt always puts 4 px between an icon and the words of a button. `gap` adds to that: the icon is so much wider,
    and the button's icon size has to be too.
    """

    def drawn(ink: str) -> QtGui.QPixmap:
        picture = pixmap(name, ink, size)
        if not gap:
            return picture
        ratio = picture.devicePixelRatio()
        wide = QtGui.QPixmap(round((size + gap) * ratio), picture.height())
        wide.setDevicePixelRatio(ratio)
        wide.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(wide)
        painter.drawPixmap(0, 0, picture)
        painter.end()
        return wide

    result = QtGui.QIcon()
    result.addPixmap(drawn(color), QtGui.QIcon.Mode.Normal, QtGui.QIcon.State.Off)
    result.addPixmap(drawn("#5d616a"), QtGui.QIcon.Mode.Disabled, QtGui.QIcon.State.Off)
    if checked_color:
        result.addPixmap(drawn(checked_color), QtGui.QIcon.Mode.Normal, QtGui.QIcon.State.On)
    return result
