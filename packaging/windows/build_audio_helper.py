"""Compile packaging/windows/clipz_win_audio.cs with Windows' built-in .NET csc.exe (zero external SDKs)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def find_csc() -> Path | None:
    """Locate the pre-installed .NET Framework C# compiler on any Windows 10/11 system."""
    found = shutil.which("csc.exe") or shutil.which("csc")
    if found:
        return Path(found)
    windir = Path(os.environ.get("WINDIR") or "C:/Windows")
    for arch in ("Framework64", "Framework"):
        candidates = sorted((windir / "Microsoft.NET" / arch).glob("v4.*/csc.exe"))
        if candidates:
            return candidates[-1]
    return None


def build(output_exe: Path, source_cs: Path | None = None) -> Path:
    src = source_cs or (Path(__file__).resolve().parent / "clipz_win_audio.cs")
    csc = find_csc()
    if csc is None:
        raise RuntimeError("Windows C# compiler (csc.exe) was not found under %WINDIR%\\Microsoft.NET")
    output_exe.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(csc),
        "/nologo",
        "/optimize+",
        "/target:exe",
        "/platform:x64",
        f"/out:{output_exe}",
        str(src),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60.0, check=False)
    if res.returncode != 0 or not output_exe.is_file():
        raise RuntimeError(f"Failed to compile clipz-win-audio.exe:\n{res.stdout}\n{res.stderr}".strip())
    return output_exe


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python packaging/windows/build_audio_helper.py <output/clipz-win-audio.exe>")
    out = build(Path(sys.argv[1]))
    print(f"  built {out} ({out.stat().st_size / 1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
