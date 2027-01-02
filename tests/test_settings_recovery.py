import tempfile
import unittest
from pathlib import Path

from clipz.config import DEFAULT_CONFIG, load_config


class SettingsRecovery(unittest.TestCase):
    def test_scalar_sections_use_defaults_and_keep_other_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            path.write_text("autoclip = false\nrecorder = 1\n[general]\nmax_storage_gb = 23\n")
            cfg = load_config(path)
            self.assertEqual(cfg["recorder"], DEFAULT_CONFIG["recorder"])
            self.assertEqual(cfg["general"]["max_storage_gb"], 23)
            self.assertFalse(cfg["autoclip"]["enabled"])
