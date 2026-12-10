#!/usr/bin/env bash
# Force the HDMI size and/or shrink the picture so a TV that crops the edges (overscan) shows everything.
# Applies from the next boot to the desktop AND Kodi (it is a Raspberry Pi display option, no TV setting needed).
#   sudo flipos-hdmi-size overscan 3         shrink the picture 3 % on every side (keeps the size in use now)
#   sudo flipos-hdmi-size 1920x1080          force this size
#   sudo flipos-hdmi-size 1920x1080 3        force this size and shrink the picture 3 %
#   sudo flipos-hdmi-size auto               remove everything again
[ "$EUID" -eq 0 ] || exec sudo "$0" "$@"
CL=/boot/firmware/cmdline.txt; [ -f "$CL" ] || CL=/boot/cmdline.txt
ETC=/etc/flipos; mkdir -p "$ETC"
usage(){ echo "usage: flipos-hdmi-size overscan PERCENT | WIDTHxHEIGHT [PERCENT] | auto      (e.g. overscan 3)"; exit 1; }
RES=$(cat "$ETC/hdmi.res" 2>/dev/null); PCT=$(cat "$ETC/hdmi.overscan" 2>/dev/null)
case "${1:-}" in
  auto) RES=""; PCT="";;
  overscan) PCT="${2:-}"; [ -n "$PCT" ] || usage;;
  [0-9]*x[0-9]*) RES="$1"; [ -n "${2:-}" ] && PCT="$2";;
  *) usage;;
esac
[ -z "$RES" ] || echo "$RES" | grep -qE '^[0-9]{3,4}x[0-9]{3,4}$' || usage
[ -z "$PCT" ] || echo "$PCT" | grep -qE '^[0-9]{1,2}$' || { echo "percent must be a whole number like 3"; exit 1; }
[ "$PCT" = 0 ] && PCT=""
X="env DISPLAY=:0 XAUTHORITY=/var/run/lightdm/root/:0 xrandr"
if [ -n "$PCT" ] && [ -z "$RES" ]; then          # only the picture shrink was asked for: use the size in use now
  RES=$($X 2>/dev/null | awk '/ connected/{c=1;next} /^[A-Za-z]/{c=0} c&&/\*/{print $1; exit}'); RES="${RES%%_*}"
  echo "$RES" | grep -qE '^[0-9]{3,4}x[0-9]{3,4}$' || { echo "could not detect the screen size - give it: sudo flipos-hdmi-size 1920x1080 $PCT"; exit 1; }
  echo "using the current size $RES"
fi
[ -e "$CL.flipos-bak" ] || cp -a "$CL" "$CL.flipos-bak"
sed -i -E 's/ ?video=HDMI-A-[12]:[^ ]*//g' "$CL"
if [ -n "$RES" ]; then
  W=${RES%x*}; H=${RES#*x}; OPT=""
  if [ -n "$PCT" ]; then
    MX=$(( (W * PCT + 50) / 100 )); MY=$(( (H * PCT + 50) / 100 ))
    OPT=",margin_left=$MX,margin_right=$MX,margin_top=$MY,margin_bottom=$MY"
  fi
  sed -i "1s|\$| video=HDMI-A-1:${RES}@60${OPT} video=HDMI-A-2:${RES}@60${OPT}|" "$CL"
  echo "$RES" > "$ETC/hdmi.res"
else rm -f "$ETC/hdmi.res"; fi
if [ -n "$PCT" ]; then echo "$PCT" > "$ETC/hdmi.overscan"; else rm -f "$ETC/hdmi.overscan"; fi
# try to apply it to the running desktop right away (works only if the display driver exposes the margins to X)
if [ -n "$PCT" ]; then
  for o in $($X 2>/dev/null | awk '/ connected/{print $1}'); do
    $X --output "$o" --set "left margin" "$MX" --set "right margin" "$MX" --set "top margin" "$MY" --set "bottom margin" "$MY" 2>/dev/null \
      && echo "applied live on $o" || echo "(not applied live - it applies after the reboot)"
  done
fi
echo "Reboot to apply everything:  sudo reboot"; echo "cmdline: $(cat "$CL")"
