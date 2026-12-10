#!/usr/bin/env bash
# Force the HDMI size from boot on - for both the desktop and Kodi - even when the TV does not report its size.
# Usage:  sudo flipos-hdmi-size 1360x768      (use your TV's real size, e.g. 1920x1080)
#         sudo flipos-hdmi-size auto          (back to letting the TV decide)
[ "$EUID" -eq 0 ] || exec sudo "$0" "$@"
CL=/boot/firmware/cmdline.txt; [ -f "$CL" ] || CL=/boot/cmdline.txt
RES="${1:-}"
{ [ "$RES" = auto ] || echo "$RES" | grep -qE '^[0-9]{3,4}x[0-9]{3,4}$'; } || { echo "usage: flipos-hdmi-size WIDTHxHEIGHT   (e.g. 1920x1080)   or   auto"; exit 1; }
[ -e "$CL.flipos-bak" ] || cp -a "$CL" "$CL.flipos-bak"
sed -i -E 's/ ?video=HDMI-A-[12]:[^ ]*//g' "$CL"
if [ "$RES" != auto ]; then
  sed -i "1s|\$| video=HDMI-A-1:${RES}@60 video=HDMI-A-2:${RES}@60|" "$CL"
  mkdir -p /etc/flipos; echo "$RES" > /etc/flipos/hdmi.res
fi
echo "Done. Reboot to apply:  sudo reboot"; echo "cmdline: $(cat "$CL")"
