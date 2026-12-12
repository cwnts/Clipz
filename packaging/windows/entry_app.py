"""PyInstaller entry point for the Clipz desktop app (Clipz.exe, no console window)."""

import sys

from clipz.gui import launch_desktop_app

if __name__ == "__main__":
    try:
        sys.exit(launch_desktop_app(sys.argv[1:]))
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
