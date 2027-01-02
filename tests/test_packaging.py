"""Checks that the packages for every system agree with the code they carry."""

from __future__ import annotations

import importlib.util
import os
import re
import sys
import unittest
from pathlib import Path

import clipz

ROOT = Path(__file__).resolve().parents[1]
FONTS = ROOT / "clipz" / "ui" / "fonts"


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _load(path: str):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(Path(path).stem, ROOT / path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestPackaging(unittest.TestCase):
    def test_the_version_is_the_same_everywhere(self) -> None:
        self.assertRegex(clipz.__version__, r"^\d+\.\d+\.\d+$")
        self.assertIn(f"\npkgver={clipz.__version__}\n", _read("PKGBUILD"))
        # These ask the code for the version, so no number may be written into them.
        for path in ("install-clipz.sh", "packaging/windows/clipz.iss", "packaging/clipz.spec", "packaging/macos/build.sh",
                     "packaging/linux/build-appimage.sh"):  # fmt: skip
            self.assertNotIn(clipz.__version__, _read(path), path)

    def test_the_arch_package_depends_on_what_the_app_imports(self) -> None:
        recipe = _read("PKGBUILD")
        for package in ("python-pyqt6", "qt6-svg", "qt6-multimedia", "layer-shell-qt", "libpipewire", "ffmpeg"):
            self.assertIn(f"'{package}'", recipe)
            self.assertIn(package, _read("install-clipz.sh"))
        self.assertIn("OFL.txt", recipe)

    def test_every_linux_package_brings_the_recorder(self) -> None:
        for path in ("PKGBUILD", "install-clipz.sh", "packaging/linux/build-appimage.sh"):
            self.assertIn("packaging/linux/build-recorder.sh", _read(path), path)
            self.assertIn("recorder/build/clipz-capture", _read(path), path)
        self.assertRegex(_read("packaging/linux/build-recorder.sh"), r"\nSHA256=[0-9a-f]{64}\n")

    def test_the_fonts_ship_with_their_licence(self) -> None:
        self.assertEqual(len(list(FONTS.glob("*.ttf"))), 4)
        self.assertIn("SIL OPEN FONT LICENSE", (FONTS / "OFL.txt").read_text(encoding="utf-8").upper())
        self.assertIn('collect_data_files("clipz")', _read("packaging/clipz.spec"))

    def test_new_modules_are_never_left_out(self) -> None:
        spec = _read("packaging/clipz.spec")
        self.assertIn('collect_submodules("clipz")', spec)
        self.assertIn('cp -r "${src_root}/clipz"', _read("PKGBUILD"))
        for folder in {module.parent for module in (ROOT / "clipz").rglob("*.py")}:
            self.assertTrue((folder / "__init__.py").is_file(), f"PyInstaller only finds packages: {folder}")

    def test_the_mac_app_is_an_ordinary_app(self) -> None:
        """PyInstaller marks it as background-only because of clipz-cli: no Dock icon, no keyboard."""
        self.assertIn('"LSBackgroundOnly": False', _read("packaging/clipz.spec"))
        self.assertIn("LSBackgroundOnly", _read("packaging/macos/build.sh"))

    def test_servers_never_look_up_this_computers_name(self) -> None:
        """The standard ones do when they start, and macOS then asks if Clipz may "find devices on local networks"."""
        for file in (ROOT / "clipz").rglob("*.py"):
            self.assertNotRegex(file.read_text(encoding="utf-8"), r"\b(Threading)?HTTPServer\(\(", file.name)

    def test_the_notices_name_everything_that_is_included(self) -> None:
        notices = _read("THIRD_PARTY_NOTICES.md")
        for name in ("Fira Sans", "SIL Open", "Qt 6", "PyQt6", "FFmpeg", "Python Software Foundation", "PyInstaller",
                     "type2-runtime", "LayerShellQt", "Blood", "gpu-screen-recorder"):  # fmt: skip
            self.assertIn(name, notices)
        for url, _checksum in _load("packaging/fetch_ffmpeg.py").BUILDS.values():
            build = url.split("/releases/download/")[1].split("/")[0]
            self.assertIn(build, notices, "the notices must name the exact ffmpeg build")

    def test_downloads_are_pinned_and_checked(self) -> None:
        fetch = _load("packaging/fetch_ffmpeg.py")
        self.assertEqual(set(fetch.BUILDS), {"windows-x86_64", "linux-x86_64", "darwin-arm64", "darwin-x86_64"})
        for url, checksum in fetch.BUILDS.values():
            self.assertRegex(checksum, r"^[0-9a-f]{64}$")
            self.assertNotIn("latest", url)
        appimage = _read("packaging/linux/build-appimage.sh")
        self.assertRegex(appimage, r"RUNTIME_SHA256=[0-9a-f]{64}\n")
        self.assertNotIn("/continuous/", appimage)

    def test_only_the_needed_ffmpeg_files_are_unpacked(self) -> None:
        place = _load("packaging/fetch_ffmpeg.py").place
        self.assertEqual(place("ffmpeg-n9-win64/bin/ffmpeg.exe"), "bin/ffmpeg.exe")
        self.assertEqual(place("ffmpeg-n9-win64/bin/avcodec-63.dll"), "bin/avcodec-63.dll")
        self.assertEqual(place("ffmpeg-n9-win64/LICENSE.txt"), "LICENSE.txt")
        self.assertEqual(place("ffmpeg-n9-linux64/lib/libavcodec.so.63.1.100"), "lib/libavcodec.so.63.1.100")
        self.assertEqual(place("ffmpeg"), "bin/ffmpeg")
        for unwanted in ("a/bin/ffplay.exe", "a/lib/avcodec.lib", "a/include/libavutil/ffversion.h", "a/doc/ffmpeg.txt",
                         "a/doc/ffmpeg-all.html", "a/lib/pkgconfig/libavutil.pc"):  # fmt: skip
            self.assertIsNone(place(unwanted), unwanted)

    def test_workflows_follow_the_repository_rules(self) -> None:
        for file in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            text = file.read_text(encoding="utf-8")
            with self.subTest(file.name):
                self.assertNotRegex(text, r"(?m)^\s*(- )?uses:", "external actions are not allowed in this repository")
                jobs = len(re.findall(r"(?m)^    runs-on:", text))
                self.assertGreater(jobs, 0)
                self.assertEqual(jobs, len(re.findall(r"(?m)^    timeout-minutes: \d+$", text)), "every job needs a limit")

    @unittest.skipIf(sys.platform == "win32", "file modes are a Unix matter")
    def test_scripts_can_be_run(self) -> None:
        for path in ("install-clipz.sh", "bin/clipz", "bin/clipz-app", "bin/clipz-hook", "packaging/linux/AppRun",
                     "packaging/linux/clipz-hook", "packaging/linux/build-appimage.sh", "packaging/macos/build.sh"):  # fmt: skip
            self.assertTrue(os.access(ROOT / path, os.X_OK), path)


if __name__ == "__main__":
    unittest.main()
