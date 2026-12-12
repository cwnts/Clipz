# Maintainer: Clipz Local Packaging
pkgname=clipz
pkgver=1.3.0
pkgrel=1
pkgdesc="Clipz - lightweight local-only game clipping app for CachyOS"
arch=('any')
license=('MIT')
conflicts=('cachyclip')
replaces=('cachyclip')
depends=('python>=3.11' 'python-pyqt6' 'qt6-svg' 'qt6-multimedia' 'qt6-multimedia-ffmpeg' 'gpu-screen-recorder' 'ffmpeg' 'libnotify')
optdepends=(
    'pipewire: audio spike auto-clipping via pw-record'
    'kdotool: active window detection on KDE Plasma Wayland'
    'xdotool: active window detection on X11'
    'grim: fallback Wayland screenshots'
    'python-dbus: system-wide hotkeys on non-KDE desktops (XDG portal)'
    'python-gobject: system-wide hotkeys on non-KDE desktops (XDG portal)'
)

package() {
    local src_root="${startdir}"
    install -dm755 "${pkgdir}/usr/lib/clipz"
    cp -r "${src_root}/clipz" "${pkgdir}/usr/lib/clipz/"
    find "${pkgdir}/usr/lib/clipz" -type d -name __pycache__ -prune -exec rm -rf -- {} +

    install -Dm755 "${src_root}/bin/clipz" "${pkgdir}/usr/bin/clipz"
    install -Dm755 "${src_root}/bin/clipz-app" "${pkgdir}/usr/bin/clipz-app"
    install -Dm755 "${src_root}/bin/clipz-hook" "${pkgdir}/usr/bin/clipz-hook"

    sed 's|@BIN_DIR@|/usr/bin|g' "${src_root}/systemd/clipz.service" \
        | install -Dm644 /dev/stdin "${pkgdir}/usr/lib/systemd/user/clipz.service"
    sed 's|@BIN_DIR@|/usr/bin|g' "${src_root}/share/clipz.desktop" \
        | install -Dm644 /dev/stdin "${pkgdir}/usr/share/applications/clipz.desktop"
    install -Dm644 "${src_root}/share/clipz.svg" \
        "${pkgdir}/usr/share/icons/hicolor/scalable/apps/clipz.svg"
    install -Dm644 "${src_root}/share/ClipzCrimson.colors" \
        "${pkgdir}/usr/share/color-schemes/ClipzCrimson.colors"
    install -Dm644 "${src_root}/LICENSE" \
        "${pkgdir}/usr/share/licenses/${pkgname}/LICENSE"
}
