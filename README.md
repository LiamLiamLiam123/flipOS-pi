# FlipOS for Raspberry Pi 5

A Flipper One–style multi-tool UI (modelled on FlipCTL: 256×144 LCD look, 4 adaptive soft keys + D-pad) and
control daemon for a Pi 5. Shows on HDMI (kiosk) and in any browser on your network.

## Install
1. Flash **Raspberry Pi OS 64-bit with desktop**, boot, connect to the internet.
2. `sudo ./install.sh`  (add `PLEX=1` for Plex Media Server)
3. Open `http://flipos.local:8080/?token=<printed token>` from another device. On the Pi itself no token is needed.
Preview the UI without a Pi: open `ui/index.html` (demo mode with fake data).

## Apps
| App | How it works |
|---|---|
| WiFi Router | wlan0 = uplink (STA); shares to eth0 via NetworkManager, or a virtual AP `ap0` on the same radio/channel |
| SDR Radio | `rtl_fm` → `ffmpeg` → MP3 stream played in the UI (RTL-SDR dongle on USB) |
| Network Multitool | ping, traceroute, DNS, whois, public IP, interfaces, routes, ARP, iperf3 |
| Network Scanner | nmap host discovery + port/service scan (passive sensor not implemented) |
| Desktop Mode | stops the kiosk and starts the Pi desktop on HDMI; keyboard/mouse on USB-A |
| TV Media Box | Kodi (cage) or Plex Media Server, plus HDMI-CEC TV on/standby/active-source |
| Fox Hunt | RSSI of an AP via `iw scan`, Geiger-style beeps that speed up as you get closer |
| Power Meter | estimated watts from the Pi 5 PMIC (`vcgencmd pmic_read_adc`), temp, load |

## Differences from the real Flipper One (hardware limits)
- **No built-in LCD / RP2350 co-processor / boot menu** – UI is on HDMI or a browser.
- **Pi 5 USB-C is power-only**: no DisplayPort Alt Mode and no USB-gadget "one cable" mode. Desktop mode uses micro-HDMI + USB-A.
- **HDMI tops out at 4Kp60** (not 4K120).
- **Built-in WiFi has no monitor mode/injection.** Fox Hunt works with scan RSSI; for monitor mode add a MediaTek MT7921U USB adapter (what Flipper One uses).
- Pi OS has vendor kernel/blobs – not the mainline/no-blob setup of Flipper One.

## Security
API requires a token from anywhere except localhost (`/etc/flipos/token`); inputs are validated and no shell is used.
Only scan/hunt networks and devices you own or have permission to test.

## Not tested on hardware
Written and syntax-checked without a Pi. Most likely to need tweaks: Kodi/cage package names, AP+STA concurrency on `ap0`.

## Build a flashable .img
- **Linux/VM:** `sudo ./build-img.sh` → `flipos-pi5.img.xz` (add `PLEX=1` for Plex).
- **No Linux:** push this folder to a GitHub repo → Actions → "Build FlipOS image" → Run workflow → download the artifact.
- Flash with Raspberry Pi Imager → *Use custom*. Login: user `flip`, password `flipos` (**change it with `passwd`**). SSH is off by default; turn it on in Imager's settings or create an empty `ssh` file on the boot partition.
- Untested end-to-end: first-boot behaviour of the custom user and the desktop package names may need tweaks.
