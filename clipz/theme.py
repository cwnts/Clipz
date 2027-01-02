"""The look of Clipz: colours, the app icon and the Qt stylesheet.

A dark frame of neutral greys that lets the games bring the colour. Buttons are white. Red means recording and
nothing else, green means ready or new, and gold, silver and bronze say how good a play was.
"""

from __future__ import annotations

from string import Template

PALETTE = {
    "bg_base": "#0e0f11",  # behind the clips
    "bg_chrome": "#17181b",  # the rail and the recorder strip around them
    "bg_stage": "#000000",
    "bg_surface": "#1a1b1f",
    "bg_elevated": "#25272c",
    "bg_hover": "#2f3238",
    "control": "#2a2c32",
    "control_hover": "#363940",
    "border": "#27292e",
    "border_soft": "#1f2125",
    "border_strong": "#4c505a",
    "accent": "#f0384a",
    "accent_hover": "#ff5060",
    "accent_pressed": "#c62a3a",
    "accent_deep": "#5c1721",
    "accent_soft": "#2b1519",
    "accent_text": "#ff929c",
    "text_primary": "#f4f5f7",
    "text_secondary": "#a9aeb8",
    "text_muted": "#7e838e",
    "success": "#45c486",
    "warning": "#e9a640",
    "gold": "#f4bb4f",
    "silver": "#c6ced8",
    "bronze": "#d4925f",
}

# Origami play-snip mark: a right-pointing play button sliced cleanly at its core.
CLIPZ_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">
  <rect x="4" y="4" width="120" height="120" rx="28" fill="#141518" stroke="#2c2e34" stroke-width="2"/>
  <g transform="translate(22.2 17.3) scale(0.365)">
    <polygon points="30,68 122.26,78.38 60,117 60,85.35" fill="#d50a17"/>
    <polygon points="30,10 154.5,82.01 30,68" fill="#ff2430"/>
    <polygon points="30,68 60,85.35 60,117 30,99.65" fill="#ffffff"/>
    <polygon points="30,188 122.26,177.62 60,139 60,170.65" fill="#d50a17"/>
    <polygon points="30,246 154.5,173.99 30,188" fill="#ff2430"/>
    <polygon points="30,188 60,170.65 60,139 30,156.35" fill="#ffffff"/>
    <polygon points="78.5,128 154.5,82.01 154.5,173.99" fill="#ffffff"/>
    <polygon points="154.5,82.01 189,154.03 154.5,173.99" fill="#d50a17"/>
    <polygon points="154.5,82.01 234,128 189,154.03" fill="#ff2430"/>
  </g>
</svg>
"""

_QSS = Template(
    """
* {
    font-family: "Clipz Sans", "Noto Sans", "Segoe UI", "Helvetica Neue", "Arial", sans-serif;
    font-size: 14px;
    outline: none;
}

QWidget {
    background: transparent;
    color: $text_primary;
}

QMainWindow, QWidget#root {
    background-color: $bg_chrome;
}

QDialog {
    background-color: $bg_surface;
}

QToolTip {
    background-color: $bg_elevated;
    color: $text_primary;
    border: 1px solid $border_strong;
    padding: 6px 9px;
}

/* ---------- Frame: rail, recorder strip and the panel they hold ---------- */

QFrame#content {
    background-color: $bg_base;
    border: none;
    border-top-left-radius: 14px;
}

QPushButton#iconLink, QPushButton#statusLink {
    background: transparent;
    border: 2px solid transparent;
    border-radius: 9px;
    padding: 0;
}

QPushButton#statusLink {
    padding: 5px 12px 5px 7px;
    font-weight: 500;
    text-align: left;
}

QPushButton#iconLink:hover, QPushButton#statusLink:hover {
    background-color: $bg_hover;
}

QPushButton#iconLink:pressed, QPushButton#statusLink:pressed {
    background-color: $bg_elevated;
}

QPushButton#iconLink:focus, QPushButton#statusLink:focus {
    border: 2px solid #ffffff;
}

/* ---------- Typography ---------- */

QLabel#pageTitle {
    font-size: 26px;
    font-weight: 700;
}

QLabel#sectionTitle {
    font-size: 19px;
    font-weight: 700;
}

QLabel#cardTitle {
    font-size: 17px;
    font-weight: 700;
}

QLabel#pageSubtitle, QLabel#mutedText {
    color: $text_secondary;
    font-size: 14px;
}

QLabel#cardCaption {
    color: $text_secondary;
    font-size: 13px;
    font-weight: 500;
}

QLabel#settingTitle {
    font-size: 15px;
    font-weight: 500;
}

QLabel#settingHint, QLabel#factLabel {
    color: $text_muted;
    font-size: 13px;
}

QLabel#warnText {
    color: $warning;
    font-size: 13px;
}

QLabel#errorText {
    color: $accent_text;
    font-size: 13px;
}

/* ---------- Surfaces ---------- */

QFrame#card {
    background-color: $bg_surface;
    border: 1px solid $border;
    border-radius: 12px;
}

QFrame#step {
    background-color: $bg_elevated;
    border: 1px solid $border;
    border-radius: 9px;
}

QFrame#separator {
    background-color: $border;
    max-height: 1px;
    min-height: 1px;
    border: none;
}

QFrame#emptyState {
    background: transparent;
    border: none;
}

QFrame#inspector {
    background-color: $bg_surface;
    border: 1px solid $border;
    border-radius: 12px;
}

QFrame#toolPanel {
    background: transparent;
    border: none;
}

QFrame#videoFrame, QWidget#stage {
    background-color: #000000;
    border: none;
}

QFrame#footerBar {
    background-color: $bg_elevated;
    border: none;
    border-top: 1px solid $border;
}

QFrame#popover {
    background-color: $bg_surface;
    border: 1px solid $border_strong;
    border-radius: 12px;
}

QPushButton#navButton {
    background: transparent;
    color: $text_secondary;
    border: 2px solid transparent;
    border-radius: 9px;
    text-align: left;
    padding: 9px 12px;
    font-size: 15px;
    font-weight: 500;
}

QPushButton#navButton:hover {
    color: $text_primary;
    background-color: $bg_surface;
}

QPushButton#navButton:checked {
    color: $text_primary;
    background-color: $bg_elevated;
}

QPushButton#navButton:focus {
    border: 2px solid #ffffff;
}

QLabel#statusChip {
    padding: 1px 8px 1px 0;
    font-size: 12px;
    font-weight: 500;
    color: $text_secondary;
}

QLabel#statusChip[state="active"] {
    color: $success;
}

QLabel#statusChip[state="pending"] {
    color: $warning;
}

QLabel#statusChip[state="conflict"], QLabel#statusChip[state="error"] {
    color: $accent_text;
}

/* ---------- Buttons ---------- */

QPushButton {
    background-color: $control;
    color: $text_primary;
    border: 2px solid transparent;
    border-radius: 9px;
    padding: 7px 15px;
    font-weight: 500;
}

QPushButton:hover {
    background-color: $control_hover;
}

QPushButton:pressed {
    background-color: $bg_elevated;
}

QPushButton:disabled {
    color: #5d616a;
    background-color: #1c1e22;
}

QPushButton:focus {
    border: 2px solid #ffffff;
}

QPushButton[primary="true"], QPushButton[play="true"] {
    background-color: #f4f5f7;
    color: #0e0f11;
    font-weight: 700;
}

QPushButton[primary="true"]:hover, QPushButton[play="true"]:hover {
    background-color: #d5d8dd;
}

QPushButton[primary="true"]:pressed, QPushButton[play="true"]:pressed {
    background-color: #b4b8c0;
}

QPushButton[primary="true"]:focus, QPushButton[play="true"]:focus {
    border: 2px solid $accent;
}

QPushButton[primary="true"]:disabled, QPushButton[play="true"]:disabled {
    background-color: #35383e;
    color: #83878f;
}

QPushButton[big="true"] {
    font-size: 15px;
    padding: 9px 20px 9px 16px;
}

QPushButton[glass="true"] {
    background-color: rgba(70, 74, 82, 200);
}

QPushButton[glass="true"]:hover {
    background-color: rgba(96, 100, 110, 215);
}

QPushButton[ghost="true"] {
    background-color: transparent;
    color: $text_secondary;
}

QPushButton[ghost="true"]:hover {
    background-color: $bg_hover;
    color: $text_primary;
}

QPushButton[danger="true"] {
    background-color: transparent;
    color: $accent_text;
}

QPushButton[danger="true"]:hover {
    background-color: $accent_soft;
}

QPushButton[round="true"] {
    background-color: rgba(23, 24, 27, 215);
    border: 2px solid transparent;
    border-radius: 18px;
    padding: 0;
}

QPushButton[round="true"]:hover {
    background-color: rgba(60, 63, 70, 235);
}

QPushButton[round="true"]:focus {
    border: 2px solid #ffffff;
}

QPushButton#chip {
    background-color: $bg_surface;
    color: $text_secondary;
    border: 1px solid $bg_surface;
    border-radius: 17px;
    padding: 6px 14px;
    font-weight: 500;
}

QPushButton#chip:hover {
    background-color: $bg_elevated;
    border: 1px solid $bg_elevated;
    color: $text_primary;
}

QPushButton#chip:checked {
    background-color: #f4f5f7;
    border: 1px solid #f4f5f7;
    color: #0e0f11;
}

QPushButton#chip:focus {
    border: 1px solid #ffffff;
}

QPushButton#textLink {
    background: transparent;
    border: 2px solid transparent;
    border-radius: 7px;
    padding: 3px 7px;
    color: $text_secondary;
    font-weight: 500;
}

QPushButton#textLink:hover {
    color: $text_primary;
    background-color: $bg_hover;
}

QPushButton#textLink:focus {
    border: 2px solid #ffffff;
}

QPushButton#segment {
    background: transparent;
    color: $text_secondary;
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 6px 4px;
    font-weight: 500;
}

QPushButton#segment:hover {
    color: $text_primary;
}

QPushButton#segment:checked {
    color: $text_primary;
    background-color: $bg_hover;
}

QPushButton#segment:focus {
    border: 1px solid #ffffff;
}

QFrame#segmentBar {
    background-color: $bg_base;
    border: 1px solid $border_soft;
    border-radius: 9px;
}

/* ---------- Inputs ---------- */

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QKeySequenceEdit, QPlainTextEdit, QTextEdit {
    background-color: $control;
    color: $text_primary;
    border: 1px solid $control_hover;
    border-radius: 9px;
    padding: 7px 10px;
    selection-background-color: #f4f5f7;
    selection-color: #0e0f11;
}

QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover, QKeySequenceEdit:hover {
    background-color: $control_hover;
    border: 1px solid $border_strong;
}

QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QKeySequenceEdit:focus,
QPlainTextEdit:focus {
    border: 1px solid #ffffff;
}

QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {
    color: #5d616a;
    background-color: #1c1e22;
    border-color: $border_soft;
}

QComboBox[quiet="true"] {
    background-color: $bg_surface;
    border: 1px solid $bg_surface;
}

QComboBox[quiet="true"]:hover {
    background-color: $bg_elevated;
    border: 1px solid $bg_elevated;
}

QComboBox[quiet="true"]:focus {
    border: 1px solid #ffffff;
}

QLineEdit[search="true"] {
    background-color: $bg_base;
    border: 1px solid $border;
    padding: 6px 8px;
}

QLineEdit[search="true"]:focus {
    border: 1px solid #ffffff;
}

QKeySequenceEdit {
    padding: 0 6px;
}

QKeySequenceEdit QLineEdit {
    border: none;
    background: transparent;
    padding: 7px 8px;
}

QSpinBox, QDoubleSpinBox {
    padding-right: 26px;
}

QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 22px;
    border: none;
    border-top-right-radius: 9px;
    background: transparent;
}

QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 22px;
    border: none;
    border-bottom-right-radius: 9px;
    background: transparent;
}

QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
    background-color: $border_strong;
}

QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {
    image: url($assets/arrow_up.png);
    width: 9px;
    height: 9px;
}

QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
    image: url($assets/arrow_down.png);
    width: 9px;
    height: 9px;
}

QComboBox {
    padding-right: 0; /* Qt already leaves out the width of the drop-down */
}

QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: center right;
    width: 24px;
    border: none;
}

QComboBox::down-arrow {
    image: url($assets/arrow_down.png);
    width: 10px;
    height: 10px;
}

QComboBox QAbstractItemView {
    background-color: $bg_elevated;
    color: $text_primary;
    border: 1px solid $border_strong;
    border-radius: 9px;
    padding: 4px;
    selection-background-color: $control_hover;
    selection-color: $text_primary;
}

QComboBox QAbstractItemView::item {
    padding: 7px 10px;
    min-height: 20px;
    border-radius: 6px;
}

QCheckBox {
    spacing: 9px;
}

QCheckBox::indicator, QListWidget::indicator {
    width: 18px;
    height: 18px;
    border-radius: 5px;
    border: 1px solid $border_strong;
    background-color: transparent;
}

QCheckBox::indicator:hover, QCheckBox::indicator:focus, QListWidget::indicator:hover {
    border-color: #ffffff;
}

QCheckBox::indicator:checked, QListWidget::indicator:checked {
    background-color: #f4f5f7;
    border-color: #f4f5f7;
    image: url($assets/check.png);
}

QSlider::groove:horizontal {
    height: 4px;
    border-radius: 2px;
    background-color: $border_strong;
}

QSlider::sub-page:horizontal {
    border-radius: 2px;
    background-color: $text_primary;
}

QSlider::handle:horizontal {
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
    background-color: #ffffff;
}

QSlider::handle:horizontal:focus {
    border: 2px solid $accent;
    width: 12px;
    height: 12px;
}

/* ---------- Lists, tables, scrolling ---------- */

QListWidget {
    background-color: $bg_base;
    border: 1px solid $border_soft;
    border-radius: 9px;
    padding: 4px;
}

QListWidget::item {
    padding: 9px 10px;
    border-radius: 6px;
    color: $text_secondary;
}

QListWidget::item:hover {
    background-color: $bg_elevated;
    color: $text_primary;
}

QListWidget::item:selected {
    background-color: $bg_hover;
    color: $text_primary;
}

QTableWidget {
    background-color: $bg_base;
    alternate-background-color: $bg_base;
    border: none;
    border-radius: 9px;
    gridline-color: $border_soft;
    selection-background-color: $bg_hover;
    selection-color: $text_primary;
}

QTableWidget::item {
    padding: 4px 8px;
}

QHeaderView::section {
    background-color: $bg_elevated;
    color: $text_secondary;
    border: none;
    padding: 8px 10px;
    font-weight: 500;
    font-size: 13px;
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
    margin: 0;
}

QScrollBar::handle:vertical {
    background: rgba(255, 255, 255, 45);
    border-radius: 3px;
    min-height: 40px;
    margin: 3px 3px 3px 3px;
}

QScrollBar::handle:vertical:hover {
    background: rgba(255, 255, 255, 100);
}

QScrollBar:horizontal {
    background: transparent;
    height: 12px;
    margin: 0;
}

QScrollBar::handle:horizontal {
    background: rgba(255, 255, 255, 45);
    border-radius: 3px;
    min-width: 40px;
    margin: 3px 3px 3px 3px;
}

QScrollBar::handle:horizontal:hover {
    background: rgba(255, 255, 255, 100);
}

QScrollBar::add-line, QScrollBar::sub-line,
QScrollBar::add-page, QScrollBar::sub-page {
    background: none;
    border: none;
    width: 0;
    height: 0;
}

QProgressBar {
    background-color: $border;
    border: none;
    border-radius: 2px;
    max-height: 4px;
    min-height: 4px;
    text-align: center;
    color: transparent;
}

QProgressBar::chunk {
    border-radius: 2px;
    background-color: $text_primary;
}

QProgressBar[warn="true"]::chunk {
    background-color: $warning;
}

QMenu {
    background-color: $bg_elevated;
    color: $text_primary;
    border: 1px solid $border_strong;
    border-radius: 9px;
    padding: 5px;
}

QMenu::item {
    padding: 8px 28px 8px 12px;
    border-radius: 6px;
}

QMenu::item:selected {
    background-color: $control_hover;
}

QMenu::item:disabled {
    color: $text_muted;
}

QMenu::separator {
    height: 1px;
    background: $border;
    margin: 5px 6px;
}

QMessageBox {
    background-color: $bg_surface;
}

/* ---------- Command palette ---------- */

QWidget#paletteShade {
    background-color: rgba(8, 9, 10, 150);
}

QLineEdit#paletteSearch, QLineEdit#paletteSearch:hover, QLineEdit#paletteSearch:focus {
    background: transparent;
    border: none;
    padding: 4px 2px;
    font-size: 17px;
}

QListWidget#paletteList {
    background: transparent;
    border: none;
    padding: 0;
}

/* ---------- Messages ---------- */

QFrame#toast {
    background-color: $bg_elevated;
    border: 1px solid $border_strong;
    border-radius: 11px;
}

QLabel#toastText {
    font-size: 15px;
    font-weight: 500;
}

/* ---------- Diagnostics ---------- */

QPlainTextEdit#console {
    background-color: $bg_surface;
    border: 1px solid $border_soft;
    border-radius: 12px;
    padding: 12px;
    font-family: "JetBrains Mono", "Noto Sans Mono", "Cascadia Mono", "Consolas", "Menlo", "DejaVu Sans Mono", monospace;
    font-size: 13px;
    color: #d5d8dd;
}
"""
)


def build_stylesheet(assets_dir: str) -> str:
    """Render the application stylesheet; `assets_dir` holds the generated arrow/check images."""
    return _QSS.substitute(PALETTE, assets=assets_dir.replace("\\", "/"))
