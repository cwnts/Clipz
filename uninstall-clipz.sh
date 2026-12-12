#!/usr/bin/env bash
set -euo pipefail

PREFIX="${HOME}/.local"
if command -v systemctl >/dev/null 2>&1; then
    systemctl --user disable --now clipz.service 2>/dev/null || true
fi

rm -f "${PREFIX}/bin/clipz" "${PREFIX}/bin/clipz-app" "${PREFIX}/bin/clipz-hook"
rm -rf "${PREFIX}/lib/clipz"
rm -f "${HOME}/.config/systemd/user/clipz.service"
rm -f "${HOME}/.local/share/applications/clipz.desktop"
rm -f "${XDG_CONFIG_HOME:-${HOME}/.config}/autostart/clipz.desktop"
rm -f "${HOME}/.local/share/icons/hicolor/scalable/apps/clipz.svg"
rm -f "${HOME}/.local/share/color-schemes/ClipzCrimson.colors"

if command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload 2>/dev/null || true
fi

echo "Clipz uninstalled. Your saved clips in ~/Videos/Clipz and config in ~/.config/clipz were preserved."
