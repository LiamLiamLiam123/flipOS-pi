#!/usr/bin/env bash
# Finds (default) or fixes (--apply) what goodtft/LCD-show leaves behind: no HDMI output, a desktop fighting FlipOS on the small screen.
# Every file it changes keeps a .flipos-bak copy.     Usage:  sudo flipos-lcdshow-cleanup [--apply]
[ "$EUID" -eq 0 ] || exec sudo "$0" "$@"
APPLY=0; [ "${1:-}" = "--apply" ] && APPLY=1
BOOT=/boot/firmware; [ -d "$BOOT" ] || BOOT=/boot
CFG="$BOOT/config.txt"; CMD="$BOOT/cmdline.txt"
bak(){ [ -e "$1.flipos-bak" ] || cp -a "$1" "$1.flipos-bak"; }
act(){ if [ $APPLY = 1 ]; then echo "  DONE: $*"; eval "$*"; else echo "  would run: $*"; fi; }
echo "== framebuffers (an SPI screen driver shows up as fb1):"
for f in /sys/class/graphics/fb[0-9]*; do [ -e "$f/name" ] && echo "  $(basename $f): $(cat $f/name)  $(cat $f/virtual_size)  $(cat $f/bits_per_pixel)bpp"; done
echo "== graphics lines in $CFG:"; grep -nE "^(dtoverlay|dtparam|hdmi_|display_|max_framebuffers|framebuffer|disable_|enable_|gpu_mem|\[)" "$CFG"
KMS=$(grep -cE '^dtoverlay=vc4-kms-v3d' "$CFG"); echo "== HDMI graphics driver (vc4-kms-v3d) present: $KMS   (0 = no HDMI output on a Pi 5)"
echo "== kernel command line:"; cat "$CMD"
echo "== boot target: $(systemctl get-default)   lightdm: enabled=$(systemctl is-enabled lightdm 2>&1) active=$(systemctl is-active lightdm 2>&1)"
echo "== desktop / X processes running now:"; ps -eo pid,user,args | grep -E "Xorg|Xwayland|lightdm|labwc|wayfire|startx|xinit|pcmanfm|lxsession|openbox" | grep -v grep | cut -c1-110 || true
echo "== lightdm log (last lines):"; tail -n 8 /var/log/lightdm/lightdm.log 2>/dev/null || echo "  none"
echo "== autostart leftovers (startx / fbcp / LCD-show):"; grep -nE "^[^#]*(startx|fbcp|LCD-show)" /etc/rc.local /home/*/.bash_profile /home/*/.profile /home/*/.xinitrc /root/.bash_profile 2>/dev/null || echo "  none"
echo "== X11 config files:"; ls /etc/X11/xorg.conf.d /usr/share/X11/xorg.conf.d 2>/dev/null
echo "== touch / keyboard input devices:"; grep -iE "ads7846|touch|keyboard" /proc/bus/input/devices || echo "  none"
echo; echo "== fixes:"
[ "$KMS" = 0 ] && act "bak '$CFG'; printf '\n[all]\ndtoverlay=vc4-kms-v3d\n' >> '$CFG'"
grep -qE "^(hdmi_(force_hotplug|group|mode|cvt|drive|ignore_hotplug|safe)|display_rotate|framebuffer_(width|height)|dtoverlay=vc4-fkms-v3d)" "$CFG" && act "bak '$CFG'; sed -i -E 's/^((hdmi_(force_hotplug|group|mode|cvt|drive|ignore_hotplug|safe)|display_rotate|framebuffer_(width|height)|dtoverlay=vc4-fkms-v3d).*)\$/#\\1  # disabled by FlipOS/' '$CFG'"
grep -qE "fbcon=(map:[1-9]|font:|rotate:)" "$CMD" && act "bak '$CMD'; sed -i -E 's/ ?fbcon=(map:[1-9][^ ]*|font:[^ ]*|rotate:[^ ]*)//g' '$CMD'"
grep -qw -- "fbcon=map:0" "$CMD" || act "bak '$CMD'; sed -i '1s|\$| fbcon=map:0 logo.nologo vt.global_cursor_default=0|' '$CMD'"
[ "$(systemctl get-default)" != multi-user.target ] && act "systemctl set-default multi-user.target"
systemctl is-enabled lightdm >/dev/null 2>&1 && act "systemctl disable lightdm"
for f in $(grep -rliE --exclude="*.flipos-bak*" --exclude="90-flipos-*" "fb1|fbdev|ads7846|calibration" /etc/X11/xorg.conf.d /usr/share/X11/xorg.conf.d 2>/dev/null); do act "mv '$f' '$f.flipos-bak'"; done
systemctl list-unit-files 2>/dev/null | grep -qi fbcp && act "systemctl disable --now fbcp"
for f in /etc/rc.local /home/*/.bash_profile /home/*/.profile /home/*/.xinitrc /root/.bash_profile; do
  [ -f "$f" ] && grep -qE "^[^#]*(startx|fbcp)" "$f" && act "bak '$f'; sed -i -E '/^[^#]*(startx|fbcp)/s/^/# /' '$f'"
done
if [ $APPLY = 1 ]; then echo; echo "Done. Reboot now:  sudo reboot"; else echo; echo "(report only - nothing changed. Run again with --apply to make the fixes above)"; fi
