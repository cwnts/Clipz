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
PACKAGES=(python python-pyqt6 qt6-svg qt6-multimedia qt6-multimedia-ffmpeg layer-shell-qt ffmpeg libnotify libpipewire libglvnd clang curl)

SELF_CONTAINED=0
for arg in "$@"; do
    case "$arg" in
        --self-contained|--bundle|--no-sudo) SELF_CONTAINED=1 ;;
    esac
done

if [ "${SELF_CONTAINED}" -eq 0 ] && command -v pacman >/dev/null 2>&1; then
    echo "==> Installing Clipz dependencies with pacman..."
    # Ask for the password in this terminal; without one, use the askpass helper or fall back to self-contained install.
    if [ -t 0 ]; then
        sudo pacman -S --needed --noconfirm "${PACKAGES[@]}" || SELF_CONTAINED=1
    else
        sudo -A pacman -S --needed --noconfirm "${PACKAGES[@]}" || SELF_CONTAINED=1
    fi
else
    SELF_CONTAINED=1
fi

# Everything that can fail comes before the installed copy is replaced, so a failed update leaves it working.
if [ "${SELF_CONTAINED}" -eq 1 ]; then
    if [ "$(uname -m)" != "x86_64" ]; then
        echo "The self-contained install needs a 64-bit Intel or AMD computer." >&2
        exit 1
    fi
    if ! python3 -c 'import sys, venv, ensurepip; raise SystemExit(sys.version_info < (3, 11))' 2>/dev/null; then
        echo "The self-contained install needs Python 3.11 or newer with its venv module (python3-venv on Debian and Ubuntu)." >&2
        exit 1
    fi
    echo "==> Downloading Qt and FFmpeg for Clipz..."
    mkdir -p "${LIB_DIR}"
    python3 -m venv --clear "${LIB_DIR}/venv.new"
    grep -i '^PyQt6' "${SCRIPT_DIR}/packaging/requirements.txt" > "${LIB_DIR}/venv.new/requirements.txt"
    "${LIB_DIR}/venv.new/bin/python" -m pip install -q --disable-pip-version-check -r "${LIB_DIR}/venv.new/requirements.txt"
    if [ ! -x "${LIB_DIR}/ffmpeg/bin/ffmpeg" ]; then
        "${LIB_DIR}/venv.new/bin/python" "${SCRIPT_DIR}/packaging/fetch_ffmpeg.py" "${LIB_DIR}/ffmpeg"
    fi
    "${LIB_DIR}/ffmpeg/bin/ffmpeg" -hide_banner -loglevel error -version >/dev/null
    (cd "${SCRIPT_DIR}" && PYTHONDONTWRITEBYTECODE=1 "${LIB_DIR}/venv.new/bin/python" -c 'import clipz.ui.window')
    rm -rf "${LIB_DIR}/venv"
    mv "${LIB_DIR}/venv.new" "${LIB_DIR}/venv"  # only its python is used, by full path, so it can move
fi

# Without Clang and PipeWire's development files there is no own recorder, and Clipz records through Qt instead.
echo "==> Building the screen recorder..."
if ! "${SCRIPT_DIR}/packaging/linux/build-recorder.sh"; then
    echo "The screen recorder could not be built, so recording needs more of the processor." >&2
    echo "It needs Clang 16 or newer and the development files of PipeWire, EGL and OpenGL." >&2
    rm -f "${SCRIPT_DIR}/packaging/linux/recorder/build/clipz-capture"
fi

echo "==> Installing Clipz ${VERSION} into ${PREFIX}..."
mkdir -p "${BIN_DIR}" "${LIB_DIR}" "${SYSTEMD_DIR}" "${DESKTOP_DIR}" "${ICON_DIR}" "${COLOR_DIR}"
rm -rf "${LIB_DIR}/clipz"
cp -r "${SCRIPT_DIR}/clipz" "${LIB_DIR}/clipz"
find "${LIB_DIR}/clipz" -type d -name __pycache__ -prune -exec rm -rf -- {} +

rm -f "${LIB_DIR}/clipz-capture" "${DESKTOP_DIR}/clipz-capture.desktop"
if [ -x "${SCRIPT_DIR}/packaging/linux/recorder/build/clipz-capture" ]; then
    install -m 755 "${SCRIPT_DIR}/packaging/linux/recorder/build/clipz-capture" "${LIB_DIR}/clipz-capture"
    sed "s|@LIB_DIR@|${LIB_DIR}|g" "${SCRIPT_DIR}/share/clipz-capture.desktop" > "${DESKTOP_DIR}/clipz-capture.desktop"
fi

if [ "${SELF_CONTAINED}" -eq 1 ]; then
    cat > "${BIN_DIR}/clipz" << 'EOF'
#!/usr/bin/env bash
set -euo pipefail
ROOT="${HOME}/.local/lib/clipz"
export PATH="${ROOT}/ffmpeg/bin:${PATH}"
export PYTHONPATH="${ROOT}${PYTHONPATH:+:${PYTHONPATH}}"
exec "${ROOT}/venv/bin/python" -m clipz "$@"
EOF
    cat > "${BIN_DIR}/clipz-app" << 'EOF'
#!/usr/bin/env bash
set -euo pipefail
ROOT="${HOME}/.local/lib/clipz"
export PATH="${ROOT}/ffmpeg/bin:${PATH}"
export PYTHONPATH="${ROOT}${PYTHONPATH:+:${PYTHONPATH}}"
exec "${ROOT}/venv/bin/python" -c "import sys; from clipz.gui import launch_desktop_app; raise SystemExit(launch_desktop_app(sys.argv[1:]))" "$@"
EOF
    cat > "${BIN_DIR}/clipz-hook" << 'EOF'
#!/usr/bin/env bash
set -euo pipefail
exec "${HOME}/.local/bin/clipz" hook "$@"
EOF
    chmod 755 "${BIN_DIR}/clipz" "${BIN_DIR}/clipz-app" "${BIN_DIR}/clipz-hook"
else
    install -m 755 "${SCRIPT_DIR}/bin/clipz" "${BIN_DIR}/clipz"
    install -m 755 "${SCRIPT_DIR}/bin/clipz-app" "${BIN_DIR}/clipz-app"
    install -m 755 "${SCRIPT_DIR}/bin/clipz-hook" "${BIN_DIR}/clipz-hook"
fi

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
