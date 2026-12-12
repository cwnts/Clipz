"""Black & Dark Red design system (QSS + SVG app icon) for Clipz."""

from __future__ import annotations

from string import Template

PALETTE = {
    "bg_base": "#0a0a0d",
    "bg_sidebar": "#0e0e12",
    "bg_surface": "#131318",
    "bg_elevated": "#1a1a21",
    "bg_hover": "#21212a",
    "border": "#25252e",
    "border_soft": "#1c1c24",
    "border_strong": "#34343f",
    "accent": "#dc2626",
    "accent_hover": "#ef4444",
    "accent_pressed": "#b91c1c",
    "accent_deep": "#7f1d1d",
    "accent_soft": "#2a1014",
    "accent_text": "#fca5a5",
    "text_primary": "#f4f4f6",
    "text_secondary": "#a3a3b0",
    "text_muted": "#6c6c7a",
    "success": "#34d399",
    "warning": "#fbbf24",
}

CLIPZ_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">
  <defs>
    <linearGradient id="bgGrad" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#18181f"/>
      <stop offset="100%" stop-color="#09090b"/>
    </linearGradient>
    <linearGradient id="redGrad" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#ef4444"/>
      <stop offset="55%" stop-color="#b91c1c"/>
      <stop offset="100%" stop-color="#7f1d1d"/>
    </linearGradient>
  </defs>
  <rect x="6" y="6" width="116" height="116" rx="26" fill="url(#bgGrad)" stroke="#7f1d1d" stroke-width="4"/>
  <circle cx="64" cy="64" r="38" fill="none" stroke="url(#redGrad)" stroke-width="7"/>
  <polygon points="55,46 86,64 55,82" fill="#f3f4f6"/>
  <circle cx="96" cy="30" r="8" fill="#ef4444"/>
</svg>
"""

_QSS = Template(
    """
* {
    font-family: "Inter", "Noto Sans", "Cantarell", "Segoe UI", sans-serif;
    font-size: 13px;
    outline: none;
}

QWidget {
    background: transparent;
    color: $text_primary;
}

QMainWindow, QDialog {
    background-color: $bg_base;
}

QToolTip {
    background-color: $bg_elevated;
    color: $text_primary;
    border: 1px solid $border_strong;
    padding: 5px 8px;
}

/* ---------- Sidebar ---------- */

QFrame#sidebar {
    background-color: $bg_sidebar;
    border-right: 1px solid $border_soft;
}

QLabel#brandTitle {
    font-size: 20px;
    font-weight: 800;
    color: $text_primary;
}

QLabel#brandVersion {
    color: $text_muted;
    font-size: 11px;
}

QFrame#sideStatus {
    background-color: $bg_surface;
    border: 1px solid $border;
    border-radius: 12px;
}

QLabel#sideStatusTitle {
    font-weight: 700;
    font-size: 13px;
}

QLabel#sideStatusDetail {
    color: $text_secondary;
    font-size: 11px;
}

QPushButton#navButton {
    background-color: transparent;
    color: $text_secondary;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 10px;
    text-align: left;
    padding: 10px 12px 10px 12px;
    font-size: 14px;
    font-weight: 600;
}

QPushButton#navButton:hover {
    background-color: $bg_elevated;
    color: $text_primary;
}

QPushButton#navButton:checked {
    background-color: $accent_soft;
    color: #ffffff;
    border-left: 3px solid $accent_hover;
    border-top-left-radius: 3px;
    border-bottom-left-radius: 3px;
}

QLabel#sectionCaption {
    color: $text_muted;
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 1.4px;
}

/* ---------- Typography ---------- */

QLabel#pageTitle {
    font-size: 26px;
    font-weight: 800;
    color: #ffffff;
}

QLabel#pageSubtitle, QLabel#mutedText {
    color: $text_secondary;
    font-size: 12px;
}

QLabel#cardTitle {
    font-size: 15px;
    font-weight: 700;
    color: #ffffff;
}

QLabel#cardCaption {
    color: $text_muted;
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 1.3px;
}

QLabel#settingTitle {
    font-size: 13px;
    font-weight: 600;
}

QLabel#settingHint {
    color: $text_muted;
    font-size: 11px;
}

QLabel#warnText {
    color: $warning;
    font-size: 11px;
}

QLabel#errorText {
    color: $accent_text;
    font-size: 11px;
}

/* ---------- Cards ---------- */

QFrame#card, QFrame#statCard {
    background-color: $bg_surface;
    border: 1px solid $border;
    border-radius: 14px;
}

QFrame#statCard[kind="ok"] {
    border: 1px solid #1f3d33;
}

QFrame#statCard[kind="warn"] {
    border: 1px solid #4a3a14;
}

QFrame#statCard[kind="error"] {
    border: 1px solid $accent_deep;
}

QLabel#statValue {
    font-size: 19px;
    font-weight: 800;
    color: #ffffff;
}

QLabel#statDetail {
    color: $text_secondary;
    font-size: 11px;
}

QFrame#inspector {
    background-color: $bg_sidebar;
    border-left: 1px solid $border_soft;
}

QFrame#toolPanel {
    background-color: $bg_surface;
    border: 1px solid $border;
    border-radius: 12px;
}

QFrame#videoFrame {
    background-color: #000000;
    border: 1px solid $border;
    border-radius: 14px;
}

QFrame#footerBar {
    background-color: $bg_sidebar;
    border-top: 1px solid $border_soft;
}

QFrame#separator {
    background-color: $border_soft;
    max-height: 1px;
    min-height: 1px;
    border: none;
}

QFrame#emptyState {
    background-color: $bg_surface;
    border: 1px dashed $border_strong;
    border-radius: 16px;
}

/* ---------- Clip cards ---------- */

QFrame#clipCard {
    background-color: $bg_surface;
    border: 1px solid $border;
    border-radius: 14px;
}

QFrame#clipCard:hover {
    border: 1px solid $accent_pressed;
    background-color: #17161b;
}

QFrame#clipCard[selected="true"] {
    border: 2px solid $accent_hover;
    background-color: #1c1217;
}

QLabel#clipTitle {
    font-size: 13px;
    font-weight: 700;
    color: $text_primary;
}

QLabel#clipMeta {
    color: $text_muted;
    font-size: 11px;
}

QLabel#badgeGame {
    background-color: $bg_elevated;
    color: $text_secondary;
    border: 1px solid $border;
    border-radius: 7px;
    padding: 2px 8px;
    font-size: 10px;
    font-weight: 600;
}

QLabel#badgeTrigger {
    background-color: $accent_soft;
    color: $accent_text;
    border: 1px solid $accent_deep;
    border-radius: 7px;
    padding: 2px 8px;
    font-size: 10px;
    font-weight: 700;
}

QLabel#statusChip {
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 10px;
    font-weight: 700;
    background-color: $bg_elevated;
    color: $text_secondary;
    border: 1px solid $border;
}

QLabel#statusChip[state="active"] {
    background-color: #12261f;
    color: $success;
    border: 1px solid #1f4a39;
}

QLabel#statusChip[state="pending"] {
    background-color: #2a2210;
    color: $warning;
    border: 1px solid #54421a;
}

QLabel#statusChip[state="conflict"], QLabel#statusChip[state="error"] {
    background-color: $accent_soft;
    color: $accent_text;
    border: 1px solid $accent_deep;
}

QLabel#statusChip[state="inapp"] {
    background-color: $bg_elevated;
    color: $text_secondary;
}

/* ---------- Buttons ---------- */

QPushButton {
    background-color: $bg_elevated;
    color: $text_primary;
    border: 1px solid $border;
    border-radius: 9px;
    padding: 8px 14px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: $bg_hover;
    border-color: $border_strong;
}

QPushButton:pressed {
    background-color: $bg_surface;
}

QPushButton:disabled {
    color: $text_muted;
    background-color: $bg_surface;
    border-color: $border_soft;
}

QPushButton:focus {
    border-color: $accent_pressed;
}

QPushButton[primary="true"] {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #ef4444, stop:1 #c91f1f);
    color: #ffffff;
    border: 1px solid #f05252;
    font-weight: 700;
}

QPushButton[primary="true"]:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #f87171, stop:1 #dc2626);
}

QPushButton[primary="true"]:pressed {
    background: $accent_pressed;
}

QPushButton[primary="true"]:disabled {
    background: #3a1a1d;
    color: #8a6a6d;
    border-color: #4a2226;
}

QPushButton[ghost="true"] {
    background-color: transparent;
    border: 1px solid transparent;
    color: $text_secondary;
}

QPushButton[ghost="true"]:hover {
    background-color: $bg_elevated;
    color: $text_primary;
}

QPushButton[danger="true"] {
    background-color: transparent;
    color: $accent_text;
    border: 1px solid $accent_deep;
}

QPushButton[danger="true"]:hover {
    background-color: $accent_pressed;
    color: #ffffff;
    border-color: $accent_hover;
}

QPushButton[stopping="true"] {
    background-color: $accent_soft;
    color: $accent_text;
    border: 1px solid $accent_deep;
}

QPushButton[stopping="true"]:hover {
    background-color: $accent_deep;
    color: #ffffff;
}

QPushButton#chip {
    background-color: $bg_surface;
    color: $text_secondary;
    border: 1px solid $border;
    border-radius: 15px;
    padding: 6px 14px;
    font-weight: 600;
    font-size: 12px;
}

QPushButton#chip:hover {
    color: $text_primary;
    border-color: $border_strong;
}

QPushButton#chip:checked {
    background-color: $accent_soft;
    color: #ffffff;
    border: 1px solid $accent_pressed;
}

QPushButton#segment {
    background-color: transparent;
    color: $text_secondary;
    border: none;
    border-radius: 8px;
    padding: 6px 12px;
    font-weight: 600;
}

QPushButton#segment:hover {
    color: $text_primary;
}

QPushButton#segment:checked {
    background-color: $bg_hover;
    color: #ffffff;
}

QFrame#segmentBar {
    background-color: $bg_surface;
    border: 1px solid $border;
    border-radius: 11px;
}

/* ---------- Inputs ---------- */

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QKeySequenceEdit, QPlainTextEdit, QTextEdit {
    background-color: $bg_elevated;
    color: $text_primary;
    border: 1px solid $border;
    border-radius: 9px;
    padding: 7px 10px;
    selection-background-color: $accent_pressed;
    selection-color: #ffffff;
}

QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover, QKeySequenceEdit:hover {
    border-color: $border_strong;
}

QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QKeySequenceEdit:focus,
QPlainTextEdit:focus {
    border: 1px solid $accent;
}

QLineEdit[search="true"] {
    border-radius: 18px;
    padding: 8px 14px 8px 8px;
    background-color: $bg_surface;
}

QKeySequenceEdit {
    padding: 0 6px;
}

QKeySequenceEdit QLineEdit {
    border: none;
    background: transparent;
    padding: 7px 2px;
}

QSpinBox, QDoubleSpinBox {
    padding-right: 26px;
}

QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 22px;
    border: none;
    border-top-right-radius: 8px;
    background: transparent;
}

QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 22px;
    border: none;
    border-bottom-right-radius: 8px;
    background: transparent;
}

QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
    background-color: $bg_hover;
}

QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {
    image: url($assets/arrow_up.png);
    width: 8px;
    height: 8px;
}

QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
    image: url($assets/arrow_down.png);
    width: 8px;
    height: 8px;
}

QComboBox {
    padding-right: 28px;
}

QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: center right;
    width: 26px;
    border: none;
}

QComboBox::down-arrow {
    image: url($assets/arrow_down.png);
    width: 8px;
    height: 8px;
}

QComboBox QAbstractItemView {
    background-color: $bg_elevated;
    color: $text_primary;
    border: 1px solid $border_strong;
    border-radius: 8px;
    padding: 4px;
    selection-background-color: $accent_pressed;
    selection-color: #ffffff;
    outline: none;
}

QCheckBox {
    spacing: 10px;
    color: $text_primary;
}

QCheckBox::indicator {
    width: 18px;
    height: 18px;
    border-radius: 5px;
    border: 1px solid $border_strong;
    background-color: $bg_elevated;
}

QCheckBox::indicator:hover {
    border-color: $accent;
}

QCheckBox::indicator:checked {
    background-color: $accent;
    border-color: $accent_hover;
    image: url($assets/check.png);
}

/* ---------- Lists, tables, scrolling ---------- */

QListWidget {
    background-color: $bg_surface;
    border: 1px solid $border;
    border-radius: 10px;
    padding: 4px;
}

QListWidget::item {
    padding: 8px 10px;
    border-radius: 7px;
    color: $text_secondary;
}

QListWidget::item:hover {
    background-color: $bg_elevated;
    color: $text_primary;
}

QListWidget::item:selected {
    background-color: $accent_soft;
    color: #ffffff;
}

QTableWidget {
    background-color: $bg_surface;
    alternate-background-color: $bg_surface;
    border: 1px solid $border;
    border-radius: 10px;
    gridline-color: $border_soft;
    selection-background-color: $accent_soft;
    selection-color: #ffffff;
}

QTableWidget::item {
    padding: 4px 8px;
}

QHeaderView::section {
    background-color: $bg_elevated;
    color: $text_secondary;
    border: none;
    border-bottom: 1px solid $border;
    padding: 8px 10px;
    font-weight: 700;
    font-size: 11px;
}

QTableCornerButton::section {
    background-color: $bg_elevated;
    border: none;
}

QScrollArea {
    border: none;
    background: transparent;
}

QScrollBar:vertical {
    background: transparent;
    width: 12px;
    margin: 2px;
}

QScrollBar::handle:vertical {
    background: $border_strong;
    border-radius: 4px;
    min-height: 30px;
    margin: 0 2px;
}

QScrollBar::handle:vertical:hover {
    background: $accent_pressed;
}

QScrollBar:horizontal {
    background: transparent;
    height: 12px;
    margin: 2px;
}

QScrollBar::handle:horizontal {
    background: $border_strong;
    border-radius: 4px;
    min-width: 30px;
    margin: 2px 0;
}

QScrollBar::handle:horizontal:hover {
    background: $accent_pressed;
}

QScrollBar::add-line, QScrollBar::sub-line,
QScrollBar::add-page, QScrollBar::sub-page {
    background: none;
    border: none;
    width: 0;
    height: 0;
}

QProgressBar {
    background-color: $bg_elevated;
    border: none;
    border-radius: 3px;
    max-height: 6px;
    min-height: 6px;
    text-align: center;
    color: transparent;
}

QProgressBar::chunk {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $accent_pressed, stop:1 $accent_hover);
    border-radius: 3px;
}

QProgressBar[warn="true"]::chunk {
    background: $warning;
}

QMenu {
    background-color: $bg_surface;
    color: $text_primary;
    border: 1px solid $border_strong;
    border-radius: 10px;
    padding: 6px;
}

QMenu::item {
    padding: 8px 22px 8px 14px;
    border-radius: 6px;
}

QMenu::item:selected {
    background-color: $accent_pressed;
    color: #ffffff;
}

QMenu::item:disabled {
    color: $text_muted;
}

QMenu::separator {
    height: 1px;
    background: $border;
    margin: 5px 8px;
}

QMessageBox {
    background-color: $bg_surface;
}

/* ---------- Toast ---------- */

QFrame#toast {
    background-color: #17171d;
    border: 1px solid $border_strong;
    border-radius: 12px;
}

QFrame#toast[kind="success"] {
    border: 1px solid #1f4a39;
}

QFrame#toast[kind="error"] {
    border: 1px solid $accent_pressed;
}

QLabel#toastText {
    font-size: 13px;
    font-weight: 600;
}

/* ---------- Diagnostics ---------- */

QPlainTextEdit#console {
    background-color: #0c0c10;
    border: 1px solid $border;
    border-radius: 12px;
    padding: 14px;
    font-family: "JetBrains Mono", "Noto Sans Mono", "DejaVu Sans Mono", monospace;
    font-size: 12px;
    color: #d4d4dc;
}

/* ---------- Game bar overlay ---------- */

QWidget#gameOverlay {
    background: transparent;
}

QFrame#overlayPanel {
    background-color: rgba(14, 14, 18, 245);
    border: 1px solid #3a2328;
    border-radius: 16px;
}

QLabel#overlayAccent {
    color: $accent_hover;
    font-size: 10px;
    font-weight: 800;
    letter-spacing: 1.4px;
}

QLabel#overlayStatus {
    background-color: #1a1a21;
    color: $text_secondary;
    border: 1px solid $border_strong;
    border-radius: 9px;
    padding: 3px 9px;
    font-size: 10px;
    font-weight: 800;
}

QLabel#overlayStatus[running="true"] {
    background-color: #12261f;
    color: $success;
    border-color: #1f4a39;
}

QLabel#overlayTitle {
    color: #ffffff;
    font-size: 16px;
    font-weight: 800;
}

QLabel#overlayDetail {
    color: $text_secondary;
    font-size: 11px;
}

QFrame#overlayPanel QPushButton {
    padding: 7px 10px;
    font-size: 11px;
    border-radius: 8px;
}
"""
)


def build_stylesheet(assets_dir: str) -> str:
    """Render the application stylesheet; `assets_dir` holds the generated arrow/check images."""
    return _QSS.substitute(PALETTE, assets=assets_dir.replace("\\", "/"))


# Kept for callers that import the old name; the arrow/check images are absent until assets exist.
KDE_DARK_RED_QSS = _QSS.safe_substitute(PALETTE, assets="")
