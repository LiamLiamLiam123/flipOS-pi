#!/usr/bin/env bash
# Builds flipos-pi5.img.xz from the official Raspberry Pi OS Lite (arm64) image. Needs Debian/Ubuntu + internet + ~15 GB free.
set -euo pipefail
[ "$EUID" -eq 0 ] || exec sudo -E "$0" "$@"
ROOT="$(cd "$(dirname "$0")" && pwd)"; W="$ROOT/build"; M="$W/mnt"; mkdir -p "$W" "$M"
apt-get update && apt-get install -y qemu-user-static binfmt-support xz-utils parted e2fsprogs curl rsync
[ -f "$W/base.img" ] || { curl -L https://downloads.raspberrypi.com/raspios_lite_arm64_latest -o "$W/base.img.xz"; xz -dc "$W/base.img.xz" > "$W/base.img"; }
cp "$W/base.img" "$W/flipos-pi5.img"
truncate -s +5G "$W/flipos-pi5.img"                      # room for Kodi, Chromium, desktop
parted -s "$W/flipos-pi5.img" resizepart 2 100%
L=$(losetup -Pf --show "$W/flipos-pi5.img")
cleanup(){ for d in dev/pts dev proc sys boot/firmware ""; do umount -l "$M/$d" 2>/dev/null || true; done; losetup -d "$L" 2>/dev/null || true; }
trap cleanup EXIT
e2fsck -fy "${L}p2" || true; resize2fs "${L}p2"
mount "${L}p2" "$M"; mount "${L}p1" "$M/boot/firmware"
for d in dev dev/pts proc sys; do mount --bind "/$d" "$M/$d"; done
[ -x /usr/bin/qemu-aarch64-static ] && cp /usr/bin/qemu-aarch64-static "$M/usr/bin/" || true
cp /etc/resolv.conf "$M/etc/resolv.conf"
printf '#!/bin/sh\nexit 101\n' > "$M/usr/sbin/policy-rc.d"; chmod +x "$M/usr/sbin/policy-rc.d"
mkdir -p "$M/tmp/flipos-src"; rsync -a --exclude build --exclude .git "$ROOT/" "$M/tmp/flipos-src/"
chroot "$M" /bin/bash -c "cd /tmp/flipos-src && IMAGE_BUILD=1 PLEX=${PLEX:-1} ./install.sh"
chroot "$M" dpkg -s kodi cage xwayland lightdm >/dev/null || { echo "ERROR: kodi/cage/xwayland/lightdm missing in image"; exit 1; }
rm -rf "$M/tmp/flipos-src" "$M/usr/sbin/policy-rc.d" "$M/usr/bin/qemu-aarch64-static"; chroot "$M" apt-get clean || true
cleanup; trap - EXIT
xz -T0 -f -k "$W/flipos-pi5.img" && mv "$W/flipos-pi5.img.xz" "$ROOT/flipos-pi5.img.xz"
echo "Done: $ROOT/flipos-pi5.img.xz  (flash with Raspberry Pi Imager > Use custom)"
