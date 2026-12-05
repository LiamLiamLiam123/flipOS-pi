# FlipOS for Raspberry Pi 5

A Flipper One–style multi-tool UI (modelled on FlipCTL: 256×144 LCD look, 4 adaptive soft keys + D-pad) and
control daemon for a Pi 5. Shows on HDMI (kiosk) and in any browser on your network.

## How it works
- **Main UI = the SPI screen on the GPIO header** (`flipdisplay.py`: ST7789 or ILI9341, GPIO buttons as D-pad + soft keys).
- **Plug in HDMI → Kodi or the desktop appears** (pick which in *HDMI / Media* on the device; default desktop). Unplug → it stops.
- **Web page = the same screen as the device** (`http://flipos.local:8080/?token=...`): it shows the live Flipper One-style screen with ESC / VIEW / POWER / EDIT / RUN keys, D-pad, back and apps buttons. Click the screen or press keys; in text prompts you can type on your keyboard.
- Look: orange backlight with black pixel text, status bar, 5 soft keys (Esc, View, Power, Edit, Run) and a power menu like Flipper One. Optional pixel font: set `font_file` / `font_size` in `/etc/flipos/display.json` (Flipper One uses Born2bSportyV2).

## Install (on Raspberry Pi OS 64-bit)
1. `sudo ./install.sh` (Plex is included; `PLEX=0` skips it), edit `/etc/flipos/display.json` (screen driver/size, pins) and `sudo reboot`.
2. Wire the screen to SPI0 + the pins in `display.json` (defaults: DC 25, RST 27, BL 18; buttons to GND on GPIO 5/6/16/24 = up/down/left/right, 26 run, 20 esc, 21 edit, 19 view).
3. Text prompts on the device show an on-screen keyboard: D-pad moves, Run types the key, Edit = delete, View = shift (Aa / #+= for symbols), pick OK to confirm, Esc cancels.
- Test the screen UI with no hardware: `FLIPDISPLAY_SIM=1 python3 flipdisplay.py` (writes `/tmp/flipdisplay.png`; keys w a s d r e v q).
- Supported panels: **3.5" 480x320 RPi LCD (ILI9486 + XPT2046 touch)** - the default preset - plus ST7789 and ILI9341 (see `display.st7789.example.json`). With touch there are no buttons: tap rows, tap the 4 soft keys at the bottom, tap the on-screen keyboard; first boot asks you to tap 3 + targets to calibrate (System > Calibrate touch to redo).

## Apps
| App | How it works |
|---|---|
| WiFi Router | wlan0 = uplink (STA); shares to eth0 via NetworkManager, or a virtual AP `ap0` on the same radio/channel |
| SDR Radio | `rtl_fm` → audio on the Pi (HDMI / USB sound card); the web UI streams it to the browser instead (RTL-SDR dongle on USB) |
| Network Multitool | ping, traceroute, DNS, whois, public IP, interfaces, routes, ARP, iperf3 |
| Network Scanner | nmap host discovery + port/service scan |
| Attack Sensor | passive (never transmits): ARP spoofing, port scans, SYN floods, rogue DHCP servers, new hosts. Sees broadcast traffic and traffic to/through the Pi (best in router mode) |
| HDMI / Media | what appears when a monitor is plugged in (desktop or Kodi); Plex server; HDMI-CEC TV on/standby/active-source |
| Fox Hunt | RSSI of an AP via `iw scan`, Geiger-style beeps that speed up as you get closer |
| Power Meter | estimated watts from the Pi 5 PMIC (`vcgencmd pmic_read_adc`), temp, load |

## Differences from the real Flipper One (hardware limits)
- **No RP2350 co-processor / boot menu** – the GPIO screen UI only runs once Linux has booted.
- **Pi 5 USB-C is power-only**: no DisplayPort Alt Mode and no USB-gadget "one cable" mode. Desktop uses micro-HDMI + USB-A.
- **HDMI tops out at 4Kp60** (not 4K120).
- **Built-in WiFi has no monitor mode/injection.** Fox Hunt works with scan RSSI; for monitor mode add a MediaTek MT7921U USB adapter (what Flipper One uses).
- Pi OS has vendor kernel/blobs – not the mainline/no-blob setup of Flipper One.

## Security
API requires a token from anywhere except localhost (`/etc/flipos/token`); inputs are validated and no shell is used.
Only scan/hunt networks and devices you own or have permission to test.

## Not tested on hardware
Written and syntax-checked without a Pi. Most likely to need tweaks: Kodi/cage package names, AP+STA concurrency on `ap0`.

## Build a flashable .img
- **Linux/VM:** `sudo ./build-img.sh` → `flipos-pi5.img.xz` (Plex is included; `PLEX=0` skips it).
- **No Linux:** push this folder to a GitHub repo → Actions → "Build FlipOS image" → Run workflow → download the artifact.
- Flash with Raspberry Pi Imager → *Use custom*. Login: user `flip`, password `flipos` (**change it with `passwd`**). SSH is off by default; turn it on in Imager's settings or create an empty `ssh` file on the boot partition.
- Untested end-to-end: first-boot behaviour of the custom user and the desktop package names may need tweaks.
