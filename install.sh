#!/usr/bin/env bash
# FlipOS installer for Raspberry Pi 5: SPI screen on the GPIO header = main UI; HDMI plug-in = Kodi or desktop.
# Start from Raspberry Pi OS (64-bit), then:  sudo ./install.sh   (PLEX=1 sudo ./install.sh to add Plex)
set -euo pipefail
[ "$EUID" -eq 0 ] || { echo "Run with sudo"; exit 1; }
SRC="$(cd "$(dirname "$0")" && pwd)"

apt-get update
# required packages (install aborts here if any is missing, so you never end up without Kodi)
apt-get install -y network-manager iw nmap dnsutils traceroute whois iperf3 curl rtl-sdr alsa-utils ffmpeg gnupg \
  kodi cage xwayland cec-utils \
  python3-spidev python3-pil python3-numpy python3-gpiozero python3-lgpio fonts-dejavu-core

# optional packages: installed only if this Pi OS release has them (names differ between releases)
OPT=""; SKIP=""
for p in lightdm labwc raspberrypi-ui-mods rpd-wayland-core rpd-common lxterminal pcmanfm wf-panel-pi chromium; do
  if apt-cache show "$p" >/dev/null 2>&1; then OPT="$OPT $p"; else SKIP="$SKIP $p"; fi
done
apt-get install -y $OPT || echo "WARNING: some desktop/media packages failed to install"
[ -n "$SKIP" ] && echo "Not available on this release (skipped):$SKIP"
dpkg -s lightdm >/dev/null 2>&1 || echo "WARNING: lightdm missing - HDMI desktop will not work"
for p in kodi cage xwayland; do dpkg -s "$p" >/dev/null 2>&1 || { echo "ERROR: $p did not install"; exit 1; }; done

if [ "${PLEX:-0}" = 1 ]; then
  curl -fsSL https://downloads.plex.tv/plex-keys/PlexSign.key | gpg --dearmor -o /usr/share/keyrings/plex.gpg
  echo "deb [signed-by=/usr/share/keyrings/plex.gpg] https://downloads.plex.tv/repo/deb public main" > /etc/apt/sources.list.d/plexmediaserver.list
  apt-get update && apt-get install -y plexmediaserver
  systemctl disable plexmediaserver; systemctl stop plexmediaserver 2>/dev/null || true
fi

id flip &>/dev/null || useradd -m -G video,render,input,audio,plugdev flip
[ -n "${IMAGE_BUILD:-}" ] && echo 'flip:flipos' | chpasswd
install -d /opt/flipos /etc/flipos
cp -r "$SRC/flipd.py" "$SRC/flipdisplay.py" "$SRC/ui" /opt/flipos/
[ -f /etc/flipos/display.json ] || cp "$SRC/display.example.json" /etc/flipos/display.json
[ -f /etc/flipos/hdmi.mode ] || echo desktop > /etc/flipos/hdmi.mode      # desktop | kodi | off
[ -f /etc/flipos/token ] || { head -c16 /dev/urandom | od -An -tx1 | tr -d ' \n' > /etc/flipos/token; chmod 600 /etc/flipos/token; }
echo flipos > /etc/hostname

# SPI on for the GPIO screen
CT=/boot/firmware/config.txt; [ -f "$CT" ] || CT=/boot/config.txt
grep -q '^dtparam=spi=on' "$CT" || echo 'dtparam=spi=on' >> "$CT"

# desktop starts on demand when HDMI is plugged in (see flipd hdmi_watch)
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
After=flipos-daemon.service
[Service]
ExecStart=/usr/bin/python3 /opt/flipos/flipdisplay.py
Restart=always
RestartSec=3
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
ExecStart=/usr/bin/cage -s -- /usr/bin/kodi-standalone
Restart=on-failure
U

systemctl set-default multi-user.target
systemctl disable lightdm 2>/dev/null || true
systemctl daemon-reload
systemctl enable flipos-daemon flipos-display
[ -d /run/systemd/system ] && systemctl start flipos-daemon flipos-display || true

echo; echo "FlipOS installed. Edit /etc/flipos/display.json to match your screen/buttons, then: sudo reboot"
echo "Web UI (optional, from another device): http://flipos.local:8080/?token=$(cat /etc/flipos/token)"
