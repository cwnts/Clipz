# Maintainer: Clipz Local Packaging
pkgname=clipz
pkgver=4.0.0
pkgrel=1
pkgdesc="Light, local-only game clipping with instant replay and auto-clips"
arch=('any')
url='https://github.com/cwnts/Clipz'
license=('MIT' 'OFL-1.1')
conflicts=('cachyclip')
replaces=('cachyclip')
depends=(
    'python>=3.11'
    'python-pyqt6'
    'qt6-svg'
    'qt6-multimedia'
    'qt6-multimedia-ffmpeg'
    'layer-shell-qt'
    'ffmpeg'
    'libnotify'
    'libpipewire'
    'libglvnd'
)
makedepends=('clang' 'curl')
optdepends=(
    'gpu-screen-recorder: records X11 desktops, and AMD and Intel graphics, with less work'
    'pipewire: lowest-overhead audio spike auto-clipping via pw-record'
    'kdotool: active window detection on KDE Plasma Wayland'
    'xdotool: optional active window detection on X11 (built-in fallback included)'
    'grim: optional Wayland screenshots (built-in desktop portal fallback included)'
)
options=('!debug')

build() {
    "${startdir}/packaging/linux/build-recorder.sh"
}

package() {
    local src_root="${startdir}"
    install -dm755 "${pkgdir}/usr/lib/clipz"
    cp -r "${src_root}/clipz" "${pkgdir}/usr/lib/clipz/"
    find "${pkgdir}/usr/lib/clipz" -type d -name __pycache__ -prune -exec rm -rf -- {} +
    # Nobody can write __pycache__ there later, so without this every start would compile everything again.
    python -m compileall -q -s "${pkgdir}" "${pkgdir}/usr/lib/clipz"
    chmod -R u=rwX,go=rX "${pkgdir}/usr/lib/clipz"

    install -Dm755 "${src_root}/packaging/linux/recorder/build/clipz-capture" "${pkgdir}/usr/lib/clipz/clipz-capture"
    install -Dm755 "${src_root}/bin/clipz" "${pkgdir}/usr/bin/clipz"
    install -Dm755 "${src_root}/bin/clipz-app" "${pkgdir}/usr/bin/clipz-app"
    install -Dm755 "${src_root}/bin/clipz-hook" "${pkgdir}/usr/bin/clipz-hook"

    sed 's|@BIN_DIR@|/usr/bin|g' "${src_root}/systemd/clipz.service" \
        | install -Dm644 /dev/stdin "${pkgdir}/usr/lib/systemd/user/clipz.service"
    sed 's|@BIN_DIR@|/usr/bin|g' "${src_root}/share/clipz.desktop" \
        | install -Dm644 /dev/stdin "${pkgdir}/usr/share/applications/clipz.desktop"
    sed 's|@LIB_DIR@|/usr/lib/clipz|g' "${src_root}/share/clipz-capture.desktop" \
        | install -Dm644 /dev/stdin "${pkgdir}/usr/share/applications/clipz-capture.desktop"
    install -Dm644 "${src_root}/share/clipz.svg" \
        "${pkgdir}/usr/share/icons/hicolor/scalable/apps/clipz.svg"
    install -Dm644 "${src_root}/share/ClipzCrimson.colors" \
        "${pkgdir}/usr/share/color-schemes/ClipzCrimson.colors"

    install -Dm644 "${src_root}/LICENSE" "${pkgdir}/usr/share/licenses/${pkgname}/LICENSE"
    install -Dm644 "${src_root}/clipz/ui/fonts/OFL.txt" "${pkgdir}/usr/share/licenses/${pkgname}/OFL.txt"
    install -Dm644 "${src_root}/THIRD_PARTY_NOTICES.md" \
        "${pkgdir}/usr/share/licenses/${pkgname}/THIRD_PARTY_NOTICES.md"
}
