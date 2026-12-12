"""Library page: overview cards, filter chips and the clip grid."""

from __future__ import annotations

from typing import Any

from PyQt6 import QtCore, QtWidgets

from . import icons
from .status import Status, format_bytes
from .widgets import ChipBar, ClipGrid, EmptyState, StatCard, repolish


class LibraryPage(QtWidgets.QWidget):
    search_changed = QtCore.pyqtSignal(str)
    filter_changed = QtCore.pyqtSignal(str)
    refresh_requested = QtCore.pyqtSignal()
    folder_requested = QtCore.pyqtSignal()
    save_requested = QtCore.pyqtSignal()
    clip_selected = QtCore.pyqtSignal(dict)
    clip_context = QtCore.pyqtSignal(dict, QtCore.QPoint)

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
        self.grid.clip_context.connect(self.clip_context)
        column.addWidget(self.grid, 1)
        outer.addWidget(main, 1)


    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:  # noqa: N802
        if watched is self._main and event.type() == QtCore.QEvent.Type.Resize:
            self._arrange_cards(self._main.width())
        return super().eventFilter(watched, event)

    def _arrange_cards(self, width: int) -> None:
        """Four cards across when roomy, a 2x2 grid when tight, hidden when the window is narrow."""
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
