#!/usr/bin/env bash
# FlipOS CEC check: does the Pi see the TV, and did Kodi really connect?   Run:  sudo flipos-cec      (paste the output into the chat)
[ "$EUID" -eq 0 ] || exec sudo "$0" "$@"
echo "## adapters (Pi 5: /dev/cec0 = HDMI0 / HDMI-A-1, /dev/cec1 = HDMI1 / HDMI-A-2)"; ls -l /dev/cec* 2>&1
for d in /sys/class/drm/card*-HDMI-A-*; do echo "$(basename $d): $(cat $d/status)"; done
for c in /sys/class/cec/cec*; do [ -e "$c" ] && echo "$(basename $c) belongs to: $(readlink -f $c/device | sed 's#.*/##')   (107c701400 = HDMI-A-1, 107c706400 = HDMI-A-2)"; done
echo "flipos-cec-perm decisions (run before each Kodi start): $(journalctl -t flipos-cec-perm -n 4 --no-pager 2>/dev/null | grep -v -- '-- ' | sed 's/.*flipos-cec-perm\[[0-9]*\]: //' | tr '\n' ';')"
echo "## who may open them: flip -> $(id flip 2>&1)"
echo "## libcec (Kodi loads this): $(dpkg -l 'libcec*' 2>/dev/null | awk '/^ii/{print $2" "$3}' | tr '\n' ' ')"; ldconfig -p | grep -i libcec | head -3
echo "## config.txt CEC lines: $(grep -iE 'cec' /boot/firmware/config.txt /boot/config.txt 2>/dev/null | tr '\n' ' ')"
for c in /dev/cec[0-9]*; do [ -e "$c" ] && { echo "--- cec-ctl $c"; cec-ctl -d "$c" 2>&1 | grep -iE "physical|logical addr|state|driver name|error" | head -6; }; done
echo "## Kodi"; KP=$(pgrep -x 'kodi-gbm|kodi-wayland|kodi-x11|kodi.bin' | head -1)
if [ -n "$KP" ]; then
  echo "Kodi is running (pid $KP). It has these CEC adapters open: $(ls -l /proc/$KP/fd 2>/dev/null | grep -o '/dev/cec[0-9]*' | sort -u | tr '\n' ' ')"
  [ -z "$(ls -l /proc/$KP/fd 2>/dev/null | grep -o '/dev/cec[0-9]*')" ] && echo ">>> Kodi has NO CEC adapter open = Kodi never connected to CEC. See the kodi.log lines below."
else echo "Kodi is not running (it starts when a monitor/TV is plugged in and HDMI mode = Kodi)"; fi
echo "other programs holding a CEC adapter:"; fuser -v /dev/cec* 2>&1 | head -6
echo "## kodi.log CEC lines"; n=0; for k in /home/*/.kodi/temp/kodi.log; do [ -f "$k" ] && { n=1; echo "--- $k"; grep -iE "cec|libcec" "$k" | tail -30; }; done; [ $n = 0 ] && echo "no kodi.log yet"
for k in /home/*/.kodi/temp/kodi.log; do [ -f "$k" ] && echo "Kodi 'could not opening a connection to the CEC adapter' count: $(grep -ci 'could not opening a connection to the CEC' "$k")  (>0 = Kodi's CEC failed; it retries every ~20 s)"; done
echo "(no CEC lines at all above = Kodi never tried: libcec missing, or CEC turned off in Kodi > Settings > System > Input > Peripherals)"
echo "## flipos-daemon CEC messages"; journalctl -u flipos-daemon -n 200 --no-pager 2>/dev/null | grep -iE "cec" | tail -12
if [ -z "$KP" ] && command -v cec-client >/dev/null; then
  echo "## live test as user flip (Kodi stopped): can libcec see the adapter and the TV?"
  runuser -u flip -- cec-client -l 2>&1 | head -12
  D=$(ls /dev/cec[0-9]* 2>/dev/null | head -1)
  [ -n "$D" ] && { echo "--- scan via $D"; echo 'scan' | runuser -u flip -- timeout 25 cec-client -s -d 1 "$D" 2>&1 | head -25; }
fi
