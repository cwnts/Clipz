"""Dialog for creating or editing a game log watcher and its event rules."""

from __future__ import annotations

import copy
import re
from typing import Any

from PyQt6 import QtWidgets


class WatcherDialog(QtWidgets.QDialog):
    def __init__(self, parent: QtWidgets.QWidget | None, existing: dict[str, Any] | None = None) -> None:
        super().__init__(parent)
        self._watcher = copy.deepcopy(existing or {})
        self.result_watcher: dict[str, Any] | None = None
        self.setWindowTitle("Edit game log" if existing else "Add a game log")
        self.setMinimumWidth(680)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)

        heading = QtWidgets.QLabel("Game log")
        heading.setObjectName("sectionTitle")
        intro = QtWidgets.QLabel(
            "Clipz follows a game's log file and saves a clip when a new line matches one of your rules."
        )
        intro.setObjectName("mutedText")
        intro.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(intro)

        form = QtWidgets.QFormLayout()
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(10)
        self.name_input = QtWidgets.QLineEdit(str(self._watcher.get("name", "")))
        self.game_input = QtWidgets.QLineEdit(str(self._watcher.get("game", "")))
        self.path_input = QtWidgets.QLineEdit(str(self._watcher.get("path", "")))
        self.path_input.setPlaceholderText("Where the game writes its log")
        self.enabled_input = QtWidgets.QCheckBox("Use this log")
        self.enabled_input.setChecked(bool(self._watcher.get("enabled", True)))
        form.addRow("Name", self.name_input)
        form.addRow("Game", self.game_input)
        form.addRow("Log file", self.path_input)
        form.addRow("", self.enabled_input)
        layout.addLayout(form)

        rules_label = QtWidgets.QLabel("Rules")
        rules_label.setObjectName("cardTitle")
        rules_hint = QtWidgets.QLabel("Patterns are regular expressions. Upper and lower case don't matter.")
        rules_hint.setObjectName("mutedText")
        layout.addWidget(rules_label)
        layout.addWidget(rules_hint)

        self.rules_table = QtWidgets.QTableWidget()
        self.rules_table.setColumnCount(2)
        self.rules_table.setHorizontalHeaderLabels(["Name of the clip", "Line to look for"])
        header = self.rules_table.horizontalHeader()
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.rules_table.verticalHeader().setVisible(False)
        self.rules_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.rules_table.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.DoubleClicked
            | QtWidgets.QAbstractItemView.EditTrigger.EditKeyPressed
            | QtWidgets.QAbstractItemView.EditTrigger.SelectedClicked
        )
        for rule in self._watcher.get("rules", []):
            self._append_rule(str(rule.get("label", "")), str(rule.get("pattern", "")))
        self.rules_table.setMinimumHeight(190)
        layout.addWidget(self.rules_table)

        actions = QtWidgets.QHBoxLayout()
        add_rule = QtWidgets.QPushButton("Add rule")
        remove_rule = QtWidgets.QPushButton("Remove rule")
        remove_rule.setProperty("danger", "true")
        add_rule.clicked.connect(self._add_rule)
        remove_rule.clicked.connect(self._remove_rule)
        actions.addWidget(add_rule)
        actions.addWidget(remove_rule)
        actions.addStretch()
        layout.addLayout(actions)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Save | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        save = buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Save)
        if save:
            save.setProperty("primary", "true")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self._save)
        layout.addWidget(buttons)

    def _append_rule(self, label: str, pattern: str) -> int:
        row = self.rules_table.rowCount()
        self.rules_table.insertRow(row)
        self.rules_table.setItem(row, 0, QtWidgets.QTableWidgetItem(label))
        self.rules_table.setItem(row, 1, QtWidgets.QTableWidgetItem(pattern))
        return row

    def _add_rule(self) -> None:
        row = self._append_rule("Highlight", "")
        self.rules_table.setCurrentCell(row, 1)
        item = self.rules_table.item(row, 1)
        if item:
            self.rules_table.editItem(item)

    def _remove_rule(self) -> None:
        row = self.rules_table.currentRow()
        if row >= 0:
            self.rules_table.removeRow(row)

    def _warn(self, title: str, message: str) -> None:
        QtWidgets.QMessageBox.warning(self, title, message)

    def _save(self) -> None:
        name = self.name_input.text().strip()
        game = self.game_input.text().strip()
        path = self.path_input.text().strip()
        if not name or not game or not path:
            self._warn("Something is missing", "Fill in the name, the game and the log file.")
            return

        previous = self._watcher.get("rules", [])
        rules: list[dict[str, str]] = []
        for row in range(self.rules_table.rowCount()):
            label_item = self.rules_table.item(row, 0)
            pattern_item = self.rules_table.item(row, 1)
            label = label_item.text().strip() if label_item else ""
            pattern = pattern_item.text().strip() if pattern_item else ""
            if not label or not pattern:
                self._warn("Something is missing", f"Fill in both columns of rule {row + 1}.")
                return
            try:
                re.compile(pattern, re.IGNORECASE)
            except re.error as exc:
                self._warn("That pattern doesn't work", f"Rule {row + 1}: {exc}")
                return
            old_rule = previous[row] if row < len(previous) and isinstance(previous[row], dict) else {}
            rules.append({**old_rule, "label": label, "pattern": pattern})

        self.result_watcher = {
            **self._watcher,
            "name": name,
            "game": game,
            "path": path,
            "enabled": self.enabled_input.isChecked(),
            "rules": rules,
        }
        self.accept()
