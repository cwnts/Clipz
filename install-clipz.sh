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
VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "${SCRIPT_DIR}/clipz/__init__.py")"
PACKAGES=(python python-pyqt6 qt6-svg qt6-multimedia qt6-multimedia-ffmpeg layer-shell-qt gpu-screen-recorder ffmpeg libnotify)

if command -v pacman >/dev/null 2>&1; then
    echo "==> Installing Clipz dependencies with pacman..."
    # Ask for the password in this terminal; without one, use the askpass helper.
    if [ -t 0 ]; then
        sudo pacman -S --needed --noconfirm "${PACKAGES[@]}"
    else
        sudo -A pacman -S --needed --noconfirm "${PACKAGES[@]}"
    fi
else
    echo "Warning: pacman not found. Install your distribution's packages for: ${PACKAGES[*]}"
    echo "On other distributions the Clipz AppImage from the release page is easier: it only needs gpu-screen-recorder or ffmpeg."
fi

echo "==> Installing Clipz ${VERSION} into ${PREFIX}..."
mkdir -p "${BIN_DIR}" "${LIB_DIR}" "${SYSTEMD_DIR}" "${DESKTOP_DIR}" "${ICON_DIR}" "${COLOR_DIR}"
rm -rf "${LIB_DIR}/clipz"
cp -r "${SCRIPT_DIR}/clipz" "${LIB_DIR}/clipz"
find "${LIB_DIR}/clipz" -type d -name __pycache__ -prune -exec rm -rf -- {} +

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
echo "==> Clipz ${VERSION} is installed. Open Clipz from your application launcher, or run:"
echo "  clipz-app"
echo "To keep the replay buffer running without the app open:"
echo "  systemctl --user enable --now clipz.service"
echo "On KDE Plasma you can also pick the matching colours: System Settings, Colors & Themes, Colors, Clipz Crimson."
echo ""
"${BIN_DIR}/clipz" doctor || true
