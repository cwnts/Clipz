"""Download the ffmpeg that ships inside the Clipz apps, check it against its pinned SHA-256 and unpack it.

    python packaging/fetch_ffmpeg.py <folder>

Leaves ffmpeg, ffprobe and the libraries they need in <folder>/bin (and <folder>/lib on Linux), plus LICENSE.txt.
To move to a newer build, change the address and the checksum together: GitHub shows the checksum next to each file.
"""

from __future__ import annotations

import hashlib
import io
import os
import platform
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Iterator

_BTBN = "https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-11-30-12-45/ffmpeg-n9.1-7-gb19b76de55-"
_JELLYFIN = "https://github.com/jellyfin/jellyfin-ffmpeg/releases/download/v8.1.3-2/jellyfin-ffmpeg_8.1.3-2_portable_"
BUILDS = {
    "windows-x86_64": (
        _BTBN + "win64-gpl-shared-9.1.zip",
        "65b78c3dd8e2885e1ac98f8ff39ae04fde4d88e9373fe30f24b87a4644ff3df4",
    ),
    "linux-x86_64": (
        _BTBN + "linux64-gpl-shared-9.1.tar.xz",
        "85073619134aceab23f39b27e60fc7fed27a59e15b40ad12555b172bf4b595a5",
    ),
    "darwin-arm64": (
        _JELLYFIN + "macarm64-gpl.tar.xz",
        "d898cc819e7c4e9219d6410ddbdaada0838f14bec6ff89e283639915394cb43f",
    ),
    "darwin-x86_64": (
        _JELLYFIN + "mac64-gpl.tar.xz",
        "d394180f1155f84857544a48a99869f5741ccc50c5a1f73d2797429a2b326448",
    ),
}


def files_in(name: str, archive: bytes) -> Iterator[tuple[str, bytes, str]]:
    """(path inside the archive, contents, where it links to) for every file."""
    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            for item in bundle.infolist():
                if not item.is_dir():
                    yield item.filename, bundle.read(item), ""
        return
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        for member in bundle:
            if member.issym():
                yield member.name, b"", member.linkname
            elif member.isfile():
                yield member.name, bundle.extractfile(member).read(), ""  # type: ignore[union-attr]


def place(path: str) -> str | None:
    """Where a file from the archive goes, or None for what Clipz doesn't need (ffplay, headers, manuals)."""
    parts = PurePosixPath(path).parts
    name = parts[-1]
    if name.upper().startswith("LICENSE"):
        return "LICENSE.txt"
    if name.split(".")[0] in {"ffmpeg", "ffprobe"} and name.split(".")[-1] in {"ffmpeg", "ffprobe", "exe"}:
        return f"bin/{name}"
    if name.endswith(".dll") and "bin" in parts:
        return f"bin/{name}"
    if ".so" in name and parts[-2] == "lib":
        return f"lib/{name}"
    return None


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    machine = {"amd64": "x86_64", "aarch64": "arm64"}.get(platform.machine().lower(), platform.machine().lower())
    url, checksum = BUILDS[f"{platform.system().lower()}-{machine}"]
    print("downloading", url)
    with urllib.request.urlopen(url, timeout=120) as response:
        archive = response.read()
    found = hashlib.sha256(archive).hexdigest()
    if found != checksum:
        raise SystemExit(f"wrong checksum for {url}\n  expected {checksum}\n  got      {found}")
    target = Path(sys.argv[1])
    for path, contents, link in files_in(url, archive):
        spot = place(path)
        if spot is None:
            continue
        file = target / spot
        file.parent.mkdir(parents=True, exist_ok=True)
        file.unlink(missing_ok=True)
        if link:
            file.symlink_to(PurePosixPath(link).name)
            continue
        file.write_bytes(contents)
        file.chmod(0o755 if spot.startswith("bin/") else 0o644)
    for file in sorted(target.rglob("*")):
        if file.is_file() and not file.is_symlink():
            print(f"  {file.relative_to(target).as_posix()}  {file.stat().st_size / 1e6:.1f} MB")
    ffmpeg = next(file for file in (target / "bin").iterdir() if file.stem == "ffmpeg")
    env = {**os.environ, "LD_LIBRARY_PATH": str((target / "lib").resolve())}
    for name in ("find_rect", "cover_rect"):  # Clipz looks for a game's pictures with them. Only GPL builds have them.
        command = [str(ffmpeg.resolve()), "-hide_banner", "-h", f"filter={name}"]
        if not subprocess.run(command, capture_output=True, text=True, env=env).stdout.startswith(f"Filter {name}"):
            raise SystemExit(f"this ffmpeg has no {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
