# FlipOS for Raspberry Pi 5

An unofficial, Flipper One–inspired multi-tool OS layer for the Raspberry Pi 5. A small SPI touch screen on the GPIO header runs a
Flipper One–style UI (orange backlight, black pixel text, five soft keys); plug in HDMI and a full desktop or Kodi appears on the monitor.

> **Status: early.** Written and tested in simulation, then debugged on a Pi 5 (Raspberry Pi OS Trixie, 3.5" ILI9486 touch screen).
> The pieces that depend on hardware (router access-point mode, SDR audio, CEC) still need testing on your Pi.
> See [Troubleshooting](#troubleshooting). Not affiliated with Flipper Devices.

## What you get

| App | What it does |
|---|---|
| Dashboard | CPU load, temperature, RAM, disk, power draw, uptime, IP |
| WiFi Router | wlan0 is the uplink (STA); share it over Ethernet, or through a second access point on the same radio |
| SDR Radio | RTL-SDR listener (FM, AM, SSB) with presets; audio plays on the Pi (HDMI or USB sound card) |
| Network Multitool | ping, traceroute, DNS, whois, public IP, interfaces, routes, ARP, iperf3 |
| Network Scanner | nmap host discovery and port/service scans |
| Attack Sensor | passive (never transmits): ARP spoofing, port scans, SYN floods, rogue DHCP, new hosts |
| HDMI / Media | what appears when a monitor is plugged in (desktop or Kodi), Plex server, HDMI-CEC TV on/standby/active source |
| Fox Hunt | find a WiFi access point by signal strength |
| Power Meter | estimated watts from the Pi 5 PMIC, temperature, load |

The same screen is also served as a **web page** (`http://flipos.local:8080`) with on-screen keys, a D-pad and keyboard support. A status strip above the screen lights up while the **SDR is playing** (frequency and mode) and while a **Fox Hunt** is running (*scanning* = one scan, *hunting* = tracking a signal); the same data is at `/api/activity` and inside `/api/status`.

## Hardware

- Raspberry Pi 5, microSD card or NVMe drive, official 27 W power supply
- **3.5" 480×320 "RPi Display" SPI screen with XPT2046 touch** (ILI9486-type, the goodtft/Waveshare style) — the tested panel.
  ST7789 / ILI9341 SPI panels also work in raw-SPI mode (`display.st7789.example.json`)
- Optional: RTL-SDR dongle, USB WiFi adapter (e.g. MT7921U) for monitor-mode work, HDMI monitor or TV, USB keyboard/mouse

## Differences from the real Flipper One

- No RP2350 co-processor or boot menu: the UI starts once Linux has booted.
- The Pi 5's USB-C port is power only: no DisplayPort Alt Mode, no one-cable USB gadget mode. The desktop uses micro-HDMI plus USB-A.
- HDMI tops out at 4Kp60 (not 4K120).
- The built-in WiFi has no monitor mode or injection. Fox Hunt uses scan signal strength; add a USB adapter for monitor mode.
- Raspberry Pi OS uses the vendor kernel; this is not the mainline/no-blob setup of Flipper One.

## How it fits together

- **Small screen = FlipOS.** `flipdisplay.py` draws the Flipper One–style UI straight into the screen's framebuffer (`/dev/fb1`, made by the kernel driver) and reads touch from the kernel touch device. Without a framebuffer it drives the panel over raw SPI.
- **HDMI = desktop or Kodi.** `flipd.py` watches the HDMI connector. With a monitor connected it brings up the desktop (default) or Kodi, switches between them off-first-then-on, and leaves a working screen alone. The desktop runs as your own login.
- **Web page = the same screen.** The page shows the live frames from `flipdisplay.py` and sends your clicks and keys back.

## Install

### 1. Flash Raspberry Pi OS
1. Install [Raspberry Pi Imager](https://www.raspberrypi.com/software/). Choose **Raspberry Pi 5** and **Raspberry Pi OS (64-bit)** (the version with desktop; developed on Trixie).
2. Click **Edit settings**: set a username and password (this is your login — FlipOS never sets or knows it), your WiFi, and turn on **SSH**.
3. Boot the Pi with a monitor and keyboard attached, then update:
   ```
   sudo apt update && sudo apt full-upgrade -y && sudo reboot
   ```

### 2. Install the screen driver
The kernel driver turns the screen into a framebuffer (`/dev/fb1`) and handles the panel setup and touch chip. This guide uses
[goodtft/LCD-show](https://github.com/goodtft/LCD-show):
```
sudo apt install -y git
git clone https://github.com/goodtft/LCD-show.git
chmod -R 755 LCD-show
cd LCD-show
sudo ./LCD35-show          # add a rotation if needed, e.g. sudo ./LCD35-show 180
```
The Pi reboots and the screen shows the desktop. That is expected for now — the next steps move the desktop to HDMI.
Check it worked: `ls /dev/fb*` lists `fb0` (HDMI) and `fb1`, and `cat /sys/class/graphics/fb1/name` prints `fb_ili9486`.
(LCD-show is third-party and written for older Raspberry Pi OS releases. If it fails on your release, see Troubleshooting.)

### 3. Install FlipOS
```
git clone https://github.com/LiamLiamLiam123/flipOS-pi.git      # or copy and unzip the release zip
cd flipOS-pi
sudo ./install.sh              # PLEX=0 sudo ./install.sh  to skip Plex; if it says 'command not found': sudo bash install.sh
```
This installs the required packages (network tools, nmap, SDR tools, Kodi, cage, Xwayland, CEC tools, Python libraries), adds Plex,
creates the `flip` helper account (runs Kodi; the desktop runs as your own login), writes `/etc/flipos/*`, tells the desktop to ignore the small screen's touch,
and starts the `flipos-daemon` and `flipos-display` services. Packages that this Raspberry Pi OS release does not have are skipped with a message.
Re-running it is safe: your settings are kept and the services restart, so it is also how you **update**.

### 4. Move the desktop off the small screen
LCD-show puts the desktop and console on the small screen. Check what it changed, then undo it (every change keeps a `.flipos-bak` copy):
```
sudo flipos-lcdshow-cleanup            # report only
sudo flipos-lcdshow-cleanup --apply
sudo reboot
```

### 5. First boot
- The small screen shows the FlipOS menu (a few seconds after boot).
- If it asks you to **calibrate touch**, tap the three + targets on the screen (any key press or web click skips it until the next start; redo it later from *System → Calibrate touch*).
- **HDMI**: with a monitor connected, the desktop (default) or Kodi comes up on its own at boot, or a few seconds after you plug it in. Change this in *HDMI / Media → On plug-in: Desktop / Kodi / HDMI output off*.
- **Web page** from another device: `http://flipos.local:8080/?token=<token>` where the token is the output of `sudo cat /etc/flipos/token`
  (on the Pi itself no token is needed). The page remembers the token.

### Updating
```
cd ~/flipOS-pi && git pull
sudo ./install.sh               # if it says 'command not found': sudo bash install.sh
sudo bash flipos-diag.sh | head -5     # first lines show the installed version; it must match the newest one
```

## Using it

| Action | Touch (like the ESP32 Marauder) | Web page |
|---|---|---|
| Move up / down | tap the **top** / **bottom** third of the screen | ▲ ▼ buttons, arrow keys |
| Select | tap the **middle** third | OK button, Enter |
| Esc, View, Edit, Run | tap the labels in the bottom bar | ESC, VIEW, EDIT, RUN buttons |
| Power menu | the ⏻ slot in the bottom bar, or the icon at the top right | ⏻ button |
| Home | tap the title (top left) | APPS button |
| Type text | tap the on-screen keyboard keys | type on your computer's keyboard |

- On the SDR frequency and mode rows, the left / right third of the middle zone lowers / raises the value; the centre still selects.
- **A USB keyboard plugged into the Pi goes to the desktop / Kodi on HDMI only.** The small screen ignores it (touch and the web page control FlipOS). If you have no touch screen, set `"usb_keyboard": true` in `/etc/flipos/display.json` to control FlipOS with a keyboard (arrows, Enter, Esc, Tab = power menu, Home = menu); it is still ignored while the desktop or Kodi is showing.
- **WiFi Router:** leave *Uplink SSID* empty to use the WiFi the Pi is already on. Choose *Downstream*: `eth0 LAN` or `WiFi AP` (needs an AP password of 8+ characters). Press Run on *Router* to start/stop.
- **SDR Radio:** plug in an RTL-SDR with an antenna; Run plays. Audio goes to the Pi's default output.
- **Attack Sensor:** Run on *Sensor* to start. It sees broadcast traffic and traffic to or through the Pi, so it is most useful while the Pi is acting as your router.
- **Kodi:** FlipOS ends Kodi directly when switching (a normal quit makes Kodi tell the TV to power off over CEC). **TV remote in Kodi:** Kodi handles CEC itself, and it works through one adapter: libcec 7 and older always open `/dev/cec0` (= HDMI-A-1) even when the TV is on HDMI-A-2, and libcec 8 can also use `/dev/cec1`. So before every Kodi start `flipos-cec-perm` keeps only the adapter of a port whose screen gives the Pi a CEC address, hides the other one (root-only plus `/dev/null` over it), and, for libcec 7 and older, bind-mounts the usable adapter onto `/dev/cec0`. A udev rule keeps `/dev/cec*` openable for Kodi (group `video`, mode 0660). After every switch FlipOS sends the TV a "power on / active source" command. If the TV gives the Pi no EDID on the port the cable is in (`EDID: 0 bytes` in `sudo flipos-cec`: its DDC does not answer, so the kernel cannot learn the CEC address), `sudo flipos-cec edid <N>` (`N` = the TV HDMI input number the Pi is on, e.g. 2) saves an EDID with CEC address `N.0.0.0` for the connected port via the kernel DRM debugfs `edid_override`. It is a plain 1080p TV EDID (1080p60/50, 720p, 576p, 480p; stereo LPCM only, no 4K or multichannel passthrough) and replaces the screen's EDID; `sudo flipos-cec edid off` removes it and uses the screen's EDID again. Kodi and the desktop are restarted to take the new modes. Because the kernel reads a saved EDID only when the port is forced on (the screen's DDC does not answer), flipOS forces the port on while the saved EDID is in use, and puts the saved EDID back at boot and before every Kodi start. Behind an AVR give the full address, e.g. `2.1.0.0` (TV input 2, AVR input 1). If the remote still does nothing, try the other TV input numbers.


- **Plex:** installed but not started at boot; *HDMI / Media → Start Plex server*, then browse to `http://flipos.local:32400/web`.

## Files and configuration

| Path | Purpose |
|---|---|
| `/etc/flipos/display.json` | screen driver, size, rotation, pins, touch, optional font (`font_file`, `font_size`), framebuffer (`"fb": "auto"`, `"off"` forces raw SPI) |
| `/etc/flipos/hdmi.mode` | `desktop`, `kodi` or `off` — what HDMI shows right now (changed from *HDMI / Media*) |
| `/etc/flipos/hdmi.boot` | what HDMI shows after every boot (default `desktop`; set `kodi` to boot into Kodi). Picking Kodi in *HDMI / Media* lasts until the next reboot |
| `/etc/flipos/token` | web page access token |
| `/etc/flipos/ui.json` | saved app settings (router, SDR) |
| `/etc/flipos/touch.json` | touch calibration (made on first start; redo from *System → Calibrate touch*) |

Change a setting, then `sudo systemctl restart flipos-display`.

## Troubleshooting

Run `sudo flipos-diag` for a one-paste screen / HDMI / touch report (saved to `~/flipos-diag.txt`; its first lines show the installed version),
or `sudo flipos-doctor` for a Kodi/web health check. Useful logs:
```
journalctl -u flipos-display -n 40 --no-pager     # screen UI (add -f and tap the screen to see each tap)
journalctl -u flipos-daemon  -n 40 --no-pager     # control daemon, HDMI switching
journalctl -u flipos-kodi    -n 40 --no-pager     # Kodi on HDMI
journalctl -u lightdm        -n 40 --no-pager     # desktop login
```

| Problem | Fix |
|---|---|
| Small screen shows the desktop, or the desktop/web page is cut off | LCD-show's setup is still active: run `sudo flipos-lcdshow-cleanup --apply` and reboot. The web page has a compact layout that fits 480×320 |
| A black text shell / login prompt shows on the small screen at boot | the installer keeps the text console off the small screen two ways: boot options `fbcon=map:0 logo.nologo vt.global_cursor_default=0` in `/boot/firmware/cmdline.txt`, and a boot service (`flipos-console`) that releases the console from the framebuffers (needed when no monitor is plugged in, because then the small screen is the only framebuffer). Re-run `sudo ./install.sh`, `sudo reboot`, and run `sudo bash flipos-diag.sh` (section *text console*). Side effect: HDMI has no text console either, only the desktop/Kodi; `sudo touch /etc/flipos/keep-console` brings it back |
| Small screen blank | `ls /dev/fb*` should list `fb1`; run `sudo flipos-lcdshow-cleanup` and check `journalctl -u flipos-display`. Without a kernel framebuffer FlipOS drives the panel over raw SPI (needs SPI on: `ls /dev/spidev0.*`) |
| Touch does nothing or lands in the wrong place | calibrate on the real screen (*System → Calibrate touch*). `journalctl -u flipos-display -f`, then tap: each tap prints `tap raw=… -> screen=…`. No lines = the touch device is not being read |
| Stuck on the calibration screen | tap the three + targets on the real screen, or press any key / click the web page to skip for now (it asks again next start) |
| No HDMI output | LCD-show can remove the Pi 5's HDMI graphics driver line: run `sudo flipos-lcdshow-cleanup` (report), then `--apply`, and reboot. Check `journalctl -u lightdm -n 40 --no-pager` |
| Desktop keeps restarting | an old copy of FlipOS is installed — update (see above) and check the version in `sudo bash flipos-diag.sh`. FlipOS never restarts a desktop that is already showing |
| HDMI picture is 4:3 / wrong size (sometimes) | `sudo env DISPLAY=:0 XAUTHORITY=/var/run/lightdm/root/:0 xrandr` shows `0mm x 0mm` and only 1024x768 / 800x600 / 640x480 when the TV did not tell the Pi its size (EDID). Causes: the TV was still waking up when the desktop started, or a flaky micro-HDMI cable/adapter/KVM (check: `sudo wc -c /sys/class/drm/card1-HDMI-A-2/edid`, 0 = not read, 256 = good; try the other port or a better cable). FlipOS waits for the EDID, asks the kernel to look again, and for 90 s after start/re-plug keeps the desktop on the TV's real size. If the TV stays silent it uses the size it remembered from the last good start (`/etc/flipos/hdmi.res.learned`), else 1280x720 (16:9). Set your own: `echo 1920x1080 \| sudo tee /etc/flipos/hdmi.res`. Some TVs also show 16:9 as 4:3 when their *Picture size / Aspect ratio* is not *Auto / 16:9 / Just Scan / PC* |
| Kodi (or the desktop) comes up in the wrong size at boot | Kodi cannot be resized after it starts, so force the size from boot: `sudo flipos-hdmi-size 1280x720` (or `1920x1080` for a Full HD TV; `auto` undoes it), then `sudo reboot`. PC-style sizes such as 1360x768 are refused unless the TV listed them, because many TVs go black on them. It adds `video=HDMI-A-1:…@60 video=HDMI-A-2:…@60` to `/boot/firmware/cmdline.txt` |
| Picture is stretched | the made-up size (used only when the TV does not report one) now uses standard TV/DMT timings. Also check the TV's *Picture size / Aspect ratio* (Auto / 16:9 / Just Scan, not Zoom or Full-stretch). `echo pc \| sudo tee /etc/flipos/hdmi.timing` switches to PC-style timings (some TVs then stretch) |
| Picture goes outside the screen (overscan) | the TV crops the edges. **Desktop:** `sudo flipos-hdmi-size overscan 3` shrinks the picture 3 % on every side, immediately and on every boot (try 2-6 until you see the whole picture; `overscan 0` turns it off). **Kodi:** it has its own setting, *Settings → System → Display → Video calibration* (move the corners until the arrows are just visible). Or fix it on the TV: *Picture size / Aspect ratio* → **Just Scan / Screen Fit / Full Pixel / Native**, or set the HDMI input to **PC / Game** mode |
| HDMI stays black for a minute or more after power-on | the desktop starts as soon as logins are allowed and the graphics driver is up (about 15-30 s after power-on with no text console on HDMI: the small screen comes first). Longer = something slow: `sudo bash flipos-diag.sh` (sections *boot timing*, *flipos-daemon log*) |
| Nothing on HDMI after boot (the desktop should be there) | FlipOS waits for the desktop (up to 90 s at boot instead of killing a slow start), retries a desktop that did not come up (several times, with growing pauses), and never restarts a desktop that is already showing. See what happened: `sudo journalctl -u flipos-daemon -b --no-pager \| grep hdmi:` (lines like `lightdm is up after 31 s` or `did not come up`). If it never comes up, `sudo bash flipos-diag.sh` (sections *lightdm log*, *HDMI connectors*, *config.txt*) and `sudo flipos-lcdshow-cleanup` (LCD-show can remove the Pi 5's HDMI graphics driver line) |
| HDMI stays black after boot | most often a forced size the TV refuses (PC-style sizes like 1360x768 or 1024x768 are the usual culprits). SSH in and run `sudo flipos-hdmi-size auto` then `sudo reboot`. No SSH? Put the SD card in a computer and delete every `video=HDMI-A-…` option from `cmdline.txt` on the boot partition. Then `sudo bash flipos-diag.sh` (sections *HDMI size settings*, *lightdm log*) shows whether the desktop is running. Use only TV sizes (1280x720, 1920x1080) |
| Kodi or the desktop reacts when you touch the small screen | the installer adds a udev rule (`/etc/udev/rules.d/99-flipos-ignore-touch.rules`) that moves that touch device to its own seat and makes its device node root-only, so only FlipOS sees it; re-run `sudo ./install.sh` and **reboot** (rules apply cleanly to Kodi/desktop only at start). Check: `sudo bash flipos-diag.sh`, section *touch device as the desktop/Kodi see it* |
| The TV remote does not control Kodi / Kodi's CEC adapter does not work / Kodi sees no TV | Re-run `sudo ./install.sh` (it installs `flipos-cec-perm`, run before each Kodi start), then restart Kodi. `sudo flipos-cec` prints, for each adapter, its HDMI port, owner and mode, what is mounted over it, and the CEC address the screen's EDID gives the Pi: `none` means that port can never do CEC (turn CEC on in the TV, use the other HDMI port, remove any HDMI switch or adapter). If the cable cannot be moved to the other port and the used port still shows `EDID: 0 bytes`, give the kernel a saved EDID with the TV input number: `sudo flipos-cec edid <N>` (see the Kodi bullet above), then check `sudo flipos-cec` again (`sudo flipos-cec edid off` removes it). Turn on CEC on the TV (Samsung *Anynet+*, LG *Simplink*, Sony *Bravia Sync*, Philips *EasyLink*, TCL/Hisense *T-Link / CEC*). The web page pill is based on Kodi's own log (it says *NOT connected* while Kodi keeps logging that it cannot open the adapter); details: `sudo flipos-cec` (add `test` to stop Kodi for a few seconds and ask the TV over CEC directly). FlipOS wakes the TV *before* Kodi starts and never runs its own CEC client while Kodi is up (a second client makes Kodi's open fail) |
| Web page shows `Error 404 Not Found` | `/opt/flipos/ui/index.html` is missing or an old daemon is running: re-run `sudo ./install.sh` (it now checks this and prints a self-test), then `curl -i http://127.0.0.1:8080/` and `sudo journalctl -u flipos-daemon -n 30`. If `sudo ss -ltnp \| grep :8080` shows Kodi, turn off Kodi's web server (Settings → Services → Control) |
| No sound from the SDR / fox hunt | Web page: tick **Sound in this browser** (browsers need a click), press **Play**/**Hunt**. For the Pi's speakers use the **Pi out** list (automatic, USB, HDMI port, Bluetooth via PipeWire) and press **Test**. The page now shows why the SDR did not start (e.g. *No supported devices found* = dongle not seen: `lsusb`, replug; the installer blacklists the kernel TV drivers). Details: `sudo flipos-diag` (sections *audio*, *SDR dongle*) |
| Kodi CEC pill says NOT connected | `sudo flipos-cec` shows adapters, permissions, libcec and Kodi's own CEC log lines (also logged as `KODI DID NOT CONNECT TO CEC` in `journalctl -u flipos-daemon`). The check only watches; it never restarts Kodi |
| Web page says it can't reach the Pi | open it with `?token=…` (`sudo cat /etc/flipos/token`) |
| Kodi does not start | `sudo apt install -y kodi cage xwayland`, then pick Kodi in *HDMI / Media* |
| TV turns off when leaving Kodi | In Kodi: Settings → System → Input → Peripherals → CEC Adapter → set "power off devices when stopping Kodi" to not power off |
| Plex install fails | the package source is `https://repo.plex.tv/deb/` (see `install.sh`) |
| Router start shows `key-mgmt: property is missing` | the uplink network needs a password, or leave *Uplink SSID* empty if the Pi is already connected |
| Wrong password | the Pi login is the username/password you set in Raspberry Pi Imager (`flipper` in the examples). The `flip` helper account has no password unless you set one: `sudo passwd flip` |

## Build a flashable image (optional, untested)
`sudo ./build-img.sh` (Debian/Ubuntu, ~15 GB free) or run the **Build FlipOS image** GitHub Action. Result: `flipos-pi5.img.xz` for Imager → *Use custom*.
Login `flip` / `flipos` (change it). The image does **not** include the third-party screen driver; run LCD-show after first boot, then `sudo flipos-lcdshow-cleanup --apply`.

## Repository layout
```
install.sh                    installer (also used by build-img.sh); re-run it to update
flipd.py                      control daemon: apps' backend, HDMI hot-plug, sensor, web relay
flipdisplay.py                the UI: Flipper One-style screen for the SPI display + touch, also served as frames to the web page
ui/index.html                 web page (device frame, keys, live screen)
display.example.json          3.5" 480x320 ILI9486 + touch preset
display.st7789.example.json   raw SPI ST7789 preset
flipos-diag.sh                one-paste report for screen / HDMI / touch problems
flipos-doctor.sh              Kodi / web health check
flipos-hdmi-size.sh           force the HDMI size from boot (TV that does not report its size)
flipos-lcdshow-cleanup.sh     undo LCD-show's desktop-on-small-screen setup
build-img.sh, .github/        image builder and CI workflow
```

## Security
The API needs a token from anywhere except localhost, validates inputs and never uses a shell. Only scan or test networks and devices you own or have permission to test.

## Uninstall
```
sudo systemctl disable --now flipos-daemon flipos-display flipos-kodi
sudo rm -rf /opt/flipos /etc/flipos /etc/systemd/system/flipos-*.service /usr/local/bin/flipos-* /etc/X11/xorg.conf.d/90-flipos-ignore-touch.conf
```

## Credits and license
Inspired by [Flipper One](https://flipper.net/pages/flipper-one) and its UI docs. Add a license file before sharing widely.
