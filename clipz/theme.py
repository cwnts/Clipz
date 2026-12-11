"""Black & Dark Red KDE Plasma theme (QSS + SVG app icon) for Clipz."""

from __future__ import annotations

PALETTE = {
    "bg_base": "#09090b",
    "bg_surface": "#111115",
    "bg_elevated": "#18181f",
    "bg_hover": "#231215",
    "border": "#272730",
    "border_accent": "#7f1d1d",
    "accent": "#b91c1c",
    "accent_hover": "#dc2626",
    "accent_pressed": "#991b1b",
    "accent_soft": "#3b0d11",
    "accent_glow": "#ef4444",
    "text_primary": "#f3f4f6",
    "text_muted": "#9ca3af",
    "success": "#22c55e",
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

KDE_DARK_RED_QSS = """
QMainWindow, QWidget {
    background-color: #09090b;
    color: #f3f4f6;
    font-family: "Noto Sans", "Inter", sans-serif;
    font-size: 13px;
}

QFrame#sidebar {
    background-color: #111115;
    border-right: 1px solid #272730;
}

QPushButton#navButton {
    background-color: transparent;
    color: #a1a1aa;
    border: 1px solid transparent;
    border-radius: 9px;
    text-align: left;
    padding: 10px 12px;
    font-size: 14px;
}

QPushButton#navButton:hover {
    background-color: #18181f;
    color: #ffffff;
}

QPushButton#navButton:checked {
    background-color: #2b0b0e;
    color: #ffffff;
    border-color: #58151c;
}

QFrame#heroPanel {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #321015, stop:0.55 #1c1014, stop:1 #141116);
    border: 1px solid #512027;
    border-radius: 16px;
}

QFrame#inspector {
    background-color: #111115;
    border-left: 1px solid #272730;
}

QFrame#clipCard {
    background-color: #111115;
    border: 1px solid #272730;
    border-radius: 12px;
}

QFrame#clipCard:hover {
    border: 1px solid #b91c1c;
    background-color: #181113;
}

QFrame#clipCard[selected="true"] {
    border: 2px solid #dc2626;
    background-color: #1f1114;
}

QFrame#toolBox {
    background-color: #18181f;
    border: 1px solid #272730;
    border-radius: 8px;
}

QLabel#brandTitle {
    font-size: 18px;
    font-weight: 700;
    color: #f3f4f6;
}

QLabel#pageTitle {
    font-size: 25px;
    font-weight: 700;
    color: #ffffff;
}

QLabel#shelfTitle {
    font-size: 17px;
    font-weight: 700;
    color: #f3f4f6;
}

QLabel#mutedText {
    color: #a1a1aa;
    font-size: 12px;
}

QLabel#heroEyebrow {
    color: #fca5a5;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 1px;
}

QLabel#heroTitle {
    color: #ffffff;
    font-size: 23px;
    font-weight: 700;
}

QLabel#heroSummary {
    color: #d4d4d8;
    font-size: 13px;
}

QLabel#settingsSection {
    color: #ffffff;
    font-size: 16px;
    font-weight: 700;
    padding-top: 12px;
    border-bottom: 1px solid #272730;
    padding-bottom: 7px;
}

QLabel#statusPill {
    background-color: #18181f;
    color: #9ca3af;
    border: 1px solid #272730;
    border-radius: 10px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 600;
}

QLabel#statusPill[live="true"] {
    background-color: #2b0b0e;
    color: #fca5a5;
    border: 1px solid #b91c1c;
}

QWidget#gameOverlay {
    background: transparent;
}

QFrame#overlayPanel {
    background-color: rgba(12, 12, 16, 246);
    border: 1px solid #3f2428;
    border-radius: 14px;
}

QLabel#overlayAccent {
    color: #f87171;
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 1.2px;
}

QLabel#overlayStatus {
    background-color: #17171c;
    color: #d4d4d8;
    border: 1px solid #34343d;
    border-radius: 9px;
    padding: 4px 8px;
    font-size: 10px;
    font-weight: 700;
}

QLabel#overlayStatus[running="true"] {
    background-color: #17231b;
    color: #86efac;
    border-color: #28523a;
}

QLabel#overlayTitle {
    color: #ffffff;
    font-size: 16px;
    font-weight: 700;
}

QLabel#overlayDetail {
    color: #a1a1aa;
    font-size: 11px;
}

QFrame#overlayPanel QPushButton {
    background-color: #1b1b22;
    border-color: #34343d;
    border-radius: 8px;
    padding: 7px 10px;
    font-size: 11px;
}

QFrame#overlayPanel QPushButton[primary="true"] {
    background-color: #b91c1c;
    border-color: #dc2626;
}

QFrame#overlayPanel QPushButton[primary="true"]:hover {
    background-color: #dc2626;
}

QLabel#sectionHeader {
    color: #ef4444;
    font-weight: 700;
    font-size: 12px;
    letter-spacing: 0.4px;
}

QLabel#badgeGame {
    background-color: #18181f;
    color: #e5e7eb;
    border: 1px solid #272730;
    border-radius: 5px;
    padding: 2px 6px;
    font-size: 11px;
}

QLabel#badgeTrigger {
    background-color: #2b0b0e;
    color: #fca5a5;
    border: 1px solid #7f1d1d;
    border-radius: 5px;
    padding: 2px 6px;
    font-size: 11px;
    font-weight: 600;
}

QPushButton {
    background-color: #18181f;
    color: #f3f4f6;
    border: 1px solid #272730;
    border-radius: 7px;
    padding: 7px 12px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #231215;
    border-color: #b91c1c;
}

QPushButton:pressed {
    background-color: #2f1215;
}

QPushButton[primary="true"] {
    background-color: #b91c1c;
    color: #ffffff;
    border: 1px solid #dc2626;
}

QPushButton[primary="true"]:hover {
    background-color: #dc2626;
}

QPushButton[primary="true"]:pressed {
    background-color: #991b1b;
}

QPushButton[danger="true"] {
    background-color: #1f0d10;
    color: #fca5a5;
    border: 1px solid #7f1d1d;
}

QPushButton[danger="true"]:hover {
    background-color: #991b1b;
    color: #ffffff;
}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit {
    background-color: #111115;
    color: #f3f4f6;
    border: 1px solid #272730;
    border-radius: 7px;
    padding: 6px 9px;
    selection-background-color: #b91c1c;
}

QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border: 1px solid #dc2626;
}

QComboBox::drop-down {
    border: none;
    width: 22px;
}

QComboBox QAbstractItemView {
    background-color: #18181f;
    color: #f3f4f6;
    border: 1px solid #7f1d1d;
    selection-background-color: #b91c1c;
}

QListWidget {
    background-color: transparent;
    border: none;
    outline: none;
}

QListWidget::item {
    padding: 7px 10px;
    border-radius: 6px;
    color: #9ca3af;
}

QListWidget::item:hover {
    background-color: #18181f;
    color: #f3f4f6;
}

QListWidget::item:selected {
    background-color: #2b0b0e;
    color: #ffffff;
    border-left: 3px solid #dc2626;
}

QTabWidget::pane {
    border: none;
    background-color: #09090b;
}

QTabBar::tab {
    background-color: #111115;
    color: #9ca3af;
    border: 1px solid #272730;
    border-bottom: none;
    border-top-left-radius: 7px;
    border-top-right-radius: 7px;
    padding: 8px 16px;
    margin-right: 4px;
    font-weight: 600;
}

QTabBar::tab:selected {
    background-color: #18181f;
    color: #ffffff;
    border-top: 2px solid #dc2626;
}

QProgressBar {
    background-color: #18181f;
    border: 1px solid #272730;
    border-radius: 5px;
    text-align: center;
    color: #f3f4f6;
    height: 16px;
    font-size: 11px;
}

QProgressBar::chunk {
    background-color: #b91c1c;
    border-radius: 4px;
}

QCheckBox {
    spacing: 8px;
    color: #e5e7eb;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #3f3f46;
    background-color: #111115;
}

QCheckBox::indicator:checked {
    background-color: #b91c1c;
    border-color: #ef4444;
}

QScrollArea {
    border: none;
    background-color: transparent;
}

QScrollBar:vertical {
    background: #09090b;
    width: 9px;
    margin: 0;
}

QScrollBar::handle:vertical {
    background: #272730;
    border-radius: 4px;
    min-height: 24px;
}

QScrollBar::handle:vertical:hover {
    background: #991b1b;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}

QMenu {
    background-color: #111115;
    color: #f3f4f6;
    border: 1px solid #7f1d1d;
    padding: 4px;
}

QMenu::item {
    padding: 6px 18px;
    border-radius: 4px;
}

QMenu::item:selected {
    background-color: #b91c1c;
    color: #ffffff;
}

QStatusBar {
    background-color: #111115;
    color: #9ca3af;
    border-top: 1px solid #272730;
}
"""
