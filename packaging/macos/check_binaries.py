"""Fail when a program or library in an app needs a newer macOS than the app promises, or is for another processor.

    python3 packaging/macos/check_binaries.py dist/Clipz.app 14.0 arm64
"""

import re
import subprocess
import sys
from pathlib import Path

MACH_O = {b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"}


def number(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in (version.split(".") + ["0", "0"])[:2])


app, promised, machine = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
problems, newest, count = [], (0, 0), 0
for file in sorted(app.rglob("*")):
    if file.is_symlink() or not file.is_file():
        continue
    with file.open("rb") as stream:
        if stream.read(4) not in MACH_O:
            continue
    count += 1
    name = file.relative_to(app)
    kinds = subprocess.run(["lipo", "-archs", str(file)], capture_output=True, text=True, check=True).stdout.split()
    if machine not in kinds:
        problems.append(f"{name} is made for {' and '.join(kinds)}")
        continue
    commands = subprocess.run(["otool", "-arch", machine, "-l", str(file)], capture_output=True, text=True, check=True)
    needs = [number(v) for v in re.findall(r"(?:minos|cmd LC_VERSION_MIN_MACOSX\n.*\n\s+version) (\S+)", commands.stdout)]
    if needs:
        newest = max(newest, *needs)
        if max(needs) > number(promised):
            problems.append(f"{name} needs macOS {'.'.join(map(str, max(needs)))}")
print(f"{count} binaries, the newest needs macOS {'.'.join(map(str, newest))}")
if problems:
    sys.exit("Not fit for macOS " + promised + " on " + machine + ":\n  " + "\n  ".join(problems))
