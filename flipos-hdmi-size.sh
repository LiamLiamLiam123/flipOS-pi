#!/usr/bin/env bash
# HDMI helper for TVs.
#   sudo flipos-hdmi-size overscan 3         DESKTOP: shrink the picture 3 % on every side so a TV that crops the edges shows it all (live, kept across boots)
#   sudo flipos-hdmi-size overscan 0         off
#   sudo flipos-hdmi-size 1280x720           force this size from boot (desktop AND Kodi), for a TV that does not report its size
#                                            (TV-safe sizes: 1280x720, 1920x1080. If the screen ever stays black: SSH in and run  sudo flipos-hdmi-size auto)
#   sudo flipos-hdmi-size auto               remove the forced size and the overscan setting
# Kodi has its own overscan setting: Settings > System > Display > Video calibration.
[ "$EUID" -eq 0 ] || exec sudo -E "$0" "$@"
CL=/boot/firmware/cmdline.txt; [ -f "$CL" ] || CL=/boot/cmdline.txt
ETC=/etc/flipos; mkdir -p "$ETC"
usage(){ echo "usage: flipos-hdmi-size overscan PERCENT | WIDTHxHEIGHT | auto      (e.g. overscan 3)"; exit 1; }
X="env DISPLAY=:0 XAUTHORITY=/var/run/lightdm/root/:0 xrandr"
RES=$(cat "$ETC/hdmi.res" 2>/dev/null)
case "${1:-}" in
  auto) RES=""; rm -f "$ETC/hdmi.res" "$ETC/hdmi.overscan"; PCT=0;;
  overscan) PCT="${2:-}"; echo "$PCT" | grep -qE '^[0-9]{1,2}(\.[0-9])?$' || usage; echo "$PCT" > "$ETC/hdmi.overscan";;
  [0-9]*x[0-9]*)
    RES="$1"; echo "$RES" | grep -qE '^[0-9]{3,4}x[0-9]{3,4}$' || usage
    LISTED=$(cat /sys/class/drm/card*-HDMI-A-*/modes 2>/dev/null | sort -u)
    if ! echo " 1280x720 1920x1080 3840x2160 " | grep -q " $RES " && ! echo "$LISTED" | grep -qx "$RES" && [ -z "${FLIPOS_ANY_SIZE:-}" ]; then
      echo "$RES is a PC-style size: many TVs refuse it and the screen then stays BLACK."
      echo "Safe sizes for a TV: 1280x720 or 1920x1080 (or a size your TV listed: cat /sys/class/drm/card*-HDMI-A-*/modes)."
      echo "To force $RES anyway:  FLIPOS_ANY_SIZE=1 sudo -E flipos-hdmi-size $RES"; exit 1
    fi
    echo "$RES" > "$ETC/hdmi.res"; PCT=;;
  *) usage;;
esac
# boot options: only the size (an earlier version also wrote margins here - they are removed)
[ -e "$CL.flipos-bak" ] || cp -a "$CL" "$CL.flipos-bak"
sed -i -E 's/ ?video=HDMI-A-[12]:[^ ]*//g' "$CL"
[ -z "$RES" ] || sed -i "1s|\$| video=HDMI-A-1:${RES}@60 video=HDMI-A-2:${RES}@60|" "$CL"
# live, on the running desktop
if [ -n "${PCT:-}" ]; then
  $X 2>/dev/null | awk '/ connected/{print $1, $3}' | while read -r o geom; do
    g=${geom%%+*}; W=${g%x*}; H=${g#*x}
    echo "$g" | grep -qE '^[0-9]+x[0-9]+$' || continue
    M=$(awk -v w="$W" -v h="$H" -v p="$PCT" 'BEGIN{ if (p<=0) {print "1,0,0,0,1,0,0,0,1"; exit} k=1/(1-2*p/100); printf "%.5f,0,%.2f,0,%.5f,%.2f,0,0,1", k, -(k-1)*w/2, k, -(k-1)*h/2 }')
    $X --output "$o" --transform "$M" && echo "overscan $PCT % applied on $o ($g)" || echo "could not apply on $o"
  done
fi
echo "boot options: $(grep -o 'video=[^ ]*' "$CL" | tr '\n' ' ')"
echo "(Kodi: Settings > System > Display > Video calibration. A forced size needs a reboot.)"
