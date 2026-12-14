#!/usr/bin/env bash
# One-paste report for FlipOS screen / HDMI / touch problems.   Run:  sudo flipos-diag     (also saved to ~/flipos-diag.txt)
[ "$EUID" -eq 0 ] || exec sudo "$0" "$@"
OUT="${SUDO_USER:+/home/$SUDO_USER}"; OUT="${OUT:-$HOME}/flipos-diag.txt"
BOOT=/boot/firmware; [ -d "$BOOT" ] || BOOT=/boot
{
echo "## versions (want 2026-12-14e twice)"; grep -h "^VERSION" /opt/flipos/flipd.py /opt/flipos/flipdisplay.py 2>/dev/null; echo "new screen UI installed: $(grep -c EvKeys /opt/flipos/flipdisplay.py 2>/dev/null)   python3-evdev installed: $(dpkg -s python3-evdev 2>/dev/null | grep -c 'Status: install ok')"; ls /usr/local/bin/flipos-* 2>/dev/null
echo "## os / kernel"; . /etc/os-release; echo "$PRETTY_NAME  $(uname -r)"; tr -d '\0' </proc/device-tree/model 2>/dev/null; echo
echo "## framebuffers"; for f in /sys/class/graphics/fb[0-9]*; do [ -e "$f/name" ] && echo "$(basename $f) $(cat $f/name) $(cat $f/virtual_size)"; done
echo "## HDMI modes / EDID (first mode = the monitor's preferred one)"; for d in /sys/class/drm/card*-HDMI-A-*; do [ "$(cat $d/status)" = connected ] && { echo "$d: edid bytes=$(wc -c < $d/edid)"; head -4 $d/modes; }; done; DISPLAY=:0 XAUTHORITY=/var/run/lightdm/root/:0 xrandr 2>&1 | head -12
echo "## Kodi log (screen size + CEC)"; for k in /home/*/.kodi/temp/kodi.log; do [ -f "$k" ] && { echo "--- $k"; grep -iE "resolution|screen mode|cec|adapter" "$k" | head -25; }; done; ls -l /dev/cec* 2>&1; echo "who has CEC open (Kodi only, while it runs):"; fuser -v /dev/cec* 2>&1 | head -6; 
echo "## CEC adapters (Kodi must be the only program using them)"; echo "flip user groups: $(id flip 2>&1)"; ls /sys/class/cec 2>&1 | tr '\n' ' '; echo
for c in /dev/cec[0-9]*; do [ -e "$c" ] && { echo "--- $c"; cec-ctl -d "$c" --skip-info 2>&1 | grep -iE "physical|logical|state|vendor|error|busy|not" | head -6; }; done
echo "cec-client running now (should be none while Kodi is up): $(pgrep -a cec-client | head -2)"; echo "CEC lines in config.txt: $(grep -iE 'cec' "$BOOT/config.txt" 2>/dev/null | tr '\n' ' ')"
echo "kodi.log CEC (last 20):"; for k in /home/*/.kodi/temp/kodi.log; do [ -f "$k" ] && grep -iE "cec|libcec" "$k" | tail -20; done
echo "## audio (Pi speakers)"; echo "output setting: $(cat /etc/flipos/audio.device 2>&1)"; aplay -l 2>&1 | grep -E "^card|no soundcards"; echo "pipewire/pulse of flip: $(ls /run/user/$(id -u flip 2>/dev/null)/pulse/native /run/user/$(id -u flip 2>/dev/null)/pipewire-0 2>&1 | tr '\n' ' ')"; echo "last sound-output error: $(tail -n 3 /run/flipos-audio.log 2>&1)"
echo "## SDR dongle"; lsusb 2>&1 | grep -i -E "rtl|realtek|0bda" ; echo "last rtl_fm output: $(tail -n 4 /run/flipos-sdr.log 2>&1)"; lsmod | grep -E "dvb_usb_rtl|rtl28|r820t" 
echo "## web page (want index.html present + HTTP 200)"; ls -l /opt/flipos/ui 2>&1 | head -4; curl -s -o /dev/null -w "GET / -> HTTP %{http_code}\n" http://127.0.0.1:8080/ 2>&1; ss -ltnp 2>/dev/null | grep -E ":8080 " | head -3

echo "## HDMI default at boot: $(cat /etc/flipos/hdmi.boot 2>&1)   current: $(cat /etc/flipos/hdmi.mode 2>&1)"
echo "## HDMI size settings"; echo "boot video options: $(grep -o 'video=[^ ]*' /proc/cmdline | tr '\n' ' ')"; echo "overscan setting: $(cat /etc/flipos/hdmi.overscan 2>&1)"; ls /etc/udev/rules.d/90-flipos-ignore-touch.rules 2>&1
echo "## HDMI size memory"; echo "your size: $(cat /etc/flipos/hdmi.res 2>&1)   remembered: $(cat /etc/flipos/hdmi.res.learned 2>&1)"
echo "## HDMI connectors"; for s in /sys/class/drm/card*-*/status; do echo "$s $(cat $s)"; done; ls /dev/dri 2>&1
echo "## text console (should be bound to nothing, or fb0 only)"; echo "running cmdline: $(cat /proc/cmdline)"; for v in /sys/class/vtconsole/vtcon*; do echo "$v: $(cat $v/name | tr '\n' ' ') bind=$(cat $v/bind)"; done; ls /etc/flipos/keep-console 2>&1 | head -1; dmesg 2>/dev/null | grep -i fbcon | tail -5
echo "## config.txt"; grep -vE '^\s*(#|$)' "$BOOT/config.txt"
echo "## cmdline"; cat "$BOOT/cmdline.txt"
echo "## services"; echo "default target: $(systemctl get-default)"; for u in lightdm flipos-daemon flipos-display flipos-kodi; do echo "$u: $(systemctl is-active $u)"; done; echo "hdmi.mode: $(cat /etc/flipos/hdmi.mode 2>&1)"
echo "## boot timing"; echo "system state: $(systemctl is-system-running)   uptime: $(uptime -p)"; systemd-analyze 2>&1 | head -2; systemd-analyze blame 2>/dev/null | head -6; systemctl list-jobs 2>&1 | head -6
echo "## flipos-daemon log (lines starting hdmi: tell how the desktop/Kodi start went)"; journalctl -u flipos-daemon -n 40 --no-pager
echo "## flipos-display log"; journalctl -u flipos-display -n 25 --no-pager
echo "## lightdm log"; journalctl -u lightdm -n 20 --no-pager; tail -n 15 /var/log/lightdm/lightdm.log 2>/dev/null
echo "## lightdm config"; cat /etc/lightdm/lightdm.conf 2>/dev/null; for f in /etc/lightdm/lightdm.conf.d/* /usr/share/lightdm/lightdm.conf.d/*; do [ -f "$f" ] && { echo "--- $f"; cat "$f"; }; done
echo "## greeter / session logs"; ls -la /var/log/lightdm 2>/dev/null; tail -n 25 /var/log/lightdm/seat0-greeter.log 2>/dev/null; for h in /home/*; do [ -f "$h/.xsession-errors" ] && { echo "--- $h/.xsession-errors"; tail -n 20 "$h/.xsession-errors"; }; done
echo "## session / crash messages this boot"; journalctl -b --no-pager 2>/dev/null | grep -iE "labwc|wayfire|lightdm|polkit|segfault|coredump|session" | tail -40
echo "## desktop processes"; ps -eo pid,user,args | grep -E "Xorg|Xwayland|lightdm|labwc|wayfire|startx|pcmanfm|cage" | grep -v grep | cut -c1-120
echo "## touch device as the desktop/Kodi see it (want: LIBINPUT_IGNORE_DEVICE=1, ID_SEAT=flipos-touch, no ID_INPUT)"; for e in $(grep -l ADS7846 /sys/class/input/event*/device/name 2>/dev/null | sed "s|/sys/class/input/\(event[0-9]*\)/.*|\1|"); do udevadm info /dev/input/$e | grep -E "ID_SEAT|LIBINPUT_IGNORE|ID_INPUT|TAGS"; done; ls /etc/udev/rules.d/*flipos* 2>&1
echo "## input devices"; grep -iE -B1 -A5 "ads7846|touch" /proc/bus/input/devices; ls /dev/input
echo "## kernel messages"; dmesg 2>/dev/null | grep -iE "ili9486|fbtft|ads7846|tft35a|vc4|hdmi|drm|fb1" | tail -30
echo "## flipos config"; cat /etc/flipos/display.json 2>&1; ls -la /etc/flipos
} 2>&1 | tee "$OUT"
echo; echo "Saved to $OUT - paste its contents into the chat."
