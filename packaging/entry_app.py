"""Starts the desktop app in the packaged builds (Clipz.exe, Clipz.app, the AppImage)."""

import sys

if "--capture-helper" in sys.argv[1:]:
    from clipz.qt_capture import run_capture_helper

    sys.exit(run_capture_helper(sys.argv[1:]))

from clipz.gui import launch_desktop_app

if __name__ == "__main__":
    try:
        sys.exit(launch_desktop_app(sys.argv[1:]))
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
