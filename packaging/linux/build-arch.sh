#!/usr/bin/env bash
# Build, install and try out the Arch package in a throwaway archlinux:base-devel container (see release.yml):
#   docker run --rm -v "$PWD:/src:ro" -v "$PWD/dist:/out" archlinux:base-devel bash /src/packaging/linux/build-arch.sh
# On an Arch or CachyOS computer plain `makepkg -s` in a copy of the source does the building part.
set -euo pipefail

pacman -Syu --noconfirm --noprogressbar --needed sudo xorg-server-xvfb ttf-dejavu >/dev/null
useradd -m builder
echo "builder ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/builder
install -d -o builder /build
cp -r /src/. /build/ && rm -rf /build/.git /build/dist && chown -R builder /build
sudo -u builder bash -c 'cd /build && makepkg --syncdeps --noconfirm --noprogressbar'

package=$(ls /build/clipz-*-any.pkg.tar.zst)
pacman -U --noconfirm --noprogressbar "$package"
pacman -Qlp "$package" | grep -v "/$" | awk '{print $2}'
if bsdtar -tvf "$package" | grep -Ev " root +root "; then
    echo "The files above don't belong to root." # fakeroot sometimes stumbles in containers
    exit 1
fi
sudo -u builder env XDG_RUNTIME_DIR=/tmp xvfb-run -a -s "-screen 0 1440x900x24" \
    python -B /src/packaging/smoke_test.py --app clipz-app --cli clipz
install -m644 "$package" /out/
