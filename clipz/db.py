"""Lightweight SQLite clip & bookmark library (100% local)."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from .config import data_dir
from .games import canonical_game, legacy_names

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS clips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filepath TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    game TEXT NOT NULL,
    trigger_type TEXT NOT NULL DEFAULT 'Manual',
    created_at REAL NOT NULL,
    duration_sec REAL DEFAULT 0.0,
    size_bytes INTEGER DEFAULT 0,
    width INTEGER DEFAULT 0,
    height INTEGER DEFAULT 0,
    fps REAL DEFAULT 0.0,
    audio_tracks INTEGER DEFAULT 1,
    thumbnail_path TEXT DEFAULT '',
    favorite INTEGER NOT NULL DEFAULT 0,
    tags TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    viewed_at REAL NOT NULL DEFAULT 0,
    marks TEXT NOT NULL DEFAULT '',
    edit TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS bookmarks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    game TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT 'Highlight'
);

CREATE INDEX IF NOT EXISTS idx_clips_game ON clips(game);
CREATE INDEX IF NOT EXISTS idx_clips_created ON clips(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_clips_favorite ON clips(favorite);
"""

# Columns that came after version 2.0, with what a library made before them gets.
_ADDED = {
    "viewed_at": "REAL NOT NULL DEFAULT 0",
    "marks": "TEXT NOT NULL DEFAULT ''",  # the plays inside the clip: [[seconds, label], …]
    "edit": "TEXT NOT NULL DEFAULT ''",  # an edit that is not finished yet, see clipz.edit
}


class ClipDatabase:
    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or (data_dir() / "clips.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.executescript(SCHEMA_SQL)
            self._upgrade(conn)

    @staticmethod
    def _upgrade(conn: sqlite3.Connection) -> None:
        """Bring a library made by an older version up to date. Does nothing once it is."""

        def missing() -> list[str]:
            present = {str(row["name"]) for row in conn.execute("PRAGMA table_info(clips)")}
            return [column for column in _ADDED if column not in present]

        old_names = legacy_names()
        marks = ",".join("?" * len(old_names))
        renamed = [
            table
            for table in ("clips", "bookmarks")
            if conn.execute(f"SELECT 1 FROM {table} WHERE lower(game) IN ({marks}) LIMIT 1", list(old_names)).fetchone()
        ]
        if not renamed and not missing():
            return
        conn.execute("BEGIN IMMEDIATE")  # the app and the background engine may both get here first
        for column in missing():
            conn.execute(f"ALTER TABLE clips ADD COLUMN {column} {_ADDED[column]}")
            if column == "viewed_at":
                conn.execute("UPDATE clips SET viewed_at = created_at")  # only clips saved from now on are "New"
        for table in renamed:
            for old, new in old_names.items():
                conn.execute(f"UPDATE {table} SET game = ? WHERE lower(game) = ?", (new, old))

    def add_clip(
        self,
        filepath: Path,
        game: str,
        trigger_type: str = "Manual",
        duration_sec: float = 0.0,
        size_bytes: int = 0,
        width: int = 0,
        height: int = 0,
        fps: float = 0.0,
        audio_tracks: int = 1,
        thumbnail_path: str = "",
        created_at: float | None = None,
        viewed_at: float = 0.0,
        marks: list[tuple[float, str]] | None = None,
    ) -> int:
        """`marks` are the plays inside the clip: how many seconds into it, and what happened."""
        ts = created_at if created_at is not None else time.time()
        game = canonical_game(game)
        resolved = str(filepath.resolve())
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                """
                INSERT INTO clips (
                    filepath, filename, game, trigger_type, created_at,
                    duration_sec, size_bytes, width, height, fps,
                    audio_tracks, thumbnail_path, viewed_at, marks
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(filepath) DO UPDATE SET
                    filename=excluded.filename,
                    game=excluded.game,
                    trigger_type=excluded.trigger_type,
                    duration_sec=excluded.duration_sec,
                    size_bytes=excluded.size_bytes,
                    width=excluded.width,
                    height=excluded.height,
                    fps=excluded.fps,
                    audio_tracks=excluded.audio_tracks,
                    thumbnail_path=excluded.thumbnail_path
                """,
                (
                    resolved,
                    filepath.name,
                    game,
                    trigger_type,
                    ts,
                    duration_sec,
                    size_bytes,
                    width,
                    height,
                    fps,
                    audio_tracks,
                    thumbnail_path,
                    viewed_at,
                    json.dumps([[round(float(at), 2), str(label)] for at, label in marks]) if marks else "",
                ),
            )
            if cur.lastrowid:
                return int(cur.lastrowid)
            row = conn.execute("SELECT id FROM clips WHERE filepath = ?", (resolved,)).fetchone()
            return int(row["id"]) if row else 0

    def list_clips(
        self,
        game: str | None = None,
        search: str | None = None,
        favorites_only: bool = False,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if game:
            clauses.append("game = ?")
            params.append(game)
        if favorites_only:
            clauses.append("favorite = 1")
        if search:
            clauses.append("(filename LIKE ? OR game LIKE ? OR trigger_type LIKE ? OR tags LIKE ? OR notes LIKE ?)")
            like = f"%{search}%"
            params.extend([like, like, like, like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with closing(self._connect()) as conn, conn:
            rows = conn.execute(
                f"SELECT * FROM clips {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def get_clip(self, clip_id: int) -> dict[str, Any] | None:
        with closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        return dict(row) if row else None

    def get_clip_by_path(self, filepath: Path) -> dict[str, Any] | None:
        with closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT * FROM clips WHERE filepath = ?", (str(filepath.resolve()),)).fetchone()
        return dict(row) if row else None

    def update_clip(
        self,
        clip_id: int,
        *,
        filepath: Path | None = None,
        game: str | None = None,
        favorite: bool | None = None,
        tags: str | None = None,
        notes: str | None = None,
        thumbnail_path: str | None = None,
        viewed_at: float | None = None,
        edit: str | None = None,
    ) -> bool:
        updates: list[str] = []
        params: list[Any] = []
        if filepath is not None:
            updates.extend(["filepath = ?", "filename = ?"])
            params.extend([str(filepath.resolve()), filepath.name])
        if game is not None:
            updates.append("game = ?")
            params.append(canonical_game(game))
        if favorite is not None:
            updates.append("favorite = ?")
            params.append(1 if favorite else 0)
        if tags is not None:
            updates.append("tags = ?")
            params.append(tags)
        if notes is not None:
            updates.append("notes = ?")
            params.append(notes)
        if thumbnail_path is not None:
            updates.append("thumbnail_path = ?")
            params.append(thumbnail_path)
        if viewed_at is not None:
            updates.append("viewed_at = ?")
            params.append(viewed_at)
        if edit is not None:
            updates.append("edit = ?")
            params.append(edit)
        if not updates:
            return False
        params.append(clip_id)
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(f"UPDATE clips SET {', '.join(updates)} WHERE id = ?", params)
            return cur.rowcount > 0

    def delete_clip(self, clip_id: int) -> dict[str, Any] | None:
        clip = self.get_clip(clip_id)
        if not clip:
            return None
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM clips WHERE id = ?", (clip_id,))
        return clip

    def list_games(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn, conn:
            rows = conn.execute(
                """
                SELECT game, COUNT(*) AS count, COALESCE(SUM(size_bytes), 0) AS total_bytes
                FROM clips
                GROUP BY game
                ORDER BY count DESC, game ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def fingerprint(self) -> tuple[int, int, int]:
        """(clip count, newest id, total bytes): changes whenever a clip is added, removed or resized."""
        with closing(self._connect()) as conn, conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(MAX(id), 0) AS newest, COALESCE(SUM(size_bytes), 0) AS bytes FROM clips"
            ).fetchone()
        return (int(row["n"]), int(row["newest"]), int(row["bytes"]))

    def total_storage_bytes(self) -> int:
        with closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT COALESCE(SUM(size_bytes), 0) AS total FROM clips").fetchone()
        return int(row["total"]) if row else 0

    def oldest_non_favorites(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn, conn:
            rows = conn.execute(
                "SELECT * FROM clips WHERE favorite = 0 ORDER BY created_at ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def prune_clip(self, clip: dict[str, Any], limit_bytes: int) -> bool:
        # Keep favorites, renames and other cleanup runs from racing the unlink.
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM clips WHERE id = ? AND favorite = 0", (clip["id"],)).fetchone()
            if not row or any(row[k] != clip[k] for k in ("filepath", "thumbnail_path", "size_bytes")):
                return False
            if conn.execute("SELECT SUM(size_bytes) FROM clips").fetchone()[0] <= limit_bytes:
                return False
            path = Path(row["filepath"])
            try:
                if path.is_file():
                    path.unlink()
                elif path.exists():
                    return False
            except OSError:
                return False
            if row["thumbnail_path"] and not conn.execute(
                "SELECT 1 FROM clips WHERE id != ? AND (thumbnail_path = ? OR filepath = ?) LIMIT 1",
                (row["id"], row["thumbnail_path"], row["thumbnail_path"]),
            ).fetchone():
                thumb = Path(row["thumbnail_path"])
                try:
                    if thumb.is_file():
                        thumb.unlink()
                except OSError:
                    pass
            conn.execute("DELETE FROM clips WHERE id = ?", (row["id"],))
            return True

    def add_bookmark(self, game: str, label: str = "Highlight") -> int:
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "INSERT INTO bookmarks (created_at, game, label) VALUES (?, ?, ?)",
                (time.time(), canonical_game(game), label),
            )
            return int(cur.lastrowid or 0)

    def list_bookmarks(self, limit: int = 50) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn, conn:
            rows = conn.execute(
                "SELECT * FROM bookmarks ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
