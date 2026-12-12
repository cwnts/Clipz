# PyInstaller spec: builds dist/Clipz/ with Clipz.exe (desktop app) and clipz-cli.exe (CLI + daemon).
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).resolve().parents[1]
icon = root / "packaging" / "windows" / "clipz.ico"
hidden = collect_submodules("clipz")
datas = [(str(root / "share" / "clipz.svg"), "share")]
excludes = ["tkinter", "unittest", "pydoc_data"]

app_analysis = Analysis(
    [str(root / "packaging" / "windows" / "entry_app.py")],
    pathex=[str(root)],
    datas=datas,
    hiddenimports=hidden + ["winreg"],
    excludes=excludes,
)
cli_analysis = Analysis(
    [str(root / "packaging" / "windows" / "entry_cli.py")],
    pathex=[str(root)],
    datas=datas,
    hiddenimports=hidden + ["winreg"],
    excludes=excludes + ["PyQt6"],  # the CLI and daemon never touch Qt
)
app_pyz = PYZ(app_analysis.pure)
cli_pyz = PYZ(cli_analysis.pure)

app_exe = EXE(
    app_pyz,
    app_analysis.scripts,
    [],
    exclude_binaries=True,
    name="Clipz",
    console=False,
    icon=str(icon) if icon.is_file() else None,
)
cli_exe = EXE(
    cli_pyz,
    cli_analysis.scripts,
    [],
    exclude_binaries=True,
    name="clipz-cli",
    console=True,
    icon=str(icon) if icon.is_file() else None,
)
coll = COLLECT(
    app_exe,
    app_analysis.binaries,
    app_analysis.datas,
    cli_exe,
    cli_analysis.binaries,
    cli_analysis.datas,
    strip=False,
    upx=False,
    name="Clipz",
)
