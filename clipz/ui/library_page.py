"""Library page: overview cards, filter chips, clip grid and the clip inspector."""

from __future__ import annotations

from typing import Any

from PyQt6 import QtCore, QtWidgets

from ..theme import PALETTE
from . import icons
from .status import Status, format_ago, format_bytes, format_duration
from .widgets import (
    ChipBar,
    ClipGrid,
    EmptyState,
    SegmentBar,
    StatCard,
    ThumbLabel,
    load_thumbnail,
    repolish,
)

Qt = QtCore.Qt


def _caption(text: str) -> QtWidgets.QLabel:
    label = QtWidgets.QLabel(text)
    label.setObjectName("cardCaption")
    return label


class Inspector(QtWidgets.QFrame):
    """Details and editing tools for the selected clip."""

    close_requested = QtCore.pyqtSignal()
    play_requested = QtCore.pyqtSignal()
    favorite_requested = QtCore.pyqtSignal()
    folder_requested = QtCore.pyqtSignal()
    delete_requested = QtCore.pyqtSignal()
    trim_requested = QtCore.pyqtSignal(float, float, bool)
    compress_requested = QtCore.pyqtSignal(int)
    gif_requested = QtCore.pyqtSignal(float, float)
    audio_requested = QtCore.pyqtSignal(str)
    tags_requested = QtCore.pyqtSignal(str)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("inspector")
        self.setFixedWidth(372)
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        host = QtWidgets.QWidget()
        body = QtWidgets.QVBoxLayout(host)
        body.setContentsMargins(20, 18, 20, 20)
        body.setSpacing(14)
        scroll.setWidget(host)
        outer.addWidget(scroll)

        head = QtWidgets.QHBoxLayout()
        head.addWidget(_caption("CLIP DETAILS"))
        head.addStretch()
        close = QtWidgets.QPushButton()
        close.setProperty("ghost", "true")
        close.setIcon(icons.icon("x", "#a3a3b0", 16))
        close.setIconSize(QtCore.QSize(16, 16))
        close.setFixedSize(30, 30)
        close.setToolTip("Close (Esc)")
        close.clicked.connect(self.close_requested)
        head.addWidget(close)
        body.addLayout(head)

        self.thumb = ThumbLabel(12, 12)
        self.thumb.setFixedHeight(176)
        self.thumb.setCursor(Qt.CursorShape.PointingHandCursor)
        self.thumb.installEventFilter(self)
        body.addWidget(self.thumb)

        self.title = QtWidgets.QLabel("")
        self.title.setObjectName("cardTitle")
        self.title.setWordWrap(True)
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.subtitle = QtWidgets.QLabel("")
        self.subtitle.setObjectName("mutedText")
        body.addWidget(self.title)
        body.addWidget(self.subtitle)

        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)
        self._meta: dict[str, QtWidgets.QLabel] = {}
        for index, name in enumerate(("Duration", "Resolution", "Size", "Frame rate", "Audio", "Saved")):
            cell = QtWidgets.QVBoxLayout()
            cell.setSpacing(1)
            label = QtWidgets.QLabel(name.upper())
            label.setObjectName("cardCaption")
            value = QtWidgets.QLabel("—")
            value.setObjectName("settingTitle")
            cell.addWidget(label)
            cell.addWidget(value)
            grid.addLayout(cell, index // 2, index % 2)
            self._meta[name] = value
        body.addLayout(grid)

        actions = QtWidgets.QHBoxLayout()
        actions.setSpacing(8)
        self.play_button = QtWidgets.QPushButton("  Play")
        self.play_button.setProperty("primary", "true")
        self.play_button.setIcon(icons.icon("play", "#ffffff", 16))
        self.play_button.setIconSize(QtCore.QSize(14, 14))
        self.play_button.clicked.connect(self.play_requested)
        self.favorite_button = QtWidgets.QPushButton("  Favorite")
        self.favorite_button.setIcon(icons.icon("star", "#a3a3b0", 16))
        self.favorite_button.setIconSize(QtCore.QSize(16, 16))
        self.favorite_button.clicked.connect(self.favorite_requested)
        folder = QtWidgets.QPushButton()
        folder.setIcon(icons.icon("folder", "#a3a3b0", 18))
        folder.setIconSize(QtCore.QSize(18, 18))
        folder.setToolTip("Show in folder")
        folder.setFixedWidth(42)
        folder.clicked.connect(self.folder_requested)
        actions.addWidget(self.play_button, 1)
        actions.addWidget(self.favorite_button, 1)
        actions.addWidget(folder)
        body.addLayout(actions)

        self.tabs = SegmentBar(["Trim", "Share", "Audio"])
        body.addWidget(self.tabs)
        self.busy = QtWidgets.QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        self.busy.setVisible(False)
        body.addWidget(self.busy)

        self.pages = QtWidgets.QStackedWidget()
        self.pages.addWidget(self._trim_page())
        self.pages.addWidget(self._share_page())
        self.pages.addWidget(self._audio_page())
        self.tabs.changed.connect(self.pages.setCurrentIndex)
        body.addWidget(self.pages)

        body.addWidget(_caption("TAGS"))
        tags = QtWidgets.QHBoxLayout()
        tags.setSpacing(8)
        self.tags_input = QtWidgets.QLineEdit()
        self.tags_input.setPlaceholderText("clutch, funny, ace…")
        save_tags = QtWidgets.QPushButton("Save")
        save_tags.clicked.connect(lambda: self.tags_requested.emit(self.tags_input.text().strip()))
        self.tags_input.returnPressed.connect(save_tags.click)
        tags.addWidget(self.tags_input, 1)
        tags.addWidget(save_tags)
        body.addLayout(tags)

        body.addStretch()
        delete = QtWidgets.QPushButton("  Delete clip")
        delete.setProperty("danger", "true")
        delete.setIcon(icons.icon("trash", PALETTE["accent_text"], 16))
        delete.setIconSize(QtCore.QSize(16, 16))
        delete.clicked.connect(self.delete_requested)
        body.addWidget(delete)

        self._tool_buttons: list[QtWidgets.QPushButton] = self.pages.findChildren(QtWidgets.QPushButton)
        self._clip_id: int | None = None

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802
        if watched is self.thumb and event.type() == QtCore.QEvent.Type.MouseButtonRelease:
            self.play_requested.emit()
            return True
        return super().eventFilter(watched, event)

    def _trim_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QFrame()
        page.setObjectName("toolPanel")
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(10)
        self.trim_start = QtWidgets.QDoubleSpinBox()
        self.trim_start.setRange(0.0, 86400.0)
        self.trim_start.setSingleStep(0.5)
        self.trim_start.setSuffix(" s")
        self.trim_start.setMinimumWidth(90)
        self.trim_end = QtWidgets.QDoubleSpinBox()
        self.trim_end.setRange(0.5, 86400.0)
        self.trim_end.setSingleStep(0.5)
        self.trim_end.setSuffix(" s")
        self.trim_end.setMinimumWidth(90)
        for caption, spin in (("START", self.trim_start), ("END", self.trim_end)):
            cell = QtWidgets.QVBoxLayout()
            cell.setSpacing(4)
            cell.addWidget(_caption(caption))
            cell.addWidget(spin)
            row.addLayout(cell, 1)
        layout.addLayout(row)
        buttons = QtWidgets.QHBoxLayout()
        buttons.setSpacing(8)
        fast = QtWidgets.QPushButton("Fast trim")
        fast.setToolTip("Instant, lossless. Cuts at the nearest keyframe.")
        fast.clicked.connect(lambda: self.trim_requested.emit(self.trim_start.value(), self.trim_end.value(), False))
        accurate = QtWidgets.QPushButton("Accurate trim")
        accurate.setToolTip("Re-encodes for a frame-exact cut. Slower.")
        accurate.clicked.connect(lambda: self.trim_requested.emit(self.trim_start.value(), self.trim_end.value(), True))
        buttons.addWidget(fast, 1)
        buttons.addWidget(accurate, 1)
        layout.addLayout(buttons)
        hint = QtWidgets.QLabel("Creates a new clip and keeps the original.")
        hint.setObjectName("settingHint")
        layout.addWidget(hint)
        return page

    def _share_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QFrame()
        page.setObjectName("toolPanel")
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        layout.addWidget(_caption("SHRINK FOR DISCORD & CHAT"))
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        for megabytes in (10, 25, 50):
            button = QtWidgets.QPushButton(f"{megabytes} MB")
            button.clicked.connect(lambda _checked=False, mb=megabytes: self.compress_requested.emit(mb))
            row.addWidget(button, 1)
        layout.addLayout(row)
        layout.addWidget(_caption("ANIMATED GIF"))
        gif = QtWidgets.QPushButton("Export GIF from trim start")
        gif.clicked.connect(lambda: self.gif_requested.emit(self.trim_start.value(), self.trim_end.value()))
        layout.addWidget(gif)
        hint = QtWidgets.QLabel("GIFs cover up to 5 seconds from the Start time on the Trim tab.")
        hint.setObjectName("settingHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        return page

    def _audio_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QFrame()
        page.setObjectName("toolPanel")
        layout = QtWidgets.QGridLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(8)
        modes = (
            ("Mute mic", "mute-mic"),
            ("Mix tracks", "mix"),
            ("Mute all", "mute-all"),
            ("Extract MP3", "extract-mp3"),
        )
        for index, (label, mode) in enumerate(modes):
            button = QtWidgets.QPushButton(label)
            button.clicked.connect(lambda _checked=False, m=mode: self.audio_requested.emit(m))
            layout.addWidget(button, index // 2, index % 2)
        hint = QtWidgets.QLabel("Each option saves a new copy. Game and mic are separate tracks.")
        hint.setObjectName("settingHint")
        hint.setWordWrap(True)
        layout.addWidget(hint, 2, 0, 1, 2)
        return page

    def show_clip(self, clip: dict[str, Any]) -> None:
        duration = float(clip.get("duration_sec") or 0.0)
        self.thumb.set_content(
            load_thumbnail(str(clip.get("thumbnail_path") or "")),
            format_duration(duration),
            bool(clip.get("favorite")),
        )
        self.title.setText(str(clip.get("filename", "")))
        self.subtitle.setText(f"{clip.get('game', '')}  ·  {clip.get('trigger_type', '')}")
        width, height = int(clip.get("width") or 0), int(clip.get("height") or 0)
        self._meta["Duration"].setText(format_duration(duration))
        self._meta["Resolution"].setText(f"{width}×{height}" if width and height else "—")
        self._meta["Size"].setText(format_bytes(int(clip.get("size_bytes") or 0)))
        fps = float(clip.get("fps") or 0.0)
        self._meta["Frame rate"].setText(f"{fps:g} fps" if fps else "—")
        tracks = int(clip.get("audio_tracks") or 0)
        self._meta["Audio"].setText(f"{tracks} track{'s' if tracks != 1 else ''}" if tracks else "—")
        created = float(clip.get("created_at") or 0.0)
        self._meta["Saved"].setText(format_ago(created) if created else "—")
        self.set_favorite(bool(clip.get("favorite")))
        clip_id = int(clip["id"])
        if clip_id != self._clip_id:
            # Only a newly selected clip resets the editing tools; refreshes keep what you were typing.
            self._clip_id = clip_id
            self.tags_input.setText(str(clip.get("tags") or ""))
            span = max(1.0, duration or 10.0)
            self.trim_start.setValue(0.0)
            self.trim_end.setValue(round(span, 1))

    def clear(self) -> None:
        """Forget the shown clip so the next selection starts with fresh tool fields."""
        self._clip_id = None

    def set_favorite(self, favorite: bool) -> None:
        self.favorite_button.setText("  Favorited" if favorite else "  Favorite")
        self.favorite_button.setIcon(
            icons.icon("star_filled" if favorite else "star", PALETTE["warning"] if favorite else "#a3a3b0", 16)
        )
        self.thumb.set_favorite(favorite)

    def set_busy(self, busy: bool) -> None:
        self.busy.setVisible(busy)
        for button in self._tool_buttons:
            button.setEnabled(not busy)


class LibraryPage(QtWidgets.QWidget):
    search_changed = QtCore.pyqtSignal(str)
    filter_changed = QtCore.pyqtSignal(str)
    refresh_requested = QtCore.pyqtSignal()
    folder_requested = QtCore.pyqtSignal()
    save_requested = QtCore.pyqtSignal()
    clip_selected = QtCore.pyqtSignal(dict)
    clip_activated = QtCore.pyqtSignal(dict)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        main = QtWidgets.QWidget()
        self._main = main
        main.installEventFilter(self)
        column = QtWidgets.QVBoxLayout(main)
        column.setContentsMargins(34, 28, 28, 0)
        column.setSpacing(18)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(10)
        heading = QtWidgets.QVBoxLayout()
        heading.setSpacing(3)
        title = QtWidgets.QLabel("Library")
        title.setObjectName("pageTitle")
        self.subtitle = QtWidgets.QLabel("Every clutch, cleanly captured.")
        self.subtitle.setObjectName("pageSubtitle")
        heading.addWidget(title)
        heading.addWidget(self.subtitle)
        top.addLayout(heading, 3)
        self.search = QtWidgets.QLineEdit()
        self.search.setProperty("search", "true")
        self.search.setPlaceholderText("Search clips, games, tags…")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icons.icon("search", "#6c6c7a", 16), QtWidgets.QLineEdit.ActionPosition.LeadingPosition)
        self.search.setMinimumWidth(170)
        self.search.setMaximumWidth(320)
        self.search.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
        self._search_timer = QtCore.QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(180)
        self._search_timer.timeout.connect(lambda: self.search_changed.emit(self.search.text().strip()))
        self.search.textChanged.connect(lambda _text: self._search_timer.start())
        refresh = QtWidgets.QPushButton()
        refresh.setIcon(icons.icon("refresh", "#a3a3b0", 18))
        refresh.setIconSize(QtCore.QSize(18, 18))
        refresh.setToolTip("Refresh (F5)")
        refresh.setFixedSize(40, 38)
        refresh.clicked.connect(self.refresh_requested)
        folder = QtWidgets.QPushButton("  Open folder")
        folder.setIcon(icons.icon("folder", "#a3a3b0", 18))
        folder.setIconSize(QtCore.QSize(18, 18))
        folder.setFixedHeight(38)
        folder.setToolTip("Open the clips folder")
        folder.clicked.connect(self.folder_requested)
        self._folder_button = folder
        top.addWidget(self.search, 2)
        top.addWidget(refresh)
        top.addWidget(folder)
        column.addLayout(top)

        self._cards_grid = QtWidgets.QGridLayout()
        self._cards_grid.setSpacing(14)
        self._card_columns = -1
        self.replay_card = StatCard("Replay buffer", "record")
        self.autoclip_card = StatCard("Auto-clip", "bolt")
        self.hotkey_card = StatCard("Hotkeys", "keyboard")
        self.storage_card = StatCard("Storage", "drive")
        self.storage_bar = QtWidgets.QProgressBar()
        self.storage_bar.setRange(0, 100)
        self.storage_bar.setTextVisible(False)
        self.storage_card.layout().addWidget(self.storage_bar)
        self._stat_cards = [self.replay_card, self.autoclip_card, self.hotkey_card, self.storage_card]
        for card in self._stat_cards:
            card.setMinimumHeight(116)
        column.addLayout(self._cards_grid)
        self._arrange_cards(1200)

        self.chips = ChipBar()
        self.chips.selected.connect(self.filter_changed)
        column.addWidget(self.chips)

        self.grid = ClipGrid()
        self.grid.clip_selected.connect(self.clip_selected)
        self.grid.clip_activated.connect(self.clip_activated)
        column.addWidget(self.grid, 1)
        outer.addWidget(main, 1)

        self.inspector = Inspector()
        self.inspector.setVisible(False)
        outer.addWidget(self.inspector)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802
        if watched is self._main and event.type() == QtCore.QEvent.Type.Resize:
            self._arrange_cards(self._main.width())
        return super().eventFilter(watched, event)

    def _arrange_cards(self, width: int) -> None:
        """Four cards across when roomy, a 2x2 grid when tight, hidden when the inspector leaves little space."""
        columns = 4 if width >= 900 else 2 if width >= 600 else 0
        self._folder_button.setText("  Open folder" if width >= 760 else "")
        if columns == self._card_columns:
            return
        self._card_columns = columns
        for card in self._stat_cards:
            self._cards_grid.removeWidget(card)
        for index in range(4):
            self._cards_grid.setColumnStretch(index, 1 if index < max(columns, 1) else 0)
        for index, card in enumerate(self._stat_cards):
            card.setVisible(columns > 0)
            if columns:
                self._cards_grid.addWidget(card, index // columns, index % columns)

    def set_overview(self, replay: Status, autoclip: Status, hotkeys: Status) -> None:
        self.replay_card.set_content(*replay)
        self.autoclip_card.set_content(*autoclip)
        self.hotkey_card.set_content(*hotkeys)

    def set_storage(self, used_bytes: int, limit_gb: float) -> None:
        limit_bytes = max(1.0, limit_gb * 1024**3)
        percent = min(100, int(used_bytes / limit_bytes * 100))
        self.storage_bar.setValue(percent)
        self.storage_bar.setProperty("warn", "true" if percent >= 90 else "false")
        repolish(self.storage_bar)
        kind = "warn" if percent >= 90 else "off"
        self.storage_card.set_content(
            f"{format_bytes(used_bytes)}", f"of {limit_gb:.0f} GB library limit ({percent}% used)", kind
        )

    def set_filters(self, options: list[tuple[str, str]], current: str) -> None:
        self.chips.set_options(options, current)

    def set_clips(self, clips: list[dict[str, Any]], selected_id: int | None, *, filtered: bool) -> None:
        empty: EmptyState | None = None
        if not clips:
            if filtered:
                empty = EmptyState("search", "Nothing matches", "Try a different search or pick another game.")
            else:
                empty = EmptyState(
                    "film",
                    "No clips yet",
                    "Start the replay buffer, then press your save hotkey or click Save replay. "
                    "Auto-clips from CS2, Dota 2 and game logs land here automatically.",
                )
                button = QtWidgets.QPushButton("  Save a replay now")
                button.setProperty("primary", "true")
                button.setIcon(icons.icon("save", "#ffffff", 16))
                button.clicked.connect(self.save_requested)
                empty.add_button(button)
        self.grid.set_clips(clips, selected_id, empty)
        count = len(clips)
        self.subtitle.setText(
            f"{count} clip{'s' if count != 1 else ''}" + (" match your filters" if filtered else " in your library")
            if count
            else "Every clutch, cleanly captured."
        )

    def show_inspector(self, visible: bool) -> None:
        self.inspector.setVisible(visible)
