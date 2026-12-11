"""Native Qt6 (KDE Plasma) Desktop Application for Clipz — Black & Dark Red Theme."""

from __future__ import annotations

import copy
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .autoclip import generate_cs2_gsi_config
from .config import DEFAULT_CONFIG, expand_path, load_config, save_config
from .db import ClipDatabase
from .detector import detect_active_context
from .doctor import run_doctor
from .global_shortcuts import GlobalShortcutsPortal, portal_trigger
from .namer import sanitize_segment
from .overlay import read_auto_clip_event
from .recorder import (
    read_recorder_pid,
    take_screenshot,
    toggle_regular_recording,
    trigger_save_clip,
)
from .theme import CLIPZ_ICON_SVG, KDE_DARK_RED_QSS
from .tools import (
    compress_for_target_size,
    enforce_storage_quota,
    export_gif,
    generate_thumbnail,
    probe_media,
    process_audio_tracks,
    trim_clip,
)


def _import_qt() -> Any:
    """Import PyQt6 cleanly with a helpful CachyOS install hint if missing."""
    try:
        from PyQt6 import QtCore, QtGui, QtWidgets
        return QtCore, QtGui, QtWidgets
    except ImportError as exc:
        raise RuntimeError(
            "PyQt6 is required for the native KDE Plasma desktop app.\n"
            "Install on CachyOS with: sudo pacman -S python-pyqt6"
        ) from exc


def _fmt_bytes(num: int) -> str:
    val = float(num or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} GB"


def launch_desktop_app() -> int:
    """Launch the native Qt6 Clipz desktop application with KDE Plasma tray integration."""
    QtCore, QtGui, QtWidgets = _import_qt()

    class TaskWorker(QtCore.QThread):
        finished_ok = QtCore.pyqtSignal(object)
        failed = QtCore.pyqtSignal(str)

        def __init__(self, fn: Callable[[], Any]) -> None:
            super().__init__()
            self._fn = fn

        def run(self) -> None:
            try:
                result = self._fn()
                self.finished_ok.emit(result)
            except Exception as exc:
                self.failed.emit(str(exc))

    def build_app_icon() -> Any:
        # Load installed SVG icon or fall back to embedded SVG bytes
        for candidate in (
            Path("/usr/share/icons/hicolor/scalable/apps/clipz.svg"),
            Path.home() / ".local/share/icons/hicolor/scalable/apps/clipz.svg",
            Path(__file__).resolve().parent.parent / "share" / "clipz.svg",
        ):
            if candidate.is_file():
                icon = QtGui.QIcon(str(candidate))
                if not icon.isNull():
                    return icon
        pix = QtGui.QPixmap()
        pix.loadFromData(CLIPZ_ICON_SVG.encode("utf-8"), "SVG")
        return QtGui.QIcon(pix)

    class GameOverlay(QtWidgets.QWidget):
        action_requested = QtCore.pyqtSignal(str)

        def __init__(self) -> None:
            flags = (
                QtCore.Qt.WindowType.Tool
                | QtCore.Qt.WindowType.FramelessWindowHint
                | QtCore.Qt.WindowType.WindowStaysOnTopHint
            )
            super().__init__(None, flags)
            self.corner = "top-right"
            self._pinned = False
            self.setObjectName("gameOverlay")
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
            self.setWindowOpacity(0.96)
            self.setWindowTitle("Clipz Game Overlay")
            self.setFixedWidth(390)

            panel = QtWidgets.QFrame()
            panel.setObjectName("overlayPanel")
            layout = QtWidgets.QVBoxLayout(panel)
            layout.setContentsMargins(15, 12, 15, 13)
            layout.setSpacing(9)

            header = QtWidgets.QHBoxLayout()
            brand = QtWidgets.QLabel("CLIPZ  ·  GAME BAR")
            brand.setObjectName("overlayAccent")
            self.replay_status = QtWidgets.QLabel("REPLAY IDLE")
            self.replay_status.setObjectName("overlayStatus")
            header.addWidget(brand)
            header.addStretch()
            header.addWidget(self.replay_status)
            layout.addLayout(header)

            self.auto_status = QtWidgets.QLabel("Auto-clipping ready")
            self.auto_status.setObjectName("overlayTitle")
            self.event_status = QtWidgets.QLabel("Waiting for a highlight")
            self.event_status.setObjectName("overlayDetail")
            self.event_status.setWordWrap(True)
            layout.addWidget(self.auto_status)
            layout.addWidget(self.event_status)

            actions = QtWidgets.QHBoxLayout()
            actions.setSpacing(7)
            save_button = QtWidgets.QPushButton("Save replay")
            save_button.setProperty("primary", "true")
            save_button.clicked.connect(lambda: self.action_requested.emit("save"))
            screenshot_button = QtWidgets.QPushButton("Screenshot")
            screenshot_button.clicked.connect(lambda: self.action_requested.emit("screenshot"))
            hide_button = QtWidgets.QPushButton("Hide")
            hide_button.clicked.connect(self._dismiss)
            actions.addWidget(save_button, 1)
            actions.addWidget(screenshot_button)
            actions.addWidget(hide_button)
            layout.addLayout(actions)

            outer = QtWidgets.QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.addWidget(panel)
            self.adjustSize()

            self._hide_timer = QtCore.QTimer(self)
            self._hide_timer.setSingleShot(True)
            self._hide_timer.timeout.connect(self._hide_if_unpinned)

        def set_corner(self, corner: str) -> None:
            if corner in {"top-left", "top-right", "bottom-left", "bottom-right"}:
                self.corner = corner
            self._position()

        def set_replay_state(self, running: bool, auto_clipping: bool) -> None:
            self.replay_status.setText("REPLAY ON" if running else "REPLAY IDLE")
            self.replay_status.setProperty("running", "true" if running else "false")
            self.replay_status.style().unpolish(self.replay_status)
            self.replay_status.style().polish(self.replay_status)
            self.auto_status.setText("Auto-clipping enabled" if auto_clipping else "Auto-clipping off")

        def toggle(self) -> None:
            if self.isVisible():
                self._pinned = False
                self._hide_timer.stop()
                self.hide()
            else:
                self._pinned = True
                self.event_status.setText("Quick controls · use your desktop hotkey for in-game access")
                self._position()
                self.show()

        def show_on_start(self) -> None:
            self._pinned = True
            self._position()
            self.show()

        def show_auto_clip_event(self, game: str, label: str) -> None:
            self.event_status.setText(f"{game or 'Game'}  ·  {label} detected")
            self._position()
            self.show()
            if not self._pinned:
                self._hide_timer.start(8000)

        def _position(self) -> None:
            self.adjustSize()
            screen = QtGui.QGuiApplication.screenAt(QtGui.QCursor.pos())
            if screen is None:
                screen = QtWidgets.QApplication.primaryScreen()
            if screen is None:
                return
            area = screen.availableGeometry()
            margin = 20
            x = area.left() + margin if self.corner.endswith("left") else area.right() - self.width() - margin
            y = area.top() + margin if self.corner.startswith("top") else area.bottom() - self.height() - margin
            self.move(x, y)

        def _hide_if_unpinned(self) -> None:
            if not self._pinned:
                self.hide()

        def _dismiss(self) -> None:
            self._pinned = False
            self._hide_timer.stop()
            self.hide()

    class ClipCard(QtWidgets.QFrame):
        clicked = QtCore.pyqtSignal(dict)

        def __init__(self, clip: dict[str, Any], selected: bool = False) -> None:
            super().__init__()
            self.clip = clip
            self.setObjectName("clipCard")
            self.setProperty("selected", "true" if selected else "false")
            self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            self.setFixedWidth(252)

            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 10)
            layout.setSpacing(6)

            thumb = QtWidgets.QLabel()
            thumb.setFixedSize(250, 140)
            thumb.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            thumb.setStyleSheet("background-color: #050507; border-top-left-radius: 9px; border-top-right-radius: 9px;")
            tpath = clip.get("thumbnail_path") or ""
            if tpath and Path(tpath).is_file():
                pix = QtGui.QPixmap(tpath).scaled(
                    250,
                    140,
                    QtCore.Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    QtCore.Qt.TransformationMode.SmoothTransformation,
                )
                thumb.setPixmap(pix)
            else:
                thumb.setText("No Preview")
            layout.addWidget(thumb)

            body = QtWidgets.QVBoxLayout()
            body.setContentsMargins(10, 2, 10, 0)
            body.setSpacing(5)

            star = "★ " if clip.get("favorite") else ""
            raw_title = f"{star}{clip['filename']}"
            title = QtWidgets.QLabel()
            fm = QtGui.QFontMetrics(title.font())
            title.setText(fm.elidedText(raw_title, QtCore.Qt.TextElideMode.ElideRight, 228))
            title.setToolTip(clip["filename"])
            title.setStyleSheet("font-weight: 600; color: #f3f4f6;")
            body.addWidget(title)

            badges = QtWidgets.QHBoxLayout()
            badges.setSpacing(6)
            g_lbl = QtWidgets.QLabel(str(clip["game"]))
            g_lbl.setObjectName("badgeGame")
            t_lbl = QtWidgets.QLabel(str(clip["trigger_type"]))
            t_lbl.setObjectName("badgeTrigger")
            badges.addWidget(g_lbl)
            badges.addWidget(t_lbl)
            badges.addStretch()
            body.addLayout(badges)

            meta = QtWidgets.QLabel(
                f"{float(clip.get('duration_sec') or 0):.1f}s  ·  "
                f"{clip.get('width', 0)}x{clip.get('height', 0)}  ·  "
                f"{_fmt_bytes(int(clip.get('size_bytes') or 0))}"
            )
            meta.setStyleSheet("color: #9ca3af; font-size: 11px;")
            body.addWidget(meta)

            layout.addLayout(body)

        def mousePressEvent(self, event: Any) -> None:
            if event.button() == QtCore.Qt.MouseButton.LeftButton:
                self.clicked.emit(self.clip)
            super().mousePressEvent(event)

    class ClipzWindow(QtWidgets.QMainWindow):
        def __init__(self, app_icon: Any) -> None:
            super().__init__()
            self.setWindowTitle(f"Clipz {__version__}")
            self.setWindowIcon(app_icon)
            self.resize(1440, 880)
            self.setMinimumSize(1100, 680)

            self.cfg = load_config()
            self.db = ClipDatabase()
            self.active_game: str | None = None
            self.favorites_only: bool = False
            self.selected_clip: dict[str, Any] | None = None
            self._workers: list[TaskWorker] = []
            self._daemon_proc: subprocess.Popen[bytes] | None = None
            self._force_quit = False
            self.shortcuts: dict[str, Any] = {}
            self.shortcut_inputs: dict[str, Any] = {}
            self.featured_clip: dict[str, Any] | None = None
            self.global_shortcuts: GlobalShortcutsPortal | None = None

            self._build_ui()
            self.overlay_window = GameOverlay()
            self.overlay_window.action_requested.connect(self._handle_overlay_action)
            self.overlay_window.set_corner(str(self.cfg["overlay"]["corner"]))
            self._overlay_last_timestamp = time.time()
            self._overlay_poll_timer = QtCore.QTimer(self)
            self._overlay_poll_timer.timeout.connect(self._poll_overlay_event)
            self._overlay_poll_timer.start(500)
            self._build_shortcuts()
            self._configure_global_shortcuts()
            self._build_tray(app_icon)
            self.refresh_all()
            self._update_daemon_status()
            if self.cfg["overlay"]["show_on_start"]:
                self.overlay_window.show_on_start()

            self._poll_timer = QtCore.QTimer(self)
            self._poll_timer.timeout.connect(self._update_daemon_status)
            self._poll_timer.start(2500)

        def _build_ui(self) -> None:
            root = QtWidgets.QWidget()
            self.setCentralWidget(root)
            main_h = QtWidgets.QHBoxLayout(root)
            main_h.setContentsMargins(0, 0, 0, 0)
            main_h.setSpacing(0)

            # --- Navigation ---
            sidebar = QtWidgets.QFrame()
            sidebar.setObjectName("sidebar")
            sidebar.setFixedWidth(236)
            sb = QtWidgets.QVBoxLayout(sidebar)
            sb.setContentsMargins(18, 20, 16, 18)
            sb.setSpacing(12)

            brand_row = QtWidgets.QHBoxLayout()
            brand = QtWidgets.QLabel("Clipz")
            brand.setObjectName("brandTitle")
            self.status_pill = QtWidgets.QLabel("Idle")
            self.status_pill.setObjectName("statusPill")
            brand_row.addWidget(brand)
            brand_row.addStretch()
            brand_row.addWidget(self.status_pill)
            sb.addLayout(brand_row)

            self.nav_group = QtWidgets.QButtonGroup(self)
            self.nav_group.setExclusive(True)
            self.page_stack = QtWidgets.QStackedWidget()
            for label, page_index in (("⌂   Home", 0), ("⚙   Settings", 1), ("◉   Diagnostics", 2)):
                button = QtWidgets.QPushButton(label)
                button.setObjectName("navButton")
                button.setCheckable(True)
                button.setChecked(page_index == 0)
                self.nav_group.addButton(button, page_index)
                button.clicked.connect(lambda _checked=False, index=page_index: self._show_page(index))
                sb.addWidget(button)

            self.btn_daemon = QtWidgets.QPushButton("Start Replay Buffer")
            self.btn_daemon.clicked.connect(self._toggle_daemon)
            sb.addWidget(self.btn_daemon)

            self.btn_overlay = QtWidgets.QPushButton("Toggle Game Overlay")
            self.btn_overlay.clicked.connect(self._toggle_overlay)
            sb.addWidget(self.btn_overlay)

            act_row = QtWidgets.QHBoxLayout()
            btn_save = QtWidgets.QPushButton("Save Clip")
            btn_save.setProperty("primary", "true")
            btn_save.clicked.connect(lambda: self._save_clip(None))
            btn_30 = QtWidgets.QPushButton("30s")
            btn_30.setFixedWidth(48)
            btn_30.clicked.connect(lambda: self._save_clip(30))
            btn_shot = QtWidgets.QPushButton("Shot")
            btn_shot.setFixedWidth(54)
            btn_shot.clicked.connect(self._take_screenshot)
            act_row.addWidget(btn_save, 1)
            act_row.addWidget(btn_30)
            act_row.addWidget(btn_shot)
            sb.addLayout(act_row)

            lib_hdr = QtWidgets.QLabel("LIBRARY")
            lib_hdr.setObjectName("sectionHeader")
            self.library_header = lib_hdr
            sb.addWidget(lib_hdr)

            self.game_list = QtWidgets.QListWidget()
            self.game_list.currentItemChanged.connect(self._on_game_selected)
            sb.addWidget(self.game_list, 1)

            self.storage_label = QtWidgets.QLabel("Storage: 0 B")
            self.storage_label.setStyleSheet("color: #9ca3af; font-size: 12px;")
            self.storage_bar = QtWidgets.QProgressBar()
            self.storage_bar.setRange(0, 100)
            sb.addWidget(self.storage_label)
            sb.addWidget(self.storage_bar)

            btn_cleanup = QtWidgets.QPushButton("Run Quota Cleanup")
            btn_cleanup.clicked.connect(self._run_cleanup)
            self.btn_cleanup = btn_cleanup
            sb.addWidget(btn_cleanup)

            main_h.addWidget(sidebar)

            self.page_stack.addWidget(self._build_library_tab())
            self.page_stack.addWidget(self._build_settings_tab())
            self.page_stack.addWidget(self._build_doctor_tab())
            main_h.addWidget(self.page_stack, 1)

            self.setStatusBar(QtWidgets.QStatusBar())
            self.statusBar().showMessage("100% Local · Zero Social · Ready")

        def _build_library_tab(self) -> Any:
            tab = QtWidgets.QWidget()
            outer = QtWidgets.QHBoxLayout(tab)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.setSpacing(0)

            # Left: search + grid
            left = QtWidgets.QWidget()
            lv = QtWidgets.QVBoxLayout(left)
            lv.setContentsMargins(24, 22, 24, 20)
            lv.setSpacing(16)

            top = QtWidgets.QHBoxLayout()
            heading = QtWidgets.QVBoxLayout()
            page_title = QtWidgets.QLabel("Your game moments")
            page_title.setObjectName("pageTitle")
            self.library_subtitle = QtWidgets.QLabel("Every clutch, cleanly captured.")
            self.library_subtitle.setObjectName("mutedText")
            heading.addWidget(page_title)
            heading.addWidget(self.library_subtitle)
            top.addLayout(heading, 1)
            self.search_input = QtWidgets.QLineEdit()
            self.search_input.setPlaceholderText("Search your library...")
            self.search_input.setFixedWidth(250)
            self.search_input.textChanged.connect(self._populate_grid)
            btn_refresh = QtWidgets.QPushButton("Refresh")
            btn_refresh.clicked.connect(self.refresh_all)
            btn_folder = QtWidgets.QPushButton("Open folder")
            btn_folder.clicked.connect(self._open_clips_folder)
            top.addWidget(self.search_input, 1)
            top.addWidget(btn_refresh)
            top.addWidget(btn_folder)
            lv.addLayout(top)

            self.hero_panel = QtWidgets.QFrame()
            self.hero_panel.setObjectName("heroPanel")
            hero = QtWidgets.QHBoxLayout(self.hero_panel)
            hero.setContentsMargins(24, 20, 24, 20)
            hero.setSpacing(18)
            hero_copy = QtWidgets.QVBoxLayout()
            hero_eyebrow = QtWidgets.QLabel("FEATURED MOMENT")
            hero_eyebrow.setObjectName("heroEyebrow")
            self.hero_title = QtWidgets.QLabel("Your next great moment starts here")
            self.hero_title.setObjectName("heroTitle")
            self.hero_title.setWordWrap(True)
            self.hero_summary = QtWidgets.QLabel("Start the replay buffer to save the moments worth keeping.")
            self.hero_summary.setObjectName("heroSummary")
            self.hero_summary.setWordWrap(True)
            hero_copy.addWidget(hero_eyebrow)
            hero_copy.addWidget(self.hero_title)
            hero_copy.addWidget(self.hero_summary)
            hero_copy.addStretch()
            hero_actions = QtWidgets.QHBoxLayout()
            self.btn_featured_play = QtWidgets.QPushButton("▶  Play featured")
            self.btn_featured_play.setProperty("primary", "true")
            self.btn_featured_play.clicked.connect(self._play_featured)
            btn_hero_save = QtWidgets.QPushButton("＋  Save replay")
            btn_hero_save.clicked.connect(lambda: self._save_clip(None))
            hero_actions.addWidget(self.btn_featured_play)
            hero_actions.addWidget(btn_hero_save)
            hero_copy.addLayout(hero_actions)
            hero.addLayout(hero_copy, 1)
            lv.addWidget(self.hero_panel)

            shelf_header = QtWidgets.QHBoxLayout()
            shelf_title = QtWidgets.QLabel("Recently captured")
            shelf_title.setObjectName("shelfTitle")
            self.clip_count_label = QtWidgets.QLabel("")
            self.clip_count_label.setObjectName("mutedText")
            shelf_header.addWidget(shelf_title)
            shelf_header.addStretch()
            shelf_header.addWidget(self.clip_count_label)
            lv.addLayout(shelf_header)

            self.scroll = QtWidgets.QScrollArea()
            self.scroll.setWidgetResizable(True)
            self.grid_host = QtWidgets.QWidget()
            self.grid_layout = QtWidgets.QGridLayout(self.grid_host)
            self.grid_layout.setSpacing(14)
            self.grid_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
            self.scroll.setWidget(self.grid_host)
            lv.addWidget(self.scroll, 1)
            outer.addWidget(left, 1)

            # Right: Inspector & Toolkit
            self.inspector = QtWidgets.QFrame()
            self.inspector.setObjectName("inspector")
            self.inspector.setFixedWidth(330)
            iv = QtWidgets.QVBoxLayout(self.inspector)
            iv.setContentsMargins(16, 16, 16, 16)
            iv.setSpacing(10)

            self.insp_title = QtWidgets.QLabel("Select a clip")
            self.insp_title.setWordWrap(True)
            self.insp_title.setStyleSheet("font-size: 14px; font-weight: 700;")
            iv.addWidget(self.insp_title)

            self.insp_thumb = QtWidgets.QLabel("Click any clip to preview & edit")
            self.insp_thumb.setFixedSize(296, 166)
            self.insp_thumb.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self.insp_thumb.setStyleSheet("background-color: #050507; border: 1px solid #272730; border-radius: 8px; color: #9ca3af;")
            iv.addWidget(self.insp_thumb)

            play_row = QtWidgets.QHBoxLayout()
            btn_play = QtWidgets.QPushButton("Play Clip")
            btn_play.setProperty("primary", "true")
            btn_play.clicked.connect(self._play_selected)
            self.btn_fav = QtWidgets.QPushButton("☆ Favorite")
            self.btn_fav.clicked.connect(self._toggle_selected_fav)
            play_row.addWidget(btn_play, 1)
            play_row.addWidget(self.btn_fav)
            iv.addLayout(play_row)

            # Trim Box
            trim_box = QtWidgets.QFrame()
            trim_box.setObjectName("toolBox")
            tb = QtWidgets.QVBoxLayout(trim_box)
            tb.setContentsMargins(10, 10, 10, 10)
            th = QtWidgets.QLabel("TRIM CLIP (SECONDS)")
            th.setObjectName("sectionHeader")
            tb.addWidget(th)
            tr_row = QtWidgets.QHBoxLayout()
            self.trim_start = QtWidgets.QDoubleSpinBox()
            self.trim_start.setRange(0.0, 86400.0)
            self.trim_start.setSingleStep(0.5)
            self.trim_end = QtWidgets.QDoubleSpinBox()
            self.trim_end.setRange(0.5, 86400.0)
            self.trim_end.setValue(10.0)
            self.trim_end.setSingleStep(0.5)
            tr_row.addWidget(QtWidgets.QLabel("Start"))
            tr_row.addWidget(self.trim_start)
            tr_row.addWidget(QtWidgets.QLabel("End"))
            tr_row.addWidget(self.trim_end)
            tb.addLayout(tr_row)
            tb_btns = QtWidgets.QHBoxLayout()
            b_fast = QtWidgets.QPushButton("Fast Trim")
            b_fast.clicked.connect(lambda: self._do_trim(False))
            b_acc = QtWidgets.QPushButton("Accurate")
            b_acc.clicked.connect(lambda: self._do_trim(True))
            tb_btns.addWidget(b_fast)
            tb_btns.addWidget(b_acc)
            tb.addLayout(tb_btns)
            iv.addWidget(trim_box)

            # Compress & GIF Box
            comp_box = QtWidgets.QFrame()
            comp_box.setObjectName("toolBox")
            cb = QtWidgets.QVBoxLayout(comp_box)
            cb.setContentsMargins(10, 10, 10, 10)
            ch = QtWidgets.QLabel("DISCORD COMPRESS & GIF")
            ch.setObjectName("sectionHeader")
            cb.addWidget(ch)
            c_row = QtWidgets.QHBoxLayout()
            for mb in (10, 25, 50):
                b = QtWidgets.QPushButton(f"{mb} MB")
                b.clicked.connect(lambda _chk=False, target=mb: self._do_compress(target))
                c_row.addWidget(b)
            b_gif = QtWidgets.QPushButton("GIF")
            b_gif.clicked.connect(self._do_gif)
            c_row.addWidget(b_gif)
            cb.addLayout(c_row)
            iv.addWidget(comp_box)

            # Audio Tracks Box
            aud_box = QtWidgets.QFrame()
            aud_box.setObjectName("toolBox")
            ab = QtWidgets.QVBoxLayout(aud_box)
            ab.setContentsMargins(10, 10, 10, 10)
            ah = QtWidgets.QLabel("AUDIO TRACKS")
            ah.setObjectName("sectionHeader")
            ab.addWidget(ah)
            a_row = QtWidgets.QHBoxLayout()
            for label, mode in (("Mute Mic", "mute-mic"), ("Mix", "mix"), ("Mute All", "mute-all"), ("MP3", "extract-mp3")):
                b = QtWidgets.QPushButton(label)
                b.clicked.connect(lambda _chk=False, m=mode: self._do_audio(m))
                a_row.addWidget(b)
            ab.addLayout(a_row)
            iv.addWidget(aud_box)

            # Tags & Delete
            tag_row = QtWidgets.QHBoxLayout()
            self.tags_input = QtWidgets.QLineEdit()
            self.tags_input.setPlaceholderText("Tags (comma separated)")
            b_tags = QtWidgets.QPushButton("Save")
            b_tags.clicked.connect(self._save_tags)
            tag_row.addWidget(self.tags_input, 1)
            tag_row.addWidget(b_tags)
            iv.addLayout(tag_row)

            iv.addStretch()
            btn_del = QtWidgets.QPushButton("Delete Clip Permanently")
            btn_del.setProperty("danger", "true")
            btn_del.clicked.connect(self._delete_selected)
            iv.addWidget(btn_del)

            outer.addWidget(self.inspector)
            return tab

        def _build_settings_tab(self) -> Any:
            tab = QtWidgets.QWidget()
            scroll = QtWidgets.QScrollArea()
            scroll.setWidgetResizable(True)
            inner = QtWidgets.QWidget()
            form = QtWidgets.QFormLayout(inner)
            form.setContentsMargins(32, 26, 32, 28)
            form.setHorizontalSpacing(24)
            form.setVerticalSpacing(14)

            rec = self.cfg["recorder"]
            gen = self.cfg["general"]
            ac = self.cfg["autoclip"]

            title = QtWidgets.QLabel("Settings")
            title.setObjectName("pageTitle")
            intro = QtWidgets.QLabel("Tune your capture setup and make Clipz feel like yours.")
            intro.setObjectName("mutedText")
            form.addRow(title)
            form.addRow(intro)
            form.addRow(self._settings_section("Capture"))

            self.s_replay = QtWidgets.QSpinBox()
            self.s_replay.setRange(5, 1800)
            self.s_replay.setValue(int(rec["replay_seconds"]))

            self.s_fps = QtWidgets.QSpinBox()
            self.s_fps.setRange(15, 240)
            self.s_fps.setValue(int(rec["fps"]))

            self.s_codec = QtWidgets.QComboBox()
            self.s_codec.addItems(["h264", "hevc", "av1", "auto"])
            self.s_codec.setCurrentText(str(rec["codec"]))

            self.s_quality = QtWidgets.QLineEdit(str(rec["quality"]))
            self.s_target = QtWidgets.QLineEdit(str(rec["capture_target"]))

            self.s_clips_dir = QtWidgets.QLineEdit(str(gen["clips_dir"]))
            self.s_storage = QtWidgets.QDoubleSpinBox()
            self.s_storage.setRange(1.0, 2000.0)
            self.s_storage.setValue(float(gen["max_storage_gb"]))

            self.s_notify = QtWidgets.QCheckBox("Show desktop notifications")
            self.s_notify.setChecked(bool(gen["notify"]))
            self.s_auto_cleanup = QtWidgets.QCheckBox("Automatically prune old clips when quota is exceeded")
            self.s_auto_cleanup.setChecked(bool(gen["auto_cleanup"]))
            self.s_organize = QtWidgets.QCheckBox("Organize clips into per-game folders")
            self.s_organize.setChecked(bool(gen["organize_by_game"]))

            self.s_only_gaming = QtWidgets.QCheckBox("Only run replay buffer when a game is detected")
            self.s_only_gaming.setChecked(bool(rec["only_record_when_gaming"]))

            self.s_autoclip = QtWidgets.QCheckBox("Enable Auto-Clipping Engine (CS2/Dota2 GSI, Logs, Audio)")
            self.s_autoclip.setChecked(bool(ac["enabled"]))

            self.s_cooldown = QtWidgets.QSpinBox()
            self.s_cooldown.setRange(0, 3600)
            self.s_cooldown.setValue(int(ac["cooldown_seconds"]))

            self.s_delay = QtWidgets.QSpinBox()
            self.s_delay.setRange(0, 300)
            self.s_delay.setValue(int(ac["post_event_delay_seconds"]))

            self.s_gsi_enabled = QtWidgets.QCheckBox("Listen for game state integration events")
            self.s_gsi_enabled.setChecked(bool(ac.get("gsi_enabled", True)))
            self.s_gsi_host = QtWidgets.QLineEdit(str(ac.get("gsi_host", "127.0.0.1")))
            self.s_gsi_port = QtWidgets.QSpinBox()
            self.s_gsi_port.setRange(1, 65535)
            self.s_gsi_port.setValue(int(ac.get("gsi_port", 7421)))
            self.s_gsi_min_multikill = QtWidgets.QSpinBox()
            self.s_gsi_min_multikill.setRange(2, 20)
            self.s_gsi_min_multikill.setValue(int(ac.get("gsi_min_multikill", 3)))
            self.s_gsi_clip_bomb_defuse = QtWidgets.QCheckBox("Clip CS2 bomb defuses")
            self.s_gsi_clip_bomb_defuse.setChecked(bool(ac.get("gsi_clip_bomb_defuse", True)))
            self.s_gsi_dota_min_streak = QtWidgets.QSpinBox()
            self.s_gsi_dota_min_streak.setRange(1, 30)
            self.s_gsi_dota_min_streak.setValue(int(ac.get("gsi_dota_min_kill_streak", 3)))
            self.s_gsi_config_dir = QtWidgets.QLineEdit(
                str(ac.get("cs2_gsi_config_dir", DEFAULT_CONFIG["autoclip"]["cs2_gsi_config_dir"]))
            )
            self.s_gsi_config_dir.setPlaceholderText("Select the CS2 cfg folder")
            self.s_gsi_browse = QtWidgets.QPushButton("Browse…")
            self.s_gsi_browse.clicked.connect(self._browse_cs2_gsi_dir)
            gsi_dir_row = QtWidgets.QHBoxLayout()
            gsi_dir_row.addWidget(self.s_gsi_config_dir, 1)
            gsi_dir_row.addWidget(self.s_gsi_browse)
            gsi_dir_widget = QtWidgets.QWidget()
            gsi_dir_widget.setLayout(gsi_dir_row)
            self.s_gsi_install = QtWidgets.QPushButton("Install / Update CS2 GSI Config")
            self.s_gsi_install.clicked.connect(self._install_cs2_gsi)

            self._autoclip_watchers = copy.deepcopy(ac.get("log_watchers", []))
            self.log_watchers_list = QtWidgets.QListWidget()
            self.log_watchers_list.setMinimumHeight(110)
            self._refresh_log_watchers()
            watcher_actions = QtWidgets.QHBoxLayout()
            add_watcher = QtWidgets.QPushButton("Add watcher")
            add_watcher.clicked.connect(self._add_log_watcher)
            edit_watcher = QtWidgets.QPushButton("Edit selected")
            edit_watcher.clicked.connect(self._edit_log_watcher)
            remove_watcher = QtWidgets.QPushButton("Remove selected")
            remove_watcher.clicked.connect(self._remove_log_watcher)
            watcher_actions.addWidget(add_watcher)
            watcher_actions.addWidget(edit_watcher)
            watcher_actions.addWidget(remove_watcher)
            watcher_container_layout = QtWidgets.QVBoxLayout()
            watcher_container_layout.setContentsMargins(0, 0, 0, 0)
            watcher_container_layout.addWidget(self.log_watchers_list)
            watcher_container_layout.addLayout(watcher_actions)
            watcher_container = QtWidgets.QWidget()
            watcher_container.setLayout(watcher_container_layout)

            self.s_audio_spike = QtWidgets.QCheckBox("Enable PipeWire Audio Spike Auto-Clipper")
            self.s_audio_spike.setChecked(bool(ac["audio_spike_enabled"]))

            self.s_audio_db = QtWidgets.QDoubleSpinBox()
            self.s_audio_db.setRange(-120.0, 0.0)
            self.s_audio_db.setDecimals(1)
            self.s_audio_db.setValue(float(ac["audio_spike_threshold_db"]))

            self.s_audio_duration = QtWidgets.QSpinBox()
            self.s_audio_duration.setRange(50, 30000)
            self.s_audio_duration.setSuffix(" ms")
            self.s_audio_duration.setValue(int(ac.get("audio_spike_duration_ms", 250)))
            self.s_audio_source = QtWidgets.QLineEdit(
                str(ac.get("audio_spike_source", "@DEFAULT_AUDIO_SOURCE@"))
            )
            self.s_audio_source.setPlaceholderText("@DEFAULT_AUDIO_SOURCE@")
            self.s_audio_label = QtWidgets.QLineEdit(str(ac.get("audio_spike_label", "AudioSpike")))

            form.addRow("Replay Buffer (seconds):", self.s_replay)
            form.addRow("Frame Rate (FPS):", self.s_fps)
            form.addRow("Video Codec:", self.s_codec)
            form.addRow("Bitrate (kbps) / Quality:", self.s_quality)
            form.addRow("Capture Target (screen / portal / DP-1):", self.s_target)
            form.addRow(self._settings_section("Library & storage"))
            form.addRow("Clip folder:", self.s_clips_dir)
            form.addRow("Max Storage Quota (GB):", self.s_storage)
            form.addRow("", self.s_organize)
            form.addRow("", self.s_auto_cleanup)
            form.addRow("", self.s_notify)
            form.addRow(self._settings_section("Auto-clipping"))
            form.addRow("", self.s_only_gaming)
            form.addRow("", self.s_autoclip)
            form.addRow("Auto-Clip Cooldown (seconds):", self.s_cooldown)
            form.addRow("Post-Event Delay (seconds):", self.s_delay)
            form.addRow(self._settings_section("Game State Integration (CS2 / Dota 2)"))
            form.addRow("", self.s_gsi_enabled)
            form.addRow("Listener address:", self.s_gsi_host)
            form.addRow("Listener port:", self.s_gsi_port)
            form.addRow("CS2 minimum multikill:", self.s_gsi_min_multikill)
            form.addRow("", self.s_gsi_clip_bomb_defuse)
            form.addRow("Dota 2 minimum kill streak:", self.s_gsi_dota_min_streak)
            form.addRow("CS2 cfg folder:", gsi_dir_widget)
            form.addRow("", self.s_gsi_install)
            form.addRow(self._settings_section("Game log watchers"))
            form.addRow("Watchers and event rules:", watcher_container)
            form.addRow(self._settings_section("Audio spike trigger"))
            form.addRow("", self.s_audio_spike)
            form.addRow("Audio Spike Threshold (dBFS):", self.s_audio_db)
            form.addRow("Audio Spike Duration:", self.s_audio_duration)
            form.addRow("Audio Capture Source:", self.s_audio_source)
            form.addRow("Audio Event Label:", self.s_audio_label)
            autoclip_help = QtWidgets.QLabel(
                "Auto-clips need a matching game event source and a running replay buffer. "
                "For CS2, install the GSI config here; other games need an enabled log rule or audio trigger. "
                "This does not detect arbitrary highlights in every game."
            )
            autoclip_help.setObjectName("mutedText")
            autoclip_help.setWordWrap(True)
            form.addRow(autoclip_help)
            overlay = self.cfg.get("overlay", {})
            form.addRow(self._settings_section("In-game overlay"))
            self.s_overlay_start = QtWidgets.QCheckBox("Show the overlay when Clipz starts")
            self.s_overlay_start.setChecked(bool(overlay.get("show_on_start", False)))
            self.s_overlay_events = QtWidgets.QCheckBox("Show auto-clip detections in the overlay")
            self.s_overlay_events.setChecked(bool(overlay.get("show_auto_clip_events", True)))
            self.s_overlay_corner = QtWidgets.QComboBox()
            self.s_overlay_corner.addItems(["top-left", "top-right", "bottom-left", "bottom-right"])
            self.s_overlay_corner.setCurrentText(str(overlay.get("corner", "top-right")))
            form.addRow("", self.s_overlay_start)
            form.addRow("", self.s_overlay_events)
            form.addRow("Overlay position:", self.s_overlay_corner)

            form.addRow(self._settings_section("Keyboard shortcuts"))
            shortcut_help = QtWidgets.QLabel(
                "Shortcuts normally work while Clipz is focused. Enable global hotkeys to register them with "
                "your desktop; it may ask you to approve the bindings."
            )
            shortcut_help.setObjectName("mutedText")
            shortcut_help.setWordWrap(True)
            form.addRow(shortcut_help)
            self.s_global_shortcuts = QtWidgets.QCheckBox("Enable system-wide hotkeys (including in-game)")
            self.s_global_shortcuts.setChecked(bool(self.cfg.get("shortcuts", {}).get("global_enabled", False)))
            form.addRow("", self.s_global_shortcuts)
            shortcut_labels = {
                "save_clip": "Save replay",
                "save_30s": "Save last 30 seconds",
                "screenshot": "Take screenshot",
                "toggle_recording": "Toggle continuous recording",
                "bookmark": "Drop bookmark",
                "toggle_overlay": "Toggle game overlay",
                "open_settings": "Open settings",
            }
            configured_shortcuts = self.cfg.get("shortcuts", {})
            for key, label in shortcut_labels.items():
                editor = QtWidgets.QKeySequenceEdit(
                    QtGui.QKeySequence(str(configured_shortcuts.get(key, "")))
                )
                self.shortcut_inputs[key] = editor
                form.addRow(f"{label}:", editor)

            btn_row = QtWidgets.QHBoxLayout()
            btn_save = QtWidgets.QPushButton("Save Settings")
            btn_save.setProperty("primary", "true")
            btn_save.clicked.connect(self._save_settings)
            btn_row.addWidget(btn_save)
            btn_row.addStretch()
            form.addRow("", btn_row)

            scroll.setWidget(inner)
            lay = QtWidgets.QVBoxLayout(tab)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.addWidget(scroll)
            return tab

        def _refresh_log_watchers(self) -> None:
            self.log_watchers_list.clear()
            for watcher in self._autoclip_watchers:
                status = "ON" if watcher.get("enabled", False) else "OFF"
                name = str(watcher.get("name") or "Unnamed watcher")
                game = str(watcher.get("game") or "Game")
                rules = watcher.get("rules", [])
                item = QtWidgets.QListWidgetItem(f"{status}  {name}  ·  {game}  ·  {len(rules)} rule(s)")
                item.setToolTip(str(watcher.get("path") or "No log path configured"))
                self.log_watchers_list.addItem(item)

        def _selected_log_watcher_index(self) -> int | None:
            row = self.log_watchers_list.currentRow()
            return row if 0 <= row < len(self._autoclip_watchers) else None

        def _add_log_watcher(self) -> None:
            watcher = self._show_log_watcher_dialog()
            if watcher is not None:
                self._autoclip_watchers.append(watcher)
                self._refresh_log_watchers()
                self.log_watchers_list.setCurrentRow(len(self._autoclip_watchers) - 1)

        def _edit_log_watcher(self) -> None:
            index = self._selected_log_watcher_index()
            if index is None:
                self.statusBar().showMessage("Select a log watcher to edit.", 3000)
                return
            watcher = self._show_log_watcher_dialog(self._autoclip_watchers[index])
            if watcher is not None:
                self._autoclip_watchers[index] = watcher
                self._refresh_log_watchers()
                self.log_watchers_list.setCurrentRow(index)

        def _remove_log_watcher(self) -> None:
            index = self._selected_log_watcher_index()
            if index is None:
                self.statusBar().showMessage("Select a log watcher to remove.", 3000)
                return
            self._autoclip_watchers.pop(index)
            self._refresh_log_watchers()

        def _show_log_watcher_dialog(self, existing: dict[str, Any] | None = None) -> dict[str, Any] | None:
            watcher = copy.deepcopy(existing or {})
            dialog = QtWidgets.QDialog(self)
            dialog.setWindowTitle("Edit game log watcher" if existing else "Add game log watcher")
            dialog.setMinimumWidth(650)
            layout = QtWidgets.QVBoxLayout(dialog)
            form = QtWidgets.QFormLayout()

            name_input = QtWidgets.QLineEdit(str(watcher.get("name", "")))
            game_input = QtWidgets.QLineEdit(str(watcher.get("game", "")))
            path_input = QtWidgets.QLineEdit(str(watcher.get("path", "")))
            path_input.setPlaceholderText("Path to the game's log file")
            enabled_input = QtWidgets.QCheckBox("Enable this watcher")
            enabled_input.setChecked(bool(watcher.get("enabled", False)))
            form.addRow("Watcher name:", name_input)
            form.addRow("Game name:", game_input)
            form.addRow("Log file path:", path_input)
            form.addRow("", enabled_input)
            layout.addLayout(form)

            rules_label = QtWidgets.QLabel("Event rules (case-insensitive regular expressions)")
            rules_label.setObjectName("settingsSection")
            layout.addWidget(rules_label)
            rules_table = QtWidgets.QTableWidget()
            rules_table.setColumnCount(2)
            rules_table.setHorizontalHeaderLabels(["Clip label", "Match pattern"])
            rules_table.horizontalHeader().setSectionResizeMode(
                0, QtWidgets.QHeaderView.ResizeMode.ResizeToContents
            )
            rules_table.horizontalHeader().setSectionResizeMode(
                1, QtWidgets.QHeaderView.ResizeMode.Stretch
            )
            rules_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
            rules_table.setEditTriggers(
                QtWidgets.QAbstractItemView.EditTrigger.DoubleClicked
                | QtWidgets.QAbstractItemView.EditTrigger.EditKeyPressed
                | QtWidgets.QAbstractItemView.EditTrigger.SelectedClicked
            )
            for rule in watcher.get("rules", []):
                row = rules_table.rowCount()
                rules_table.insertRow(row)
                rules_table.setItem(row, 0, QtWidgets.QTableWidgetItem(str(rule.get("label", ""))))
                rules_table.setItem(row, 1, QtWidgets.QTableWidgetItem(str(rule.get("pattern", ""))))
            rules_table.setMinimumHeight(170)
            layout.addWidget(rules_table)

            rule_actions = QtWidgets.QHBoxLayout()
            add_rule = QtWidgets.QPushButton("Add event rule")
            remove_rule = QtWidgets.QPushButton("Remove selected rule")
            rule_actions.addWidget(add_rule)
            rule_actions.addWidget(remove_rule)
            rule_actions.addStretch()
            layout.addLayout(rule_actions)

            def _add_rule() -> None:
                row = rules_table.rowCount()
                rules_table.insertRow(row)
                rules_table.setItem(row, 0, QtWidgets.QTableWidgetItem("Highlight"))
                rules_table.setItem(row, 1, QtWidgets.QTableWidgetItem(""))
                rules_table.setCurrentCell(row, 1)
                rules_table.editItem(rules_table.item(row, 1))

            def _remove_rule() -> None:
                row = rules_table.currentRow()
                if row >= 0:
                    rules_table.removeRow(row)

            add_rule.clicked.connect(_add_rule)
            remove_rule.clicked.connect(_remove_rule)

            buttons = QtWidgets.QDialogButtonBox(
                QtWidgets.QDialogButtonBox.StandardButton.Save
                | QtWidgets.QDialogButtonBox.StandardButton.Cancel
            )
            layout.addWidget(buttons)
            buttons.rejected.connect(dialog.reject)

            result: dict[str, Any] = {}

            def _save_watcher() -> None:
                name = name_input.text().strip()
                game = game_input.text().strip()
                path = path_input.text().strip()
                if not name or not game or not path:
                    QtWidgets.QMessageBox.warning(
                        dialog, "Incomplete watcher", "Enter a watcher name, game name, and log file path."
                    )
                    return

                rules: list[dict[str, str]] = []
                for row in range(rules_table.rowCount()):
                    label_item = rules_table.item(row, 0)
                    pattern_item = rules_table.item(row, 1)
                    label = label_item.text().strip() if label_item else ""
                    pattern = pattern_item.text().strip() if pattern_item else ""
                    if not label or not pattern:
                        QtWidgets.QMessageBox.warning(
                            dialog, "Incomplete event rule", f"Complete the label and pattern in rule {row + 1}."
                        )
                        return
                    try:
                        re.compile(pattern, re.IGNORECASE)
                    except re.error as exc:
                        QtWidgets.QMessageBox.warning(
                            dialog, "Invalid regular expression", f"Rule {row + 1}: {exc}"
                        )
                        return
                    previous = watcher.get("rules", [])
                    old_rule = previous[row] if row < len(previous) and isinstance(previous[row], dict) else {}
                    rules.append({**old_rule, "label": label, "pattern": pattern})

                result.update(
                    {
                        **watcher,
                        "name": name,
                        "game": game,
                        "path": path,
                        "enabled": enabled_input.isChecked(),
                        "rules": rules,
                    }
                )
                dialog.accept()

            buttons.accepted.connect(_save_watcher)
            if dialog.exec() != int(QtWidgets.QDialog.DialogCode.Accepted):
                return None
            return result

        def _browse_cs2_gsi_dir(self) -> None:
            current = self.s_gsi_config_dir.text().strip() or str(Path.home())
            chosen = QtWidgets.QFileDialog.getExistingDirectory(
                self, "Select Counter-Strike 2 cfg folder", str(Path(current).expanduser())
            )
            if chosen:
                self.s_gsi_config_dir.setText(chosen)

        def _settings_section(self, title: str) -> Any:
            label = QtWidgets.QLabel(title)
            label.setObjectName("settingsSection")
            return label

        def _build_shortcuts(self) -> None:
            for shortcut in self.shortcuts.values():
                shortcut.setParent(None)
                shortcut.deleteLater()
            self.shortcuts.clear()

            actions: dict[str, Callable[[], None]] = {
                "save_clip": lambda: self._save_clip(None),
                "save_30s": lambda: self._save_clip(30),
                "screenshot": self._take_screenshot,
                "toggle_recording": self._toggle_recording_shortcut,
                "bookmark": self._drop_bookmark,
                "toggle_overlay": self._toggle_overlay,
                "open_settings": lambda: self._show_page(1),
            }
            configured = self.cfg.get("shortcuts", {})
            for name, callback in actions.items():
                sequence = str(configured.get(name, "")).strip()
                if not sequence:
                    continue
                shortcut = QtGui.QShortcut(QtGui.QKeySequence(sequence), self)
                shortcut.setContext(QtCore.Qt.ShortcutContext.WindowShortcut)
                shortcut.activated.connect(callback)
                self.shortcuts[name] = shortcut

        def _configure_global_shortcuts(self) -> None:
            shortcut_config = self.cfg.get("shortcuts", {})
            if not shortcut_config.get("global_enabled", False):
                if self.global_shortcuts is not None:
                    self.global_shortcuts.close_session()
                return

            descriptions = {
                "save_clip": "Save the current replay",
                "save_30s": "Save the last 30 seconds",
                "screenshot": "Take a screenshot",
                "toggle_recording": "Toggle continuous recording",
                "bookmark": "Drop a bookmark",
                "toggle_overlay": "Toggle the game overlay",
            }
            shortcuts: dict[str, dict[str, str]] = {}
            for shortcut_id, description in descriptions.items():
                sequence = str(shortcut_config.get(shortcut_id, "")).strip()
                if sequence:
                    shortcuts[shortcut_id] = {
                        "description": description,
                        "preferred_trigger": portal_trigger(sequence),
                    }
            if not shortcuts:
                if self.global_shortcuts is not None:
                    self.global_shortcuts.close_session()
                self.statusBar().showMessage("No global hotkeys are configured.", 7000)
                return

            if self.global_shortcuts is None:
                portal = GlobalShortcutsPortal(self)
                portal.activated.connect(self._activate_global_shortcut)
                portal.registered.connect(
                    lambda: self.statusBar().showMessage("System-wide game hotkeys are ready.", 5000)
                )
                portal.failed.connect(
                    lambda message: self.statusBar().showMessage(f"Global hotkeys unavailable: {message}", 10000)
                )
                self.global_shortcuts = portal
            else:
                portal = self.global_shortcuts
            try:
                portal.register(shortcuts)
            except (RuntimeError, TypeError, ValueError) as exc:
                self.statusBar().showMessage(f"Global hotkeys unavailable: {exc}", 10000)

        def _activate_global_shortcut(self, shortcut_id: str) -> None:
            actions: dict[str, Callable[[], None]] = {
                "save_clip": lambda: self._save_clip(None),
                "save_30s": lambda: self._save_clip(30),
                "screenshot": self._take_screenshot,
                "toggle_recording": self._toggle_recording_shortcut,
                "bookmark": self._drop_bookmark,
                "toggle_overlay": self._toggle_overlay,
            }
            action = actions.get(shortcut_id)
            if action is not None:
                action()

        def _toggle_overlay(self) -> None:
            self.overlay_window.toggle()

        def _handle_overlay_action(self, action: str) -> None:
            if action == "save":
                self._save_clip(None)
            elif action == "screenshot":
                self._take_screenshot()

        def _poll_overlay_event(self) -> None:
            if not self.cfg.get("overlay", {}).get("show_auto_clip_events", True):
                return
            try:
                event = read_auto_clip_event()
            except (OSError, ValueError) as exc:
                self.statusBar().showMessage(f"Unable to read game overlay event: {exc}", 5000)
                return
            if event is None:
                return
            timestamp = float(event["timestamp"])
            if timestamp <= self._overlay_last_timestamp:
                return
            self._overlay_last_timestamp = timestamp
            self.overlay_window.show_auto_clip_event(
                str(event.get("game", "")),
                str(event.get("label", "Highlight")),
            )

        def _show_page(self, index: int) -> None:
            self.page_stack.setCurrentIndex(index)
            self.library_header.setVisible(index == 0)
            self.game_list.setVisible(index == 0)
            self.btn_cleanup.setVisible(index == 0)
            selected = self.nav_group.button(index)
            if selected:
                selected.setChecked(True)

        def _play_featured(self) -> None:
            clip = self.featured_clip or self.selected_clip
            if not clip:
                return
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(clip["filepath"]))

        def _toggle_recording_shortcut(self) -> None:
            if not toggle_regular_recording():
                self.statusBar().showMessage("Start the replay buffer before toggling recording", 3500)
                return
            self.statusBar().showMessage("Continuous recording toggled", 2500)

        def _build_doctor_tab(self) -> Any:
            tab = QtWidgets.QWidget()
            lay = QtWidgets.QVBoxLayout(tab)
            lay.setContentsMargins(20, 16, 20, 16)
            self.doctor_box = QtWidgets.QPlainTextEdit()
            self.doctor_box.setReadOnly(True)
            self.doctor_box.setStyleSheet('font-family: "JetBrains Mono", monospace; font-size: 12px;')
            self.doctor_box.setPlainText(run_doctor(self.cfg))
            btn_recheck = QtWidgets.QPushButton("Re-run Diagnostics")
            btn_recheck.clicked.connect(lambda: self.doctor_box.setPlainText(run_doctor(self.cfg)))
            lay.addWidget(self.doctor_box, 1)
            lay.addWidget(btn_recheck, alignment=QtCore.Qt.AlignmentFlag.AlignLeft)
            return tab

        def _build_tray(self, app_icon: Any) -> None:
            if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
                self.tray = None
                return
            self.tray = QtWidgets.QSystemTrayIcon(app_icon, self)
            self.tray.setToolTip("Clipz — Local Game Clipper")
            menu = QtWidgets.QMenu()
            menu.addAction("Open Clipz", self._show_window)
            menu.addSeparator()
            menu.addAction("Save Clip Now", lambda: self._save_clip(None))
            menu.addAction("Save Last 30s", lambda: self._save_clip(30))
            menu.addAction("Toggle Continuous Recording", toggle_regular_recording)
            menu.addAction("Take Screenshot", self._take_screenshot)
            menu.addAction("Drop Bookmark", self._drop_bookmark)
            menu.addSeparator()
            menu.addAction("Quit Clipz", self._quit_app)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(self._on_tray_activated)
            self.tray.show()

        def _on_tray_activated(self, reason: Any) -> None:
            if reason == QtWidgets.QSystemTrayIcon.ActivationReason.Trigger:
                self._show_window()

        def _show_window(self) -> None:
            self.showNormal()
            self.activateWindow()
            self.raise_()

        def _quit_app(self) -> None:
            self._force_quit = True
            self.overlay_window.hide()
            if self.global_shortcuts is not None:
                self.global_shortcuts.shutdown()
            if self._daemon_proc and self._daemon_proc.poll() is None:
                self._daemon_proc.send_signal(signal.SIGINT)
            QtWidgets.QApplication.quit()

        def closeEvent(self, event: Any) -> None:
            if self.tray and not self._force_quit:
                self.hide()
                event.ignore()
                self.statusBar().showMessage("Minimized to KDE Plasma system tray")
                return
            self.overlay_window.hide()
            if self.global_shortcuts is not None:
                self.global_shortcuts.shutdown()
            super().closeEvent(event)

        def _run_bg(self, label: str, fn: Callable[[], Any], on_done: Callable[[Any], None]) -> None:
            self.statusBar().showMessage(label)
            worker = TaskWorker(fn)

            def _ok(res: Any) -> None:
                if worker in self._workers:
                    self._workers.remove(worker)
                on_done(res)

            def _err(msg: str) -> None:
                if worker in self._workers:
                    self._workers.remove(worker)
                self.statusBar().showMessage(f"Error: {msg}", 6000)
                QtWidgets.QMessageBox.warning(self, "Clipz", msg)

            worker.finished_ok.connect(_ok)
            worker.failed.connect(_err)
            self._workers.append(worker)
            worker.start()

        def _update_daemon_status(self) -> None:
            running = read_recorder_pid() is not None
            self.status_pill.setText("Replay ON" if running else "Idle")
            self.status_pill.setProperty("live", "true" if running else "false")
            self.status_pill.style().unpolish(self.status_pill)
            self.status_pill.style().polish(self.status_pill)
            self.btn_daemon.setText("Stop Replay Buffer" if running else "Start Replay Buffer")
            self.overlay_window.set_replay_state(running, bool(self.cfg["autoclip"]["enabled"]))

        def _toggle_daemon(self) -> None:
            pid = read_recorder_pid()
            if pid is not None:
                if shutil.which("systemctl"):
                    subprocess.run(["systemctl", "--user", "stop", "clipz.service"], check=False)
                if self._daemon_proc and self._daemon_proc.poll() is None:
                    self._daemon_proc.send_signal(signal.SIGINT)
                else:
                    try:
                        os.kill(pid, signal.SIGINT)
                    except OSError:
                        pass
                self.statusBar().showMessage("Replay buffer stopped", 3000)
            else:
                exe = shutil.which("clipz")
                cmd = [exe, "daemon", "--no-ui"] if exe else [sys.executable, "-m", "clipz", "daemon", "--no-ui"]
                self._daemon_proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.statusBar().showMessage("Starting replay buffer...", 3000)
            QtCore.QTimer.singleShot(900, self._update_daemon_status)

        def refresh_all(self) -> None:
            self._update_daemon_status()
            games = self.db.list_games()
            total_clips = sum(int(g["count"]) for g in games)
            total_bytes = self.db.total_storage_bytes()
            max_gb = float(self.cfg["general"]["max_storage_gb"])
            pct = min(100, int((total_bytes / max(1.0, max_gb * (1024**3))) * 100))
            self.storage_label.setText(f"Storage: {_fmt_bytes(total_bytes)} / {max_gb:.0f} GB")
            self.storage_bar.setValue(pct)

            self.game_list.blockSignals(True)
            self.game_list.clear()

            all_item = QtWidgets.QListWidgetItem(f"All Clips ({total_clips})")
            all_item.setData(QtCore.Qt.ItemDataRole.UserRole, ("all", None))
            self.game_list.addItem(all_item)

            fav_item = QtWidgets.QListWidgetItem("★ Favorites")
            fav_item.setData(QtCore.Qt.ItemDataRole.UserRole, ("fav", None))
            self.game_list.addItem(fav_item)

            for g in games:
                it = QtWidgets.QListWidgetItem(f"{g['game']} ({g['count']})")
                it.setData(QtCore.Qt.ItemDataRole.UserRole, ("game", g["game"]))
                self.game_list.addItem(it)

            target_row = 0
            for idx in range(self.game_list.count()):
                item = self.game_list.item(idx)
                kind, val = item.data(QtCore.Qt.ItemDataRole.UserRole)
                if (self.favorites_only and kind == "fav") or (self.active_game and kind == "game" and val == self.active_game):
                    target_row = idx
                    break
            self.game_list.setCurrentRow(target_row)
            self.game_list.blockSignals(False)
            self._populate_grid()

        def _on_game_selected(self, current: Any, _prev: Any) -> None:
            if not current:
                return
            kind, val = current.data(QtCore.Qt.ItemDataRole.UserRole)
            self.favorites_only = kind == "fav"
            self.active_game = val if kind == "game" else None
            self._populate_grid()

        def _populate_grid(self) -> None:
            while self.grid_layout.count():
                item = self.grid_layout.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()

            clips = self.db.list_clips(
                game=self.active_game,
                search=self.search_input.text().strip() or None,
                favorites_only=self.favorites_only,
            )
            self.clip_count_label.setText(f"{len(clips)} clips")
            if not clips:
                self.featured_clip = None
                self.hero_title.setText("Your next great moment starts here")
                self.hero_summary.setText("Start the replay buffer to save the moments worth keeping.")
                self.btn_featured_play.setEnabled(False)
                empty = QtWidgets.QLabel("No clips yet. Start the Replay Buffer and press your hotkey or click Save Clip.")
                empty.setStyleSheet("color: #9ca3af; padding: 24px;")
                self.grid_layout.addWidget(empty, 0, 0)
                return

            self.featured_clip = clips[0]
            self.hero_title.setText(clips[0]["filename"])
            self.hero_summary.setText(
                f"{clips[0]['game']}  ·  {clips[0]['trigger_type']}  ·  "
                f"{float(clips[0].get('duration_sec') or 0):.1f}s"
            )
            self.btn_featured_play.setEnabled(True)

            cols = 3
            for idx, clip in enumerate(clips):
                sel = self.selected_clip is not None and int(self.selected_clip["id"]) == int(clip["id"])
                card = ClipCard(clip, selected=sel)
                card.clicked.connect(self._select_clip)
                self.grid_layout.addWidget(card, idx // cols, idx % cols)

        def _select_clip(self, clip: dict[str, Any]) -> None:
            self.selected_clip = clip
            self.insp_title.setText(clip["filename"])
            self.btn_fav.setText("★ Favorited" if clip.get("favorite") else "☆ Favorite")
            self.tags_input.setText(str(clip.get("tags") or ""))
            dur = max(1.0, float(clip.get("duration_sec") or 10.0))
            self.trim_start.setValue(0.0)
            self.trim_end.setValue(round(dur, 1))
            tpath = clip.get("thumbnail_path") or ""
            if tpath and Path(tpath).is_file():
                pix = QtGui.QPixmap(tpath).scaled(
                    296, 166, QtCore.Qt.AspectRatioMode.KeepAspectRatio, QtCore.Qt.TransformationMode.SmoothTransformation
                )
                self.insp_thumb.setPixmap(pix)
            else:
                self.insp_thumb.setText("No Preview")
            self._populate_grid()

        def _register_derived(self, out_path: Path, parent: dict[str, Any], trigger: str) -> None:
            if out_path.suffix.lower() not in {".mp4", ".mkv", ".webm"}:
                return
            info = probe_media(out_path)
            thumb = generate_thumbnail(out_path)
            self.db.add_clip(
                filepath=out_path,
                game=str(parent["game"]),
                trigger_type=trigger,
                duration_sec=info.duration_sec,
                size_bytes=info.size_bytes,
                width=info.width,
                height=info.height,
                fps=info.fps,
                audio_tracks=info.audio_tracks,
                thumbnail_path=str(thumb) if thumb else "",
            )

        def _save_clip(self, seconds: int | None) -> None:
            if not trigger_save_clip(trigger="Manual", seconds=seconds):
                QtWidgets.QMessageBox.information(
                    self, "Replay Buffer Idle", "Start the Replay Buffer first (click 'Start Replay Buffer' in the sidebar)."
                )
                return
            self.statusBar().showMessage("Replay save signal sent!", 3000)
            QtCore.QTimer.singleShot(1800, self.refresh_all)

        def _take_screenshot(self) -> None:
            self._run_bg(
                "Capturing GPU screenshot...",
                lambda: take_screenshot(self.cfg),
                lambda p: self.statusBar().showMessage(f"Saved screenshot: {p.name}", 4000),
            )

        def _drop_bookmark(self) -> None:
            ctx = detect_active_context(self.cfg)
            bid = self.db.add_bookmark(ctx.game_name, "Highlight")
            self.statusBar().showMessage(f"Bookmark #{bid} saved for {ctx.game_name}", 3500)

        def _open_clips_folder(self) -> None:
            folder = expand_path(str(self.cfg["general"]["clips_dir"]))
            folder.mkdir(parents=True, exist_ok=True)
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(folder)))

        def _play_selected(self) -> None:
            if not self.selected_clip:
                return
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(self.selected_clip["filepath"]))

        def _toggle_selected_fav(self) -> None:
            if not self.selected_clip:
                return
            new_fav = not bool(self.selected_clip.get("favorite"))
            self.db.update_clip(int(self.selected_clip["id"]), favorite=new_fav)
            self.selected_clip["favorite"] = 1 if new_fav else 0
            self.btn_fav.setText("★ Favorited" if new_fav else "☆ Favorite")
            self._populate_grid()

        def _save_tags(self) -> None:
            if not self.selected_clip:
                return
            self.db.update_clip(int(self.selected_clip["id"]), tags=self.tags_input.text().strip())
            self.statusBar().showMessage("Tags saved", 2500)

        def _do_trim(self, accurate: bool) -> None:
            if not self.selected_clip:
                return
            clip = dict(self.selected_clip)
            start = self.trim_start.value()
            end = self.trim_end.value()
            self._run_bg(
                "Trimming clip...",
                lambda: trim_clip(Path(clip["filepath"]), start, end, accurate=accurate),
                lambda out: (self._register_derived(out, clip, "Trimmed"), self.refresh_all(), self.statusBar().showMessage(f"Trimmed: {out.name}", 4000)),
            )

        def _do_compress(self, target_mb: int) -> None:
            if not self.selected_clip:
                return
            clip = dict(self.selected_clip)
            self._run_bg(
                f"Compressing clip under {target_mb} MB...",
                lambda: compress_for_target_size(Path(clip["filepath"]), target_mb=float(target_mb)),
                lambda out: (self._register_derived(out, clip, f"Compressed{target_mb}MB"), self.refresh_all(), self.statusBar().showMessage(f"Compressed: {out.name}", 4000)),
            )

        def _do_audio(self, mode: str) -> None:
            if not self.selected_clip:
                return
            clip = dict(self.selected_clip)
            self._run_bg(
                f"Processing audio ({mode})...",
                lambda: process_audio_tracks(Path(clip["filepath"]), mode=mode),
                lambda out: (self._register_derived(out, clip, f"Audio_{sanitize_segment(mode)}"), self.refresh_all(), self.statusBar().showMessage(f"Saved: {out.name}", 4000)),
            )

        def _do_gif(self) -> None:
            if not self.selected_clip:
                return
            clip = dict(self.selected_clip)
            start = self.trim_start.value()
            end = min(start + 5.0, max(start + 1.0, self.trim_end.value()))
            self._run_bg(
                "Exporting GIF...",
                lambda: export_gif(Path(clip["filepath"]), start, end),
                lambda out: self.statusBar().showMessage(f"GIF exported: {out.name}", 4500),
            )

        def _delete_selected(self) -> None:
            if not self.selected_clip:
                return
            ans = QtWidgets.QMessageBox.question(
                self,
                "Delete Clip",
                f"Permanently delete '{self.selected_clip['filename']}' from disk?",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            )
            if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            removed = self.db.delete_clip(int(self.selected_clip["id"]))
            if removed:
                for key in ("filepath", "thumbnail_path"):
                    if removed.get(key):
                        Path(removed[key]).unlink(missing_ok=True)
            self.selected_clip = None
            self.insp_title.setText("Select a clip")
            self.insp_thumb.setText("Click any clip to preview & edit")
            self.refresh_all()

        def _run_cleanup(self) -> None:
            removed = enforce_storage_quota(self.db, float(self.cfg["general"]["max_storage_gb"]))
            self.statusBar().showMessage(f"Quota cleanup pruned {len(removed)} clip(s)", 4000)
            self.refresh_all()

        def _save_settings(self) -> None:
            shortcut_values = {
                name: editor.keySequence().toString(QtGui.QKeySequence.SequenceFormat.PortableText).strip()
                for name, editor in self.shortcut_inputs.items()
            }
            used: dict[str, str] = {}
            for name, sequence in shortcut_values.items():
                if sequence and sequence in used:
                    first = used[sequence].replace("_", " ")
                    second = name.replace("_", " ")
                    QtWidgets.QMessageBox.warning(
                        self,
                        "Duplicate shortcut",
                        f"{sequence} is assigned to both {first} and {second}. Choose a unique shortcut or clear one.",
                    )
                    return
                if sequence:
                    used[sequence] = name
            self.cfg["recorder"]["replay_seconds"] = self.s_replay.value()
            self.cfg["recorder"]["fps"] = self.s_fps.value()
            self.cfg["recorder"]["codec"] = self.s_codec.currentText()
            self.cfg["recorder"]["quality"] = self.s_quality.text().strip() or "20000"
            self.cfg["recorder"]["capture_target"] = self.s_target.text().strip() or "screen"
            self.cfg["recorder"]["only_record_when_gaming"] = self.s_only_gaming.isChecked()
            self.cfg["general"]["clips_dir"] = self.s_clips_dir.text().strip() or "~/Videos/Clipz"
            self.cfg["general"]["max_storage_gb"] = self.s_storage.value()
            self.cfg["general"]["notify"] = self.s_notify.isChecked()
            self.cfg["general"]["auto_cleanup"] = self.s_auto_cleanup.isChecked()
            self.cfg["general"]["organize_by_game"] = self.s_organize.isChecked()
            self.cfg["autoclip"]["enabled"] = self.s_autoclip.isChecked()
            self.cfg["autoclip"]["cooldown_seconds"] = self.s_cooldown.value()
            self.cfg["autoclip"]["post_event_delay_seconds"] = self.s_delay.value()
            self.cfg["autoclip"]["gsi_enabled"] = self.s_gsi_enabled.isChecked()
            self.cfg["autoclip"]["gsi_host"] = self.s_gsi_host.text().strip() or "127.0.0.1"
            self.cfg["autoclip"]["gsi_port"] = self.s_gsi_port.value()
            self.cfg["autoclip"]["gsi_min_multikill"] = self.s_gsi_min_multikill.value()
            self.cfg["autoclip"]["gsi_clip_bomb_defuse"] = self.s_gsi_clip_bomb_defuse.isChecked()
            self.cfg["autoclip"]["gsi_dota_min_kill_streak"] = self.s_gsi_dota_min_streak.value()
            self.cfg["autoclip"]["cs2_gsi_config_dir"] = (
                self.s_gsi_config_dir.text().strip()
                or str(DEFAULT_CONFIG["autoclip"]["cs2_gsi_config_dir"])
            )
            self.cfg["autoclip"]["log_watchers"] = copy.deepcopy(self._autoclip_watchers)
            self.cfg["autoclip"]["audio_spike_enabled"] = self.s_audio_spike.isChecked()
            self.cfg["autoclip"]["audio_spike_threshold_db"] = self.s_audio_db.value()
            self.cfg["autoclip"]["audio_spike_duration_ms"] = self.s_audio_duration.value()
            self.cfg["autoclip"]["audio_spike_source"] = (
                self.s_audio_source.text().strip() or "@DEFAULT_AUDIO_SOURCE@"
            )
            self.cfg["autoclip"]["audio_spike_label"] = (
                self.s_audio_label.text().strip() or "AudioSpike"
            )
            self.cfg["overlay"]["show_on_start"] = self.s_overlay_start.isChecked()
            self.cfg["overlay"]["show_auto_clip_events"] = self.s_overlay_events.isChecked()
            self.cfg["overlay"]["corner"] = self.s_overlay_corner.currentText()
            self.cfg["shortcuts"] = {
                **shortcut_values,
                "global_enabled": self.s_global_shortcuts.isChecked(),
            }
            save_config(self.cfg)
            self.overlay_window.set_corner(self.s_overlay_corner.currentText())
            self._build_shortcuts()
            self._configure_global_shortcuts()
            self._update_daemon_status()
            self.storage_label.setText(
                f"Storage: {_fmt_bytes(self.db.total_storage_bytes())} / {self.cfg['general']['max_storage_gb']:.0f} GB"
            )
            self.refresh_all()
            self.statusBar().showMessage(
                "Settings and shortcuts saved. Restart the replay buffer to apply capture and auto-clipping changes.",
                6000,
            )

        def _install_cs2_gsi(self) -> None:
            target_dir = Path(
                self.s_gsi_config_dir.text().strip()
                or str(DEFAULT_CONFIG["autoclip"]["cs2_gsi_config_dir"])
            ).expanduser()
            out = target_dir / "gamestate_integration_clipz.cfg"
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
                out.write_text(
                    generate_cs2_gsi_config(
                        self.s_gsi_host.text().strip() or "127.0.0.1",
                        self.s_gsi_port.value(),
                    ),
                    encoding="utf-8",
                )
            except OSError as exc:
                QtWidgets.QMessageBox.warning(self, "CS2 GSI setup failed", str(exc))
                return
            self.statusBar().showMessage(f"Installed CS2 GSI config: {out}", 6000)

    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("Clipz")
    app.setDesktopFileName("clipz")
    app.setStyleSheet(KDE_DARK_RED_QSS)
    icon = build_app_icon()
    app.setWindowIcon(icon)

    win = ClipzWindow(icon)
    win.show()
    return app.exec()
