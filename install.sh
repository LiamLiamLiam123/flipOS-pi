#!/usr/bin/env bash
# FlipOS installer for Raspberry Pi 5.
# Start from Raspberry Pi OS (64-bit, WITH desktop), then:  sudo ./install.sh   (PLEX=1 sudo ./install.sh to add Plex)
set -euo pipefail
[ "$EUID" -eq 0 ] || { echo "Run with sudo"; exit 1; }
SRC="$(cd "$(dirname "$0")" && pwd)"

apt-get update
apt-get install -y network-manager iw nmap dnsutils traceroute whois iperf3 curl \
  rtl-sdr ffmpeg cage xwayland chromium cec-utils kodi gnupg raspberrypi-ui-mods lightdm labwc

if [ "${PLEX:-0}" = 1 ]; then
  curl -fsSL https://downloads.plex.tv/plex-keys/PlexSign.key | gpg --dearmor -o /usr/share/keyrings/plex.gpg
  echo "deb [signed-by=/usr/share/keyrings/plex.gpg] https://downloads.plex.tv/repo/deb public main" > /etc/apt/sources.list.d/plexmediaserver.list
  apt-get update && apt-get install -y plexmediaserver
  systemctl disable plexmediaserver; systemctl stop plexmediaserver 2>/dev/null || true   # started on demand from the Media Box app
fi

id flip &>/dev/null || useradd -m -G video,render,input,audio,plugdev flip
install -d /opt/flipos /etc/flipos
[ -n "${IMAGE_BUILD:-}" ] && echo 'flip:flipos' | chpasswd
cp -r "$SRC/flipd.py" "$SRC/ui" /opt/flipos/
[ -f /etc/flipos/token ] || { head -c16 /dev/urandom | od -An -tx1 | tr -d ' \n' > /etc/flipos/token; chmod 600 /etc/flipos/token; }
echo flipos > /etc/hostname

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

cat > /etc/systemd/system/flipos-kiosk.service <<'U'
[Unit]
Description=FlipOS UI on HDMI
After=flipos-daemon.service
Conflicts=flipos-kodi.service
[Service]
User=flip
PAMName=login
TTYPath=/dev/tty7
StandardInput=tty
ExecStart=/usr/bin/cage -s -- /usr/bin/chromium --kiosk --noerrdialogs --disable-infobars --ozone-platform=wayland http://localhost:8080
Restart=on-failure
[Install]
WantedBy=multi-user.target
U

cat > /etc/systemd/system/flipos-kodi.service <<'U'
[Unit]
Description=FlipOS media box (Kodi)
Conflicts=flipos-kiosk.service lightdm.service
[Service]
User=flip
PAMName=login
TTYPath=/dev/tty7
StandardInput=tty
ExecStart=/usr/bin/cage -s -- /usr/bin/kodi-standalone
Restart=on-failure
U

# boot to the FlipOS UI, not the desktop (desktop = on-demand "Desktop Mode")
systemctl set-default multi-user.target
systemctl disable lightdm 2>/dev/null || true
systemctl daemon-reload
systemctl enable flipos-daemon flipos-kiosk
[ -d /run/systemd/system ] && systemctl start flipos-daemon flipos-kiosk || true

echo; echo "FlipOS installed. Browse from another device:"
echo "  http://flipos.local:8080/?token=$(cat /etc/flipos/token)"
