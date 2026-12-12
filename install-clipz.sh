#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${HOME}/.local"
BIN_DIR="${PREFIX}/bin"
LIB_DIR="${PREFIX}/lib/clipz"
SYSTEMD_DIR="${HOME}/.config/systemd/user"
DESKTOP_DIR="${HOME}/.local/share/applications"
ICON_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"
COLOR_DIR="${HOME}/.local/share/color-schemes"

echo "==> Installing Clipz dependencies via pacman (CachyOS / Arch)..."
if command -v pacman >/dev/null 2>&1; then
    sudo -A pacman -S --needed --noconfirm gpu-screen-recorder ffmpeg libnotify python python-pyqt6 qt6-svg qt6-multimedia qt6-multimedia-ffmpeg
else
    echo "Warning: pacman not found. Install gpu-screen-recorder, ffmpeg, libnotify, python, and python-pyqt6 qt6-svg qt6-multimedia qt6-multimedia-ffmpeg manually."
fi

echo "==> Installing Clipz Desktop App into ${PREFIX}..."
mkdir -p "${BIN_DIR}" "${LIB_DIR}" "${SYSTEMD_DIR}" "${DESKTOP_DIR}" "${ICON_DIR}" "${COLOR_DIR}"
rm -rf "${LIB_DIR}/clipz"
cp -r "${SCRIPT_DIR}/clipz" "${LIB_DIR}/clipz"

install -m 755 "${SCRIPT_DIR}/bin/clipz" "${BIN_DIR}/clipz"
install -m 755 "${SCRIPT_DIR}/bin/clipz-app" "${BIN_DIR}/clipz-app"
install -m 755 "${SCRIPT_DIR}/bin/clipz-hook" "${BIN_DIR}/clipz-hook"

sed "s|@BIN_DIR@|${BIN_DIR}|g" "${SCRIPT_DIR}/systemd/clipz.service" > "${SYSTEMD_DIR}/clipz.service"
sed "s|@BIN_DIR@|${BIN_DIR}|g" "${SCRIPT_DIR}/share/clipz.desktop" > "${DESKTOP_DIR}/clipz.desktop"
install -m 644 "${SCRIPT_DIR}/share/clipz.svg" "${ICON_DIR}/clipz.svg"
install -m 644 "${SCRIPT_DIR}/share/ClipzCrimson.colors" "${COLOR_DIR}/ClipzCrimson.colors"

if command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${DESKTOP_DIR}" 2>/dev/null || true
fi

echo ""
echo "==> Clipz 1.3.0 installed! Launch 'Clipz' from your KDE Application Launcher or run:"
echo "  clipz-app"
echo "Enable background replay buffer on login:"
echo "  systemctl --user enable --now clipz.service"
echo "(Optional) Apply the matching Black & Dark Red KDE Plasma color scheme in System Settings -> Colors -> Clipz Crimson."
echo ""
"${BIN_DIR}/clipz" doctor || true
