#!/usr/bin/env bash
# FlipOS CEC check: does the Pi see the TV, and did Kodi really connect?   Run:  sudo flipos-cec      (paste the output into the chat)
[ "$EUID" -eq 0 ] || exec sudo "$0" "$@"
edidinfo() { python3 - "$1" <<'PYX'
import sys
try: e=open(sys.argv[1],'rb').read()
except OSError as x: print('  EDID: cannot read (%s)' % x); sys.exit()
print('  EDID: %d bytes' % len(e))
for off in range(128,len(e),128):
    b=e[off:off+128]
    if b[0]==2 and b[2]>4:
        i=4
        while i<b[2]:
            tag,ln=b[i]>>5,b[i]&31
            if tag==3 and b[i+1:i+4]==bytes([3,12,0]) and ln>=5:
                a,c=b[i+4],b[i+5]; print('  HDMI vendor block: the screen says the Pi is on its input with CEC address %d.%d.%d.%d' % (a>>4,a&15,c>>4,c&15)); sys.exit()
            i+=ln+1
print('  NO HDMI vendor block in this EDID -> no CEC address can be derived from it (monitor / DVI-style EDID / bad EDID)' if len(e)>=128 else '  EDID empty or too short')
PYX
}
if [ "$1" = test ]; then   # sudo flipos-cec test : stops Kodi/desktop (HDMI mode off), asks the TV over CEC, then puts everything back
  M=/etc/flipos/hdmi.mode; OLD=$(cat $M 2>/dev/null || echo desktop); echo "HDMI mode was: $OLD -> switching to off for the test (a few seconds)..."
  echo off > $M; for i in $(seq 1 40); do systemctl is-active --quiet flipos-kodi || systemctl is-active --quiet lightdm || break; sleep 1.5; done
  /usr/local/bin/flipos-cec-perm release; sleep 1
  for c in /dev/cec[0-9]*; do echo "=== $c ($(readlink -f /sys/class/cec/$(basename $c)/device | sed 's#.*/##'))"; cec-ctl -d "$c" 2>&1 | grep -iE "physical|logical addr|vendor|state" | head -5; done
  for d in /sys/class/drm/card*-HDMI-A-*; do echo "$(basename $d): $(cat $d/status)"; [ "$(cat $d/status)" = connected ] && edidinfo $d/edid; done
  echo "--- asking the kernel to read the screen's EDID again, then checking the CEC address"
  for d in /sys/class/drm/card*-HDMI-A-*; do [ "$(cat $d/status)" = connected ] && { echo detect > $d/status 2>/dev/null; cat $d/modes >/dev/null 2>&1; edidinfo $d/edid; }; done; sleep 2
  for c in /dev/cec[0-9]*; do echo "$c after re-detect: $(cec-ctl -d $c 2>&1 | grep -i 'Physical Address')"; done
  D=$(for c in /dev/cec[0-9]*; do p=$(readlink -f /sys/class/cec/$(basename $c)/device); n=$(basename $c); case "$p" in *706400*) q=HDMI-A-2;; *701400*) q=HDMI-A-1;; *) [ $n = cec0 ] && q=HDMI-A-1 || q=HDMI-A-2;; esac; grep -qx connected /sys/class/drm/card*-$q/status 2>/dev/null && echo $c; done | head -1)
  if [ -n "$D" ] && cec-ctl -d "$D" 2>&1 | grep -q "Physical Address *: f.f.f.f"; then echo "=== NOT asking the TV: $D still has no CEC physical address (f.f.f.f), so CEC transmit is refused by the kernel (errno 64)"
  elif [ -n "$D" ]; then echo "=== asking the TV over $D (this is what Kodi needs; takes ~15 s)"; printf 'scan\nq\n' | timeout 40 cec-client -d 1 -t p -o FlipOS "$D" 2>&1 | grep -vE "^$|waiting for input" | head -40
  else echo "no HDMI port reports 'connected'"; fi
  echo "(a TV that answers shows 'device #0: TV' with its vendor + 'power status'. Physical Address f.f.f.f above = the Pi could not read a CEC address from that screen's EDID = CEC cannot work on that port/screen)"
  echo "$OLD" > $M; echo "HDMI mode restored to: $OLD"; exit 0
fi
echo "## adapters (Pi 5: /dev/cec0 = HDMI0 / HDMI-A-1, /dev/cec1 = HDMI1 / HDMI-A-2)"; ls -l /dev/cec* 2>&1
for d in /sys/class/drm/card*-HDMI-A-*; do echo "$(basename $d): $(cat $d/status)"; done
echo "## boot options that can stop CEC on a Pi 5: a 'D' in video= (forced output) makes the kernel skip the CEC setup, so the adapter stays f.f.f.f"
echo "video=: $(grep -o 'video=[^ ]*' /proc/cmdline 2>/dev/null | tr '\n' ' ')  vc4.force_hotplug: $(grep -o 'vc4.force_hotplug=[^ ]*' /proc/cmdline 2>/dev/null | tr '\n' ' ')"
grep -qE 'video=[^ ]*D(,| |$)' /proc/cmdline 2>/dev/null && echo ">>> a video= option has the D flag: on some Pi 5 kernels this stops the CEC setup - if CEC fails, remove it with sudo flipos-hdmi-size auto, then sudo reboot"
for c in /sys/class/cec/cec*; do [ -e "$c" ] && echo "$(basename $c) belongs to: $(readlink -f $c/device | sed 's#.*/##')   (107c701400 = HDMI-A-1, 107c706400 = HDMI-A-2)"; done
echo "flipos-cec-perm decisions (run before each Kodi start): $(journalctl -t flipos-cec-perm -n 4 --no-pager 2>/dev/null | grep -v -- '-- ' | sed 's/.*flipos-cec-perm\[[0-9]*\]: //' | tr '\n' ';')"
echo "## per adapter: port, owner/mode, and what is mounted over it (mounted = hidden with /dev/null, or a /dev/cec0 alias for libcec 7 and older)"
for c in /dev/cec[0-9]*; do [ -e "$c" ] || continue
  m=$(awk -v p="$c" '$5==p{printf "mounted=%s ", $4}' /proc/self/mountinfo)
  printf '%s %s  %s  %s%s\n' "$c" "$(readlink -f /sys/class/cec/$(basename $c)/device | sed 's#.*/##')" "$(stat -c '%U:%G %a' "$c" 2>/dev/null)" "$m" "${m:+<- what an open gets}"
done
echo "## EDID CEC address per port (none = that screen gives the Pi no CEC address, so CEC cannot work on that port)"
for d in /sys/class/drm/card*-HDMI-A-*; do [ "$(cat $d/status 2>/dev/null)" = connected ] && { echo "$(basename $d):"; edidinfo "$d/edid"; }; done
for d in /sys/class/drm/card*-HDMI-A-*; do
  [ "$(cat $d/status 2>/dev/null)" = connected ] || continue
  n=$(wc -c < "$d/edid" 2>/dev/null | tr -d ' '); [ "${n:-0}" -ge 128 ] 2>/dev/null || echo ">>> $(basename $d) is connected but the kernel read no usable EDID (${n:-0} bytes): turn the TV on and pick the Pi's HDMI input. With no EDID the Pi has no CEC address (f.f.f.f) and CEC cannot work; if the TV is on, try another cable or HDMI port"
done
echo "## who may open them: flip -> $(id flip 2>&1)"
echo "## libcec (Kodi loads this): $(dpkg -l 'libcec*' 2>/dev/null | awk '/^ii/{print $2" "$3}' | tr '\n' ' ')"; ldconfig -p | grep -i libcec | head -3
echo "## config.txt CEC lines: $(grep -iE 'cec' /boot/firmware/config.txt /boot/config.txt 2>/dev/null | tr '\n' ' ')"
for c in /dev/cec[0-9]*; do [ -e "$c" ] || continue
  out=$(cec-ctl -d "$c" 2>&1)
  echo "--- cec-ctl $c"; echo "$out" | grep -iE "physical|logical addr|state|driver name|error" | head -6
  echo "$out" | grep -q 'Physical Address *: f.f.f.f' && echo ">>> $c has no CEC physical address (f.f.f.f): the kernel did not get one (CEC setup did not run, or the screen's EDID gave none), so CEC cannot work there (see the EDID and boot-option lines above)"
done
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
  if [ -n "$D" ]; then
    echo "--- scan via $D"
    ALL=$(echo 'scan' | runuser -u flip -- timeout 25 cec-client -s -d 1 "$D" 2>&1)
    echo "$ALL" | grep -v 'ioctl CEC_TRANSMIT failed' | head -30
    echo "($(echo "$ALL" | grep -c 'ioctl CEC_TRANSMIT failed') transmit errors; errno=64 means the adapter has no CEC address)"
    found=0; echo "$ALL" | grep -q '^device #0: TV' && found=1
    echo "$ALL" | grep '^vendor:' | grep -qv 'Pulse Eight' && found=1
    pa=$(cec-ctl -d "$D" 2>/dev/null | sed -n 's/.*Physical Address *: *\([0-9a-fA-F.]*\).*/\1/p' | head -1)
    if [ "$found" = 1 ]; then echo ">>> another CEC device answered: the TV/AVR is on the bus"
    elif [ "$pa" = f.f.f.f ]; then echo ">>> nothing answered, and $D has no CEC address (f.f.f.f): the Pi cannot poll properly - the TV gives no EDID (see above), so CEC cannot work yet"
    else echo ">>> nothing answered: the TV is off, on another input, or CEC is off in the TV menu"; fi
  fi
fi
