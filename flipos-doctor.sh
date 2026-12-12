#!/usr/bin/env bash
# FlipOS health report. Run:  sudo flipos-doctor      (it briefly switches HDMI to Kodi, then back)
T=$(cat /etc/flipos/token 2>/dev/null); IP=$(hostname -I | awk '{print $1}'); ORIG=$(cat /etc/flipos/hdmi.mode 2>/dev/null)
echo "== installed version (want 2026-12-12a twice): $(grep -h '^VERSION' /opt/flipos/flipd.py /opt/flipos/flipdisplay.py | tr '\n' ' ')"
echo "== services:"; for s in flipos-daemon flipos-display flipos-kodi lightdm; do echo "  $s: $(systemctl is-active $s)"; done
echo "== hdmi.mode: $ORIG"
for f in /sys/class/drm/card*-HDMI-A-*/status; do echo "  $f: $(cat $f)"; done
echo "== kodi binaries: $(ls /usr/bin/kodi* 2>/dev/null | tr '\n' ' ')"
echo "== API from localhost:"; curl -s -m 5 localhost:8080/api/status; echo
echo "== API like a browser (LAN IP + token + Origin):"
curl -s -m 8 -H "Origin: http://$IP:8080" -H "X-Token: $T" -XPOST "http://$IP:8080/api/hdmi" -d '{"mode":"kodi"}'; echo
sleep 6
echo "== after request: hdmi.mode=$(cat /etc/flipos/hdmi.mode) flipos-kodi=$(systemctl is-active flipos-kodi)"
echo "== daemon log:"; journalctl -u flipos-daemon -n 12 --no-pager
echo "== kodi log:"; journalctl -u flipos-kodi -n 12 --no-pager
curl -s -m 8 -H "Origin: http://$IP:8080" -H "X-Token: $T" -XPOST "http://$IP:8080/api/hdmi" -d "{\"mode\":\"${ORIG:-desktop}\"}" >/dev/null; echo "(HDMI mode restored to ${ORIG:-desktop})"
