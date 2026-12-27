# PyInstaller spec for Windows, macOS and Linux:  pyinstaller --noconfirm --clean packaging/clipz.spec
#
# Makes one folder with two programs: Clipz (the desktop app) and clipz-cli (command line and background recorder).
# On macOS that folder becomes dist/Clipz.app. ffmpeg is added afterwards, see fetch_ffmpeg.py.
import sys
from importlib.util import find_spec
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

if find_spec("_zstd") is None:
    raise SystemExit("Build with Python 3.14 or newer, made with zstd. Some games' files can't be read without it.")
if find_spec("PyQt6.QtMultimediaWidgets") is None:
    raise SystemExit("Install packaging/requirements.txt first: without PyQt6 the build would have no window.")

root = Path(SPECPATH).resolve().parent
sys.path.insert(0, str(root))

from clipz import __version__  # noqa: E402

windows, mac, linux = sys.platform == "win32", sys.platform == "darwin", sys.platform.startswith("linux")
icon = root / "packaging" / "icons" / ("clipz.icns" if mac else "clipz.ico")  # from make_icons.py

datas = [(str(root / "share" / "clipz.svg"), "share")]
datas += collect_data_files("clipz")  # the fonts, and whatever else lies next to the modules
modules = collect_submodules("clipz")
written = {".".join(file.relative_to(root).with_suffix("").parts) for file in (root / "clipz").rglob("*.py")}
missing = {name.removesuffix(".__init__") for name in written} - set(modules)
if missing:
    raise SystemExit(f"These modules would be left out of the build: {', '.join(sorted(missing))}")
engine = [name for name in modules if not name.startswith("clipz.ui") and name != "clipz.gui"]
common = {"pathex": [str(root)], "datas": datas}
unused = ["tkinter", "unittest", "pydoc_data", "test"]
native = ["compression.zstd"] + (["winreg"] if windows else [])

app = Analysis([str(root / "packaging" / "entry_app.py")], hiddenimports=modules + native, excludes=unused, **common)
cli = Analysis(
    [str(root / "packaging" / "entry_cli.py")],
    hiddenimports=engine + native,
    excludes=unused + ["PyQt6", "clipz.ui", "clipz.gui"],
    **common,
)

if linux:
    # Every desktop has these, and they have to match its graphics driver. Shipping our own copies breaks OpenGL on
    # newer systems. (The AppImage project's exclude list; libqgtk3 would load the system's GTK next to our GLib.)
    from_system = {
        "libstdc++.so.6", "libgcc_s.so.1", "libdrm.so.2", "libgbm.so.1", "libEGL.so.1", "libGL.so.1", "libGLX.so.0",
        "libGLdispatch.so.0", "libOpenGL.so.0", "libglapi.so.0", "libX11.so.6", "libX11-xcb.so.1", "libxcb.so.1",
        "libxcb-dri2.so.0", "libxcb-dri3.so.0", "libwayland-client.so.0", "libasound.so.2", "libfontconfig.so.1",
        "libfreetype.so.6", "libharfbuzz.so.0", "libfribidi.so.0", "libthai.so.0", "libexpat.so.1", "libz.so.1",
        "libuuid.so.1", "libcom_err.so.2", "libgpg-error.so.0", "libp11-kit.so.0", "libICE.so.6", "libSM.so.6",
        "libpipewire-0.3.so.0", "libqgtk3.so",
    }  # fmt: skip
    for analysis in (app, cli):
        analysis.binaries = [entry for entry in analysis.binaries if Path(entry[0]).name not in from_system]


def program(analysis, name, console):
    return EXE(
        PYZ(analysis.pure),
        analysis.scripts,
        [],
        exclude_binaries=True,
        name=name,
        console=console,
        upx=False,
        icon=str(icon) if (windows or mac) else None,
        version=version_info(name) if windows else None,
    )


def version_info(name):
    """What Explorer, Task Manager and the volume mixer show for the program."""
    from PyInstaller.utils.win32 import versioninfo as vi

    numbers = tuple(int(part) for part in __version__.split(".")) + (0,)
    texts = {
        "FileDescription": "Clipz" if name == "Clipz" else "Clipz recorder and command line",
        "ProductName": "Clipz",
        "FileVersion": __version__,
        "ProductVersion": __version__,
        "OriginalFilename": f"{name}.exe",
        "InternalName": name,
        "CompanyName": "Clipz contributors",
        "LegalCopyright": "MIT licensed, see LICENSE.txt",
    }
    strings = [vi.StringStruct(key, value) for key, value in texts.items()]
    return vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[
            vi.StringFileInfo([vi.StringTable("040904B0", strings)]),
            vi.VarFileInfo([vi.VarStruct("Translation", [1033, 1200])]),
        ],
    )


folder = COLLECT(
    program(app, "Clipz", console=False),
    app.binaries,
    app.datas,
    program(cli, "clipz-cli", console=True),
    cli.binaries,
    cli.datas,
    strip=False,
    upx=False,
    name="Clipz",
)

if mac:
    BUNDLE(
        folder,
        name="Clipz.app",
        icon=str(icon),
        bundle_identifier="io.github.cwnts.clipz",
        version=__version__,
        info_plist={
            "CFBundleDisplayName": "Clipz",
            "CFBundleVersion": __version__,
            "LSMinimumSystemVersion": "14.4",  # what PyQt6 needs; build.sh checks every library against it
            "LSApplicationCategoryType": "public.app-category.video",
            "LSBackgroundOnly": False,  # PyInstaller says True because of clipz-cli: no Dock icon, no keyboard
            "NSHighResolutionCapable": True,
            "NSMicrophoneUsageDescription": "Clipz records your voice on its own track, so your clips can include it.",
            "NSScreenCaptureUsageDescription": "Clipz records your screen to save the last moments of your game.",
            "NSAudioCaptureUsageDescription": "Clipz records the sound of your game together with the picture.",
            "NSHumanReadableCopyright": "MIT licensed. Includes Python, Qt, PyQt6 and FFmpeg under their own licences.",
        },
    )
