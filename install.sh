#!/usr/bin/env bash
# FlipOS installer for Raspberry Pi 5: SPI screen on the GPIO header = main UI; HDMI plug-in = Kodi or desktop.
# Start from Raspberry Pi OS (64-bit), then:  sudo ./install.sh   (Plex is included; PLEX=0 sudo ./install.sh to skip it)
set -euo pipefail
[ "$EUID" -eq 0 ] || { echo "Run with sudo"; exit 1; }
SRC="$(cd "$(dirname "$0")" && pwd)"

apt_refresh() { apt-get update || echo "WARNING: apt-get update failed - using the lists already on the Pi"; }   # a broken PackageKit post-invoke hook makes apt-get update fail after a good refresh; that must not stop the install
installed() { local q=$1; case "$q" in dnsutils) q=bind9-dnsutils;; esac; [ "$(dpkg-query -W -f='${Status}' "$q" 2>/dev/null || true)" = 'install ok installed' ]; }   # true only when dpkg says "fully installed" (not half-configured or removed-with-config); trixie calls dnsutils bind9-dnsutils
# required packages (install aborts here if any is missing, so you never end up without Kodi). A broken PackageKit post-invoke hook also makes
# apt-get install exit with an error after the packages are really in (like apt-get update above), so check dpkg instead of trusting its exit code.
REQ="network-manager iw nmap dnsutils traceroute whois iperf3 curl rtl-sdr alsa-utils ffmpeg gnupg kodi cage xwayland cec-utils python3-spidev python3-evdev python3-pil python3-numpy python3-gpiozero python3-lgpio fonts-dejavu-core"
apt_refresh
apt-get install -y $REQ || echo "WARNING: apt-get install reported an error - checking that every required package is installed"
MISSING=""
for p in $REQ; do installed "$p" || MISSING="${MISSING:+$MISSING }$p"; done
[ -z "$MISSING" ] || { echo "ERROR: these required packages are not installed:$MISSING"; exit 1; }

# optional packages: installed only if this Pi OS release has them (names differ between releases)
OPT=""; SKIP=""
for p in v4l-utils pulseaudio-utils libcec6 libcec7 lightdm labwc raspberrypi-ui-mods rpd-wayland-core rpd-common lxterminal pcmanfm wf-panel-pi chromium; do
  if apt-cache policy "$p" 2>/dev/null | grep -q 'Candidate: [^(]'; then OPT="$OPT $p"; else SKIP="$SKIP $p"; fi
done
for p in $OPT; do apt-get install -y "$p" || installed "$p" || echo "WARNING: $p failed to install"; done
[ -n "$SKIP" ] && echo "Not available on this release (skipped):$SKIP"
installed lightdm || echo "WARNING: lightdm missing - HDMI desktop will not work"
for p in kodi cage xwayland; do installed "$p" || { echo "ERROR: $p did not install"; exit 1; }; done

# Plex Media Server (installed by default; skip with PLEX=0 sudo ./install.sh). A Plex failure never aborts the install.
if [ "${PLEX:-1}" = 1 ]; then
  {
    rm -f /etc/apt/sources.list.d/plexmediaserver.list /usr/share/keyrings/plex.gpg &&
    install -d -m 755 /etc/apt/keyrings &&
    curl -fsSL https://downloads.plex.tv/plex-keys/PlexSign.v2.key | gpg --yes --dearmor -o /etc/apt/keyrings/plexmediaserver.v2.gpg &&
    echo "deb [signed-by=/etc/apt/keyrings/plexmediaserver.v2.gpg] https://repo.plex.tv/deb/ public main" | tee /etc/apt/sources.list.d/plex.list &&
    apt_refresh &&
    { apt-get install -y plexmediaserver || installed plexmediaserver; } &&
    { systemctl disable --now plexmediaserver 2>/dev/null || systemctl disable plexmediaserver; }
  } || echo "WARNING: Plex install failed - re-run later, or skip it with PLEX=0"
fi

id flip &>/dev/null || useradd -m -G video,render,input,audio,plugdev flip
usermod -aG video,render,input,audio,plugdev flip 2>/dev/null || true   # also for an account that already existed: Kodi runs as 'flip' and needs /dev/cec* (group video)
[ -n "${IMAGE_BUILD:-}" ] && echo 'flip:flipos' | chpasswd
install -d /opt/flipos /etc/flipos
rm -rf /opt/flipos/ui                                                     # no stale/half-copied web page folder (a missing ui/index.html = "404 Not Found" on :8080)
cp -r "$SRC/flipd.py" "$SRC/flipdisplay.py" "$SRC/ui" /opt/flipos/
[ -f /opt/flipos/ui/index.html ] || { echo "ERROR: ui/index.html was not copied - run install.sh from the full FlipOS folder (it must contain the ui/ folder)"; exit 1; }
install -m 755 "$SRC/flipos-doctor.sh" /usr/local/bin/flipos-doctor
install -m 755 "$SRC/flipos-lcdshow-cleanup.sh" /usr/local/bin/flipos-lcdshow-cleanup
install -m 755 "$SRC/flipos-diag.sh" /usr/local/bin/flipos-diag
install -m 755 "$SRC/flipos-cec.sh" /usr/local/bin/flipos-cec
install -m 755 "$SRC/flipos-cec-edid.py" /usr/local/bin/flipos-cec-edid
install -m 755 "$SRC/flipos-hdmi-size.sh" /usr/local/bin/flipos-hdmi-size
if [ ! -f /etc/flipos/display.json ] || { grep -q '"driver": "st7789"' /etc/flipos/display.json && grep -q '"rst": 27' /etc/flipos/display.json && grep -q '"bl": 18' /etc/flipos/display.json; }; then
  [ -f /etc/flipos/display.json ] && cp /etc/flipos/display.json /etc/flipos/display.json.bak   # was the untouched old default
  cp "$SRC/display.example.json" /etc/flipos/display.json                                      # 3.5" 480x320 RPi LCD + XPT2046 touch
fi
cp "$SRC/display.st7789.example.json" /etc/flipos/
[ -f /etc/flipos/hdmi.mode ] || echo desktop > /etc/flipos/hdmi.mode      # desktop | kodi | off  (what HDMI shows now)
[ -f /etc/flipos/hdmi.boot ] || echo desktop > /etc/flipos/hdmi.boot      # what HDMI shows after every boot (Kodi only when you pick it)
[ -f /etc/flipos/token ] || { head -c16 /dev/urandom | od -An -tx1 | tr -d ' \n' > /etc/flipos/token; chmod 600 /etc/flipos/token; }
echo flipos > /etc/hostname

# >>> console: the text console / login shell belongs on HDMI (fb0) only - never on the small screen (fb1)
CL=/boot/firmware/cmdline.txt; [ -f "$CL" ] || CL=/boot/cmdline.txt
if [ -f "$CL" ]; then
  [ -e "$CL.flipos-bak" ] || cp -a "$CL" "$CL.flipos-bak"
  sed -i -E 's/ ?fbcon=(map:[1-9][^ ]*|font:[^ ]*|rotate:[^ ]*)//g' "$CL"        # drop LCD-show's console-on-small-screen options
  for t in fbcon=map:0 logo.nologo vt.global_cursor_default=0; do grep -qw -- "$t" "$CL" || sed -i "1s|\$| $t|" "$CL"; done
fi
# <<< console

# SDR dongle: the kernel's TV-tuner drivers grab RTL-SDR sticks, then rtl_fm finds no device (= silent SDR). Keep them off.
printf 'blacklist dvb_usb_rtl28xxu\nblacklist rtl2832\nblacklist rtl2830\nblacklist rtl2832_sdr\nblacklist r820t\n' > /etc/modprobe.d/flipos-rtl-sdr.conf
for m in rtl2832_sdr dvb_usb_rtl28xxu rtl2832 rtl2830 r820t; do rmmod "$m" 2>/dev/null || true; done
# the user's PipeWire/PulseAudio (Bluetooth speakers, desktop sound) keeps running without a login, so FlipOS can play through it
loginctl enable-linger flip 2>/dev/null || true

# SPI on for the GPIO screen
CT=/boot/firmware/config.txt; [ -f "$CT" ] || CT=/boot/config.txt
grep -q '^dtparam=spi=on' "$CT" || echo 'dtparam=spi=on' >> "$CT"

# desktop starts on demand when HDMI is plugged in (see flipd hdmi_watch)
# The small screen's touch belongs to FlipOS only: hide it from Kodi (cage/libinput) and the desktop, which would treat it as a mouse
cat > /etc/udev/rules.d/99-flipos-ignore-touch.rules <<'U'
# The small screen's touch device belongs to FlipOS only. Move it to a seat of its own and hide it from libinput, so the desktop (X11)
# and Kodi (cage/wlroots) never see it as a mouse. The node is root-only too (the Kodi user is in group 'input'). FlipOS runs as root and reads
# /dev/input directly, so it is not affected.
SUBSYSTEM=="input", KERNEL=="event*", ATTRS{name}=="*ADS7846*", ENV{LIBINPUT_IGNORE_DEVICE}="1", ENV{ID_INPUT}="", ENV{ID_INPUT_TOUCHSCREEN}="", ENV{ID_INPUT_MOUSE}="", ENV{ID_SEAT}="flipos-touch", TAG-="seat", TAG-="uaccess", OWNER="root", GROUP="root", MODE="0600"
SUBSYSTEM=="input", KERNEL=="mouse*", ATTRS{name}=="*ADS7846*", ENV{ID_INPUT}="", ENV{ID_SEAT}="flipos-touch", TAG-="seat", TAG-="uaccess", OWNER="root", GROUP="root", MODE="0600"
U
rm -f /etc/udev/rules.d/90-flipos-ignore-touch.rules
udevadm control --reload-rules 2>/dev/null || true
udevadm trigger --subsystem-match=input --action=change 2>/dev/null || true
mkdir -p /etc/X11/xorg.conf.d      # touching the small screen must not move the desktop's mouse pointer on HDMI
cat > /etc/X11/xorg.conf.d/90-flipos-ignore-touch.conf <<'U'
Section "InputClass"
    Identifier "FlipOS: GPIO screen touch belongs to FlipOS"
    MatchProduct "ADS7846"
    Option "Ignore" "on"
EndSection
U
mkdir -p /etc/lightdm/lightdm.conf.d
SESS=""
[ -f /usr/share/wayland-sessions/rpd-labwc.desktop ] && SESS=rpd-labwc
[ -z "$SESS" ] && [ -f /usr/share/wayland-sessions/labwc.desktop ] && SESS=labwc
printf '[Seat:*]\nautologin-user=flip\n%s' "${SESS:+autologin-session=$SESS}" > /etc/lightdm/lightdm.conf.d/50-flipos.conf

cat > /etc/systemd/system/flipos-daemon.service <<'U'
[Unit]
Description=FlipOS control daemon
After=network.target
[Service]
ExecStart=/usr/bin/python3 /opt/flipos/flipd.py
Restart=always
[Install]
WantedBy=multi-user.target
U

cat > /etc/systemd/system/flipos-display.service <<'U'
[Unit]
Description=FlipOS UI on the GPIO screen
After=sysinit.target
Wants=flipos-daemon.service
[Service]
ExecStart=/usr/bin/python3 /opt/flipos/flipdisplay.py
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
U

cat > /usr/local/bin/flipos-kodi-stop <<'U'
#!/bin/sh
# Stop Kodi with no crash and no CEC standby: a graceful quit makes Kodi tell the TV to power off,
# and a plain SIGTERM races with the compositor and crashes it - so end Kodi directly, then let cage exit.
pkill -KILL -x 'kodi-standalone|kodi' 2>/dev/null                    # wrapper first, so it cannot relaunch Kodi
pkill -KILL -x 'kodi-x11|kodi-wayland|kodi-gbm|kodi.bin' 2>/dev/null
for i in $(seq 1 20); do pgrep -x 'kodi-x11|kodi-wayland|kodi-gbm|kodi.bin' >/dev/null || exit 0; sleep 0.25; done
exit 0
U
chmod +x /usr/local/bin/flipos-kodi-stop

# CEC: Kodi handles the TV remote itself, but it talks CEC through one adapter and libcec 7 and older always open /dev/cec0 - even when the
# TV is on HDMI-A-2 (/dev/cec1). Kodi then holds an adapter with no TV on it: it logs "failed to initialise libCEC" every ~20 s and the
# remote does nothing. flipos-cec-perm runs before every Kodi start and leaves exactly one usable adapter: the one whose port has a
# screen that gives the Pi a CEC address. A udev rule keeps the nodes openable for Kodi (group video, 0660) when the kernel recreates them.
rm -f /run/flipos-cec-bridge /etc/modules-load.d/flipos-uinput.conf /etc/flipos/cec.mode
echo 'SUBSYSTEM=="cec", KERNEL=="cec[0-9]*", GROUP="video", MODE="0660"' > /etc/udev/rules.d/99-flipos-cec.rules
udevadm control --reload-rules 2>/dev/null || true
udevadm trigger --subsystem-match=cec --action=change 2>/dev/null || true
cat > /usr/local/bin/flipos-cec-perm <<'U'
#!/bin/sh
# Pi 5: one CEC adapter per HDMI port (/dev/cec0 = HDMI-A-1, /dev/cec1 = HDMI-A-2). Kodi talks CEC through libcec, and libcec 7 and older
# always open /dev/cec0, even when the TV is on HDMI-A-2; libcec 8 can pick one by path, but only if the other one is not offered to it.
# Either way Kodi must get the adapter of the port that really has a CEC screen, or CEC never initialises ("failed to initialise libCEC").
# So before every Kodi start this script:
#   - hides the adapter of a port with no screen, and of a port whose screen gives the Pi no CEC address (that adapter stays f.f.f.f and
#     can never connect) - root-only, and /dev/null mounted over it;
#   - gives the usable adapter 0660 group video (Kodi runs as 'flip', group video);
#   - for libcec 7 and older, bind-mounts the usable adapter onto /dev/cec0, the only path they open.
# "flipos-cec-perm release" (after Kodi stops) unmounts the binds and restores 0660 on every node. Nothing is hidden or remapped when that
# would leave Kodi without a usable adapter.
SYS=${FLIPOS_SYS:-/sys}; DEVS=${FLIPOS_DEV:-/dev}; HID=${FLIPOS_HIDDEN:-/run/flipos-cec-hidden}
MI=${FLIPOS_MOUNTINFO:-/proc/self/mountinfo}
port_of() {
  p=$(readlink -f "$SYS/class/cec/$1/device" 2>/dev/null)
  case "$p" in *701400*|*hdmi0*|*hdmi@0*) echo HDMI-A-1;; *706400*|*hdmi1*) echo HDMI-A-2;; *) case "$1" in cec0) echo HDMI-A-1;; *) echo HDMI-A-2;; esac;; esac
}
connected() { grep -qx connected "$SYS"/class/drm/card*-"$1"/status 2>/dev/null; }
phys() { cec-ctl -d "$1" 2>/dev/null | sed -n 's/.*Physical Address *: *\([0-9a-fA-F.]*\).*/\1/p' | head -1; }   # f.f.f.f = no CEC screen on that port
mounted() { awk -v p="$1" '$5==p{f=1} END{exit !f}' "$MI" 2>/dev/null; }
to_kodi() {  # take every bind off $1 (a /dev/null hide or a cec0 alias) and let Kodi open it: group video, 0660
  n=0; while mounted "$1" && [ $n -lt 4 ]; do umount -l "$1" 2>/dev/null || break; n=$((n+1)); done   # detach even while a program holds it open: one mount per try
  if mounted "$1"; then logger -t flipos-cec-perm "$1 is still mounted (a program holds it open)" 2>/dev/null
  else chgrp video "$1" 2>/dev/null; chmod 660 "$1" 2>/dev/null; fi   # never chmod through a /dev/null bind: that would change /dev/null itself
}
libcec_major() {  # 8 and newer can use any adapter path; 7 and older always open /dev/cec0
  v=${FLIPOS_LIBCEC_MAJOR:-$(cec-client -l 2>/dev/null | sed -n 's/.*libCEC version: *\([0-9]*\).*/\1/p' | head -1)}
  case "$v" in ''|*[!0-9]*) v=7;; esac; echo "$v"
}
if [ "$1" = release ]; then for d in "$DEVS"/cec[0-9]*; do [ -e "$d" ] && to_kodi "$d"; done; echo 0 > "$HID"; exit 0; fi
[ -x /usr/local/bin/flipos-cec-edid ] && [ -f /etc/flipos/cec-edid ] && /usr/local/bin/flipos-cec-edid apply >/dev/null 2>&1   # saved EDID for a screen that gives no EDID (sudo flipos-cec edid N): force the port on again, so the kernel keeps its CEC address
good=""; screens=0
add() { good="${good:+$good }$1"; }
for d in "$DEVS"/cec[0-9]*; do [ -e "$d" ] || continue
  to_kodi "$d"                                   # undo what an earlier Kodi run left behind, then decide again
  connected "$(port_of "${d##*/}")" || continue  # a port with no screen can never give Kodi a TV
  screens=1; p=$(phys "$d")
  if [ -z "$p" ] || [ "$p" != f.f.f.f ]; then add "$d"; fi    # empty = cec-ctl cannot tell: give it the benefit of the doubt
done
if [ -z "$good" ] && [ "$screens" = 1 ]; then    # no adapter has a CEC address yet (TV still waking, no CEC block in the EDID):
  for d in "$DEVS"/cec[0-9]*; do [ -e "$d" ] || continue     # offer the port that has a screen, so Kodi sits on the right port
    connected "$(port_of "${d##*/}")" && add "$d"
  done
fi
is_good() { case " $good " in *" $1 "*) return 0;; esac; return 1; }
hidden=0
for d in "$DEVS"/cec[0-9]*; do [ -e "$d" ] || continue
  n=${d##*/}
  if [ -z "$good" ] || is_good "$d"; then st="available to Kodi"
  else
    chmod 600 "$d"; st="hidden: root-only"
    [ -z "$FLIPOS_NOMOUNT" ] && mount --bind /dev/null "$d" 2>/dev/null && st="hidden: /dev/null over it"
    hidden=$((hidden+1))
  fi
  logger -t flipos-cec-perm "$n = $(port_of "$n"): $st" 2>/dev/null
done
C0="$DEVS/cec0"; g=${good%% *}
if [ -n "$g" ] && [ -e "$C0" ] && [ "$g" != "$C0" ] && ! is_good "$C0" && [ "$(libcec_major)" -lt 8 ]; then
  if [ -z "$FLIPOS_NOMOUNT" ] && mount --bind "$g" "$C0" 2>/dev/null; then logger -t flipos-cec-perm "$C0 -> $g (libcec 7 and older open /dev/cec0 only)" 2>/dev/null
  else to_kodi "$C0"; logger -t flipos-cec-perm "could not point $C0 at $g - left open instead" 2>/dev/null; fi
fi
echo $hidden > "$HID"
exit 0
U
chmod +x /usr/local/bin/flipos-cec-perm
/usr/local/bin/flipos-cec-perm release      # clean state now; Kodi's own start does the mapping
grep -qE '^\s*hdmi_ignore_cec' "${CT:-/boot/firmware/config.txt}" 2>/dev/null && echo "WARNING: config.txt has hdmi_ignore_cec*, which turns HDMI-CEC off - remove that line for the TV remote to work in Kodi"

cat > /etc/systemd/system/flipos-cec-edid.service <<'U'
[Unit]
Description=FlipOS saved EDID for CEC (only when /etc/flipos/cec-edid exists)
After=local-fs.target systemd-udevd.service
Before=flipos-daemon.service flipos-kodi.service
ConditionPathExists=/etc/flipos/cec-edid
[Service]
Type=oneshot
ExecStart=/usr/local/bin/flipos-cec-edid apply --wait 20
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
U

cat > /etc/systemd/system/flipos-kodi.service <<'U'
[Unit]
Description=FlipOS media box (Kodi on HDMI)
Conflicts=lightdm.service
[Service]
User=flip
PAMName=login
TTYPath=/dev/tty7
StandardInput=tty
ExecStartPre=+/usr/local/bin/flipos-cec-perm
ExecStart=/usr/bin/cage -s -- /usr/bin/kodi-standalone
ExecStop=/usr/local/bin/flipos-kodi-stop
ExecStopPost=+/usr/local/bin/flipos-cec-perm release
KillMode=mixed
TimeoutStopSec=25
SuccessExitStatus=143 SIGTERM
Restart=on-failure
U

cat > /usr/local/bin/flipos-console-off <<'U'
#!/bin/sh
# Release the text console (login shell, boot text, cursor) from the framebuffers so only FlipOS draws on the small screen.
# To keep a console on HDMI instead: sudo touch /etc/flipos/keep-console
[ -e /etc/flipos/keep-console ] && exit 0
for v in /sys/class/vtconsole/vtcon*; do grep -q 'frame buffer' "$v/name" 2>/dev/null && echo 0 > "$v/bind"; done
exit 0
U
chmod +x /usr/local/bin/flipos-console-off
cat > /etc/systemd/system/flipos-console.service <<'U'
[Unit]
Description=Keep the text console off the small screen
DefaultDependencies=no
After=systemd-modules-load.service
Before=sysinit.target getty@tty1.service flipos-display.service
[Service]
Type=oneshot
ExecStart=/usr/local/bin/flipos-console-off
RemainAfterExit=yes
[Install]
WantedBy=sysinit.target
U

systemctl set-default multi-user.target
systemctl disable lightdm 2>/dev/null || true
systemctl daemon-reload
systemctl enable flipos-console flipos-daemon flipos-display flipos-cec-edid
[ -d /run/systemd/system ] && systemctl restart flipos-console flipos-daemon flipos-display || true
[ -d /run/systemd/system ] && systemctl is-active --quiet flipos-kodi && systemctl restart flipos-kodi || true   # Kodi picks up the touch rule on its next start   # restart so re-running the installer applies updates

echo; echo "FlipOS installed. Edit /etc/flipos/display.json to match your screen/buttons, then: sudo reboot"
echo "Sound: web page > 'Pi out' picks the speakers (automatic / USB / HDMI / Bluetooth); Test button plays a tone. CEC check: sudo flipos-cec"
echo "Web UI (optional, from another device): http://flipos.local:8080/?token=$(cat /etc/flipos/token)"
sleep 2; curl -s -o /dev/null -w "Web UI self-test: HTTP %{http_code} (want 200)\n" http://127.0.0.1:8080/ 2>/dev/null || echo "Web UI self-test: daemon not answering yet - check: sudo journalctl -u flipos-daemon -n 30"
