"""PyInstaller entry point for the Clipz command line and background daemon (clipz-cli.exe)."""

import sys

from clipz.cli import main

if __name__ == "__main__":
    sys.exit(main())
