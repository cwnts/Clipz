"""Starts the command line and the background recorder in the packaged builds (clipz-cli)."""

import subprocess
import sys
from pathlib import Path

from clipz.cli import main

if __name__ == "__main__":
    if sys.argv[1:2] == ["app"]:  # the window is a program of its own, the only one that ships Qt
        app = Path(sys.executable).with_name("Clipz.exe" if sys.platform == "win32" else "Clipz")
        sys.exit(subprocess.call([str(app), *sys.argv[2:]]))
    sys.exit(main())
