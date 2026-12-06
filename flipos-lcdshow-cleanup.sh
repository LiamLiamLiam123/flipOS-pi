#!/usr/bin/env bash
# What goodtft/LCD-show leaves behind that fights with FlipOS (desktop on the SPI screen, console on HDMI).
# Default = REPORT ONLY.  Fix it with:  sudo flipos-lcdshow-cleanup --apply     (every change keeps a .flipos-bak copy)
[ "$EUID" -eq 0 ] || exec sudo "$0" "$@"
APPLY=0; [ "${1:-}" = "--apply" ] && APPLY=1
BOOT=/boot/firmware; [ -d "$BOOT" ] || BOOT=/boot
act(){ if [ $APPLY = 1 ]; then echo "  DONE: $*"; eval "$*"; else echo "  would run: $*"; fi; }
echo "== framebuffers (an SPI screen driver shows up as fb1):"
for f in /sys/class/graphics/fb[0-9]*; do [ -e "$f/name" ] && echo "  $(basename $f): $(cat $f/name)  $(cat $f/virtual_size)  $(cat $f/bits_per_pixel)bpp"; done
echo "== boot config ($BOOT/config.txt):"; grep -nE "^(dtoverlay|dtparam|hdmi_|display_|max_framebuffers|framebuffer|disable_)" "$BOOT/config.txt"
echo "== kernel command line:"; cat "$BOOT/cmdline.txt"
echo "== boot target: $(systemctl get-default)   lightdm: $(systemctl is-enabled lightdm 2>&1)"
echo "== X11 files mentioning fb1:"; grep -rlE "fb1" /etc/X11/xorg.conf.d /usr/share/X11/xorg.conf.d 2>/dev/null || echo "  none"
echo "== fbcp / rc.local:"; systemctl list-unit-files 2>/dev/null | grep -i fbcp; grep -n fbcp /etc/rc.local 2>/dev/null || echo "  none"
echo "== touch input devices:"; grep -iE "ads7846|touch" /proc/bus/input/devices || echo "  none"
echo; echo "== fixes:"
grep -q "fbcon=" "$BOOT/cmdline.txt" && act "cp '$BOOT/cmdline.txt' '$BOOT/cmdline.txt.flipos-bak' && sed -i -E 's/ ?fbcon=[^ ]+//g' '$BOOT/cmdline.txt'"
[ "$(systemctl get-default)" != multi-user.target ] && act "systemctl set-default multi-user.target"
systemctl is-enabled lightdm >/dev/null 2>&1 && act "systemctl disable lightdm"
for f in $(grep -rlE "fb1" /etc/X11/xorg.conf.d /usr/share/X11/xorg.conf.d 2>/dev/null); do act "mv '$f' '$f.flipos-bak'"; done
systemctl list-unit-files 2>/dev/null | grep -qi fbcp && act "systemctl disable --now fbcp"
grep -q fbcp /etc/rc.local 2>/dev/null && act "cp /etc/rc.local /etc/rc.local.flipos-bak && sed -i '/fbcp/s/^/#/' /etc/rc.local"
[ $APPLY = 1 ] && { echo; echo "Reboot now:  sudo reboot"; } || { echo; echo "(report only - nothing changed.  Re-run with --apply to make these changes)"; }
