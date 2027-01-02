import tempfile
import unittest
from pathlib import Path
from unittest import mock

from clipz.db import ClipDatabase
from clipz.tools import enforce_storage_quota


class StorageQuota(unittest.TestCase):
    def test_quota_rechecks_favorite_and_path_before_unlinking(self):
        with tempfile.TemporaryDirectory() as folder:
            db = ClipDatabase(Path(folder) / "clips.db")
            path = Path(folder) / "clip.mp4"
            path.write_bytes(b"keep")
            clip_id = db.add_clip(path, "Game", size_bytes=4)
            stale = db.oldest_non_favorites()
            db.update_clip(clip_id, favorite=True)
            with mock.patch.object(db, "oldest_non_favorites", return_value=stale):
                self.assertEqual(enforce_storage_quota(db, 1 / 1024**3), [])
            self.assertEqual(path.read_bytes(), b"keep")
            self.assertTrue(db.get_clip(clip_id)["favorite"])

    def test_quota_keeps_shared_thumbnail(self):
        with tempfile.TemporaryDirectory() as folder:
            db = ClipDatabase(Path(folder) / "clips.db")
            thumb = Path(folder) / "clip.jpg"
            thumb.write_bytes(b"preview")
            for suffix in ("mp4", "mkv"):
                path = thumb.with_suffix("." + suffix)
                path.write_bytes(b"clip")
                clip_id = db.add_clip(path, "Game", size_bytes=4, thumbnail_path=str(thumb))
            db.update_clip(clip_id, favorite=True)
            self.assertEqual(len(enforce_storage_quota(db, 4 / 1024**3)), 1)
            self.assertTrue(thumb.exists())
