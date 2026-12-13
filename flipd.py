#!/usr/bin/env python3
"""flipd - FlipOS control daemon for Raspberry Pi 5 (stdlib only). Serves ui/ + a small JSON API."""
import contextlib, glob, json, os, re, shutil, socket, struct, subprocess, threading, time, urllib.request
VERSION = '2026-12-12b'
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

UI = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ui')
PORT = int(os.environ.get('FLIPOS_PORT', 8080))
TOKEN = open('/etc/flipos/token').read().strip() if os.path.exists('/etc/flipos/token') else None
ARG = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$')   # hosts / CIDRs / ifaces only
sdr_lock, sdr_procs = threading.Lock(), []

def sh(cmd, t=20, inp=None):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=t, input=inp)
        return (r.stdout + r.stderr).strip()
    except FileNotFoundError: return cmd[0] + ': not installed'
    except subprocess.TimeoutExpired: return 'timed out'

def rd(p, d=''):
    try: return open(p).read().strip()
    except OSError: return d

def watts():  # estimated from the Pi 5 PMIC rails
    o = sh(['vcgencmd', 'pmic_read_adc']); cur, vol = {}, {}
    for m in re.finditer(r'(\w+?)_([AV]) (?:current|volt)\(\d+\)=([\d.]+)', o):
        (cur if m[2] == 'A' else vol)[m[1]] = float(m[3])
    return round(sum(cur[k] * vol[k] for k in cur if k in vol and k != 'EXT5V'), 2) if cur else 0

def status():
    mem = dict(re.findall(r'(\w+):\s+(\d+)', rd('/proc/meminfo')))
    used = 100 - 100 * int(mem.get('MemAvailable', 1)) / max(1, int(mem.get('MemTotal', 1)))
    return dict(version=VERSION, host=os.uname().nodename, ip=sh(['hostname', '-I']).split(' ')[0],
                temp=int(rd('/sys/class/thermal/thermal_zone0/temp', '0')) / 1000,
                load=os.getloadavg()[0], mem=round(used), watts=watts(),
                disk=round(100 * shutil.disk_usage('/').used / shutil.disk_usage('/').total), up=int(float(rd('/proc/uptime', '0').split()[0])),
                hdmi_active=any(l == 'active' for l in sh(['systemctl', 'is-active', 'lightdm', 'flipos-kodi']).split()), activity=activity())

# ---- 1. WiFi router: wlan0 = uplink (STA), downstream = eth0 or a virtual AP on the same radio
def nm_names(*a): return sh(['nmcli', '-t', '-f', 'NAME', 'con', 'show', *a]).splitlines()

def router(d):
    for c in ('flipos-lan', 'flipos-ap'): sh(['nmcli', 'con', 'delete', c])
    sh(['iw', 'dev', 'ap0', 'del'])
    if d.get('action') == 'stop': return 'Router stopped\nRESULT: OFF'
    out, up = [], d.get('up_ssid')
    if up and sh(['nmcli', '-t', '-f', 'GENERAL.CONNECTION', 'dev', 'show', 'wlan0']).split(':', 1)[-1].strip() != up:
        if up in nm_names():  # saved profile (e.g. set up in Imager) -> no password needed
            out.append(sh(['nmcli', 'con', 'up', 'id', up, 'ifname', 'wlan0'], 45))
        elif d.get('up_pass'):
            out.append(sh(['nmcli', 'dev', 'wifi', 'connect', up, 'password', d['up_pass'], 'ifname', 'wlan0'], 45))
        else:
            return f'Error: uplink "{up}" needs a password.\nLeave Uplink SSID empty to use the WiFi the Pi is already on.\nRESULT: OFF'
    if d.get('down', 'eth0') == 'eth0':
        out.append(sh(['nmcli', 'con', 'add', 'type', 'ethernet', 'ifname', 'eth0', 'con-name', 'flipos-lan', 'connection.autoconnect', 'no',
                       'ipv4.method', 'shared', 'ipv4.addresses', '192.168.50.1/24']))
        out.append(sh(['nmcli', 'con', 'up', 'flipos-lan']))
    else:
        pw = d.get('ap_pass') or ''
        if len(pw) < 8: return 'Error: AP password must be 8+ chars\nRESULT: OFF'
        ch = re.search(r'channel (\d+)', sh(['iw', 'dev', 'wlan0', 'info']))
        r = sh(['iw', 'dev', 'wlan0', 'interface', 'add', 'ap0', 'type', '__ap'])
        if r: out.append('iw: ' + r)
        for _ in range(12):  # NetworkManager needs a moment to notice the new interface
            if 'ap0' in sh(['nmcli', '-t', '-f', 'DEVICE', 'dev']).splitlines(): break
            time.sleep(.5)
        else: return '\n'.join(out + ['Error: could not create the ap0 interface (WiFi chip may not allow AP + client together).', 'Use Downstream = eth0 instead.', 'RESULT: OFF'])
        sh(['nmcli', 'dev', 'set', 'ap0', 'managed', 'yes'])
        a = ['nmcli', 'con', 'add', 'type', 'wifi', 'ifname', 'ap0', 'con-name', 'flipos-ap', 'connection.autoconnect', 'no',
             'ssid', d.get('ap_ssid') or 'FlipOS', '802-11-wireless.mode', 'ap', 'ipv4.method', 'shared',
             'ipv4.addresses', '192.168.51.1/24', 'wifi-sec.key-mgmt', 'wpa-psk', 'wifi-sec.psk', pw]
        if ch:  # AP must share the uplink's channel (single radio)
            n = int(ch[1]); a += ['802-11-wireless.band', 'a' if n > 14 else 'bg', '802-11-wireless.channel', str(n)]
        out += [sh(a), sh(['nmcli', 'con', 'up', 'flipos-ap'], 30)]
    on = bool({'flipos-lan', 'flipos-ap'} & set(nm_names('--active')))
    return '\n'.join(o for o in out if o) + f'\nRESULT: {"ON" if on else "OFF"}'

# ---- 2. SDR: rtl_fm -> ffmpeg -> mp3 stream to the browser
sdr_info = {}   # what the SDR is tuned to while it plays (shown on the web page)
def kill_sdr():
    for p in sdr_procs: p.kill()
    sdr_procs.clear(); sdr_info.clear()

def sdr_state():
    if any(p.poll() is None for p in sdr_procs) and sdr_info: return dict(on=True, **sdr_info)   # a dead rtl_fm (no dongle) is not "in use"
    return {'on': False}

def stream_sdr(h, q):
    try: f = float(q['f'][0]); m = q.get('m', ['wbfm'])[0]
    except (KeyError, ValueError): return h.send_error(400)
    if not 0.5 <= f <= 1766 or m not in ('wbfm', 'fm', 'am', 'usb', 'lsb'): return h.send_error(400)
    with sdr_lock:
        kill_sdr()
        try:
            rf = subprocess.Popen(['rtl_fm', '-f', f'{f}M', '-M', m, '-s', '170k' if m == 'wbfm' else '24k', '-r', '48k']
                                  + (['-E', 'deemp'] if m == 'wbfm' else []) + ['-'],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            ff = subprocess.Popen(['ffmpeg', '-loglevel', 'quiet', '-f', 's16le', '-ar', '48000', '-ac', '1', '-i', '-',
                                   '-f', 'mp3', '-b:a', '96k', '-'], stdin=rf.stdout, stdout=subprocess.PIPE)
        except FileNotFoundError: return h.send_error(503, 'rtl-sdr/ffmpeg not installed')
        rf.stdout.close(); mine = [rf, ff]; sdr_procs[:] = mine; sdr_info.update(freq=f, mode=m, via='browser')
    h.send_response(200); h.send_header('Content-Type', 'audio/mpeg'); h.send_header('Cache-Control', 'no-store'); h.end_headers()
    try:
        while True:
            c = os.read(ff.stdout.fileno(), 4096)
            if not c: break
            h.wfile.write(c)
    except OSError: pass
    finally:
        with sdr_lock:
            if sdr_procs == mine: kill_sdr()

# ---- 3. Network multitool
TOOLS = {'ping': ['ping', '-c', '4', '-W', '2'], 'trace': ['traceroute', '-m', '15', '-w', '2'],
         'dns': ['dig', '+short'], 'whois': ['whois'], 'speed': ['iperf3', '-t', '5', '-c']}
NOARG = {'myip': ['curl', '-s', '-m', '6', 'https://ifconfig.me'], 'ifaces': ['ip', '-br', 'addr'],
         'routes': ['ip', 'route'], 'neigh': ['ip', 'neigh']}
def tool(d):
    n, a = d.get('name'), d.get('arg', '')
    if n in NOARG: return sh(NOARG[n])
    if n in TOOLS and ARG.match(a): return sh(TOOLS[n] + [a], 60) or '(no answer)'
    return 'bad request'

# ---- 4. Network scanner (active: nmap)
def scan(d):
    t = d.get('target') or (re.search(r'^(\d+\.\d+\.\d+\.\d+/\d+)', sh(['ip', '-4', 'route', 'show', 'scope', 'link']), re.M) or [''])[0]
    if not ARG.match(t or ''): return 'bad or unknown target'
    if d.get('kind') == 'ports': return sh(['nmap', '-F', '-sV', '--version-light', t], 240)
    return sh(['nmap', '-sn', t], 120)

# ---- 5/6. Desktop mode + TV media box
HDMI_MODE = '/etc/flipos/hdmi.mode'   # desktop | kodi | off
def hdmi_connected():
    return any(rd(p) == 'connected' for p in glob.glob('/sys/class/drm/card*-HDMI-A-*/status'))

hdmi_lock = threading.Lock(); hdmi_force = threading.Event()
def cec_dev():  # Pi 5: HDMI-A-1 -> /dev/cec0, HDMI-A-2 -> /dev/cec1
    for conn, dev in (('HDMI-A-1', '/dev/cec0'), ('HDMI-A-2', '/dev/cec1')):
        if os.path.exists(dev) and any(rd(p) == 'connected' for p in glob.glob(f'/sys/class/drm/card*-{conn}/status')): return dev
    return None

cec_lock = threading.Lock(); WAKE = None
def log(*a): print('hdmi:', *a, flush=True)   # shows in: journalctl -u flipos-daemon

def kodi_active():  # Kodi owns the CEC adapter while it runs (its TV-remote control) - nothing else may open it then
    return sh(['systemctl', 'is-active', 'flipos-kodi']) in ('active', 'activating')

# TV remote -> Kodi: by default Kodi uses CEC itself (FlipOS never touches CEC while Kodi runs).
# Opt-in alternative: /etc/flipos/cec.mode = bridge -> FlipOS owns the adapter (one cec-client) and types the remote's keys through a virtual
# keyboard (uinput). Kodi then cannot open CEC and shows 'could not initialise' - only use it if Kodi's own CEC does not work.
CEC_MODE = '/etc/flipos/cec.mode'; CEC_FLAG = os.environ.get('FLIPOS_CEC_FLAG', '/run/flipos-cec-bridge'); CEC_BIN = 'cec-client'
CEC_KEYS = {0x00: 'KEY_ENTER', 0x01: 'KEY_UP', 0x02: 'KEY_DOWN', 0x03: 'KEY_LEFT', 0x04: 'KEY_RIGHT',    # CEC remote code -> keyboard key (Kodi's default keymap)
            0x09: 'KEY_HOME', 0x0A: 'KEY_C', 0x0B: 'KEY_C', 0x0D: 'KEY_BACKSPACE', 0x2B: 'KEY_ENTER',   # root menu = home, setup/contents = context menu, exit = back
            0x20: 'KEY_0', 0x21: 'KEY_1', 0x22: 'KEY_2', 0x23: 'KEY_3', 0x24: 'KEY_4', 0x25: 'KEY_5', 0x26: 'KEY_6', 0x27: 'KEY_7', 0x28: 'KEY_8', 0x29: 'KEY_9',
            0x30: 'KEY_PAGEUP', 0x31: 'KEY_PAGEDOWN', 0x37: 'KEY_PAGEUP', 0x38: 'KEY_PAGEDOWN', 0x35: 'KEY_I',
            0x44: 'KEY_P', 0x45: 'KEY_X', 0x46: 'KEY_SPACE', 0x48: 'KEY_R', 0x49: 'KEY_F', 0x4B: 'KEY_DOT', 0x4C: 'KEY_COMMA'}
BR = {'proc': None, 'ui': None, 'ec': None, 'down': None, 'seen': 0.0, 'want': False, 'last': 0.0, 'kl': threading.Lock()}

def make_uinput():
    from evdev import UInput, ecodes
    return UInput({ecodes.EV_KEY: sorted({getattr(ecodes, k) for k in CEC_KEYS.values()})}, name='FlipOS CEC remote'), ecodes

def bridge_alive():
    p = BR['proc']; return bool(p and p.poll() is None)

def bridge_cmd(text):   # commands for cec-client: "on 0", "standby 0", "as"
    try: BR['proc'].stdin.write(text + '\n'); BR['proc'].stdin.flush(); return True
    except (OSError, ValueError, AttributeError): return False

def _key(k, down):      # caller holds BR['kl']
    ui = BR['ui']
    if ui is None: return
    try: ui.write(BR['ec'].EV_KEY, k, 1 if down else 0); ui.syn()
    except OSError: pass
    BR['down'] = k if down else None

def bridge_key(code, pressed):
    name = CEC_KEYS.get(code)
    if not name: return
    k = getattr(BR['ec'], name)
    with BR['kl']:
        if pressed:
            BR['seen'] = time.time()
            if BR['down'] == k: return                      # the TV repeats "pressed" while a button is held: the compositor repeats the key itself
            if BR['down'] is not None: _key(BR['down'], False)
            _key(k, True)
        elif BR['down'] == k: _key(k, False)

def _bridge_read(p, ready, done):
    for line in p.stdout:
        line = line.strip(); m = re.match(r'key (pressed|released): .*\(([0-9a-fA-F]+)\)', line)
        if m:
            bridge_key(int(m[2], 16), m[1] == 'pressed')
            if m[1] == 'pressed': log('cec: remote ' + line)
        elif line:
            if 'waiting for input' in line: ready.set()
            log('cec:', line[:200])
    done.set()                                      # cec-client's output ended: it exited
    with BR['kl']:
        if BR['down'] is not None: _key(BR['down'], False)

def _bridge_watchdog(p):   # a lost "released" must never leave a key stuck down
    while p.poll() is None:
        time.sleep(.1)
        with BR['kl']:
            if BR['down'] is not None and time.time() - BR['seen'] > .6: _key(BR['down'], False)

def bridge_start():     # True = FlipOS owns CEC (remote works through the virtual keyboard); False = Kodi must use CEC itself
    if rd(CEC_MODE, 'kodi') != 'bridge': return False       # default: Kodi uses CEC itself; the bridge is opt-in
    if bridge_alive(): return True
    d = cec_dev()
    if not d: log('cec: no CEC adapter on a connected port'); return False
    ready, done = threading.Event(), threading.Event()
    with cec_lock:      # waits for a running one-shot cec-client to finish
        bridge_stop()
        try: ui, ec = make_uinput()
        except Exception as e: log('cec: cannot create the virtual keyboard (' + repr(e) + ') - Kodi uses CEC itself'); return False
        try: p = subprocess.Popen([CEC_BIN, '-d', '1', '-t', 'p', '-o', 'FlipOS', d], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        except OSError as e: ui.close(); log('cec: cec-client failed to start:', repr(e)); return False
        BR.update(proc=p, ui=ui, ec=ec, down=None, want=True, last=time.time())
        try: open(CEC_FLAG, 'w').write('1')                 # flipos-cec-perm: adapters root-only so Kodi leaves CEC alone
        except OSError: pass
        for f, a in ((_bridge_read, (p, ready, done)), (_bridge_watchdog, (p,))): threading.Thread(target=f, args=a, daemon=True).start()
    t0 = time.time()
    while time.time() - t0 < 15 and not done.is_set():
        if ready.wait(.5) or time.time() - t0 > 8: break    # cec-client prints "waiting for input" when it is connected to the adapter
    if done.is_set() or p.poll() is not None: log('cec: cec-client exited right away - Kodi uses CEC itself'); bridge_stop(); return False
    log('cec: remote bridge running on', d); bridge_cmd('on 0'); bridge_cmd('as')   # wake the TV and select this input
    return True

def bridge_stop():
    BR['want'] = False; p = BR['proc']; BR['proc'] = None
    try: os.remove(CEC_FLAG)
    except OSError: pass
    if p and p.poll() is None:
        try: p.stdin.write('q\n'); p.stdin.flush()
        except (OSError, ValueError): pass
        try: p.wait(3)
        except subprocess.TimeoutExpired: p.kill(); p.wait()
    with BR['kl']:
        if BR['down'] is not None: _key(BR['down'], False)
        ui = BR['ui']; BR['ui'] = None
    if ui:
        try: ui.close()
        except OSError: pass

def cec(cmd):
    with cec_lock:
        if bridge_alive(): return 'sent' if bridge_cmd(cmd) else None   # the bridge owns the adapter
        # a second CEC client (cec-client) next to Kodi takes the adapter away from it: Kodi's CEC then fails to start and the TV remote
        # stops controlling Kodi (only the touch screen works). So never touch CEC while Kodi runs.
        if kodi_active(): return None
        d = cec_dev()
        return sh([CEC_BIN, '-s', '-d', '1'] + ([d] if d else []), 25, cmd)

def tv_wake():  # wake the TV and make the Pi the active source (desktop: afterwards; Kodi: BEFORE Kodi starts - Kodi then owns CEC)
    cec('on 0'); cec('as')

def wake_later(delay):
    global WAKE
    if WAKE: WAKE.cancel()
    WAKE = threading.Timer(delay, tv_wake); WAKE.daemon = True; WAKE.start()

def wake_cancel():
    global WAKE
    if WAKE: WAKE.cancel(); WAKE = None

OVS_DONE = {}
def set_fix_window():
    global HDMI_FIX_UNTIL; HDMI_FIX_UNTIL = time.time() + 90; OVS_DONE.clear()

def hdmi_edid_ok():  # has the monitor told us its size yet? (without it the Pi falls back to a 4:3 mode)
    for p in glob.glob('/sys/class/drm/card*-HDMI-A-*/status'):
        if rd(p) == 'connected':
            try:
                if len(open(os.path.dirname(p) + '/edid', 'rb').read()) >= 128: return True
            except OSError: pass
    return False

RES_USER, RES_LEARNED = '/etc/flipos/hdmi.res', '/etc/flipos/hdmi.res.learned'   # your own size / the size remembered from the last time the TV answered
CEA = {'1920x1080': '148.50 1920 2008 2052 2200 1080 1084 1089 1125 +hsync +vsync', '1280x720': '74.25 1280 1390 1430 1650 720 725 730 750 +hsync +vsync',
       '1360x768': '85.50 1360 1424 1536 1792 768 771 777 795 +hsync +vsync', '1366x768': '85.25 1366 1436 1579 1792 768 771 774 798 +hsync +vsync'}

def xr(args, env, t=15):
    try: return subprocess.run(['xrandr'] + args, capture_output=True, text=True, timeout=t, env=env).stdout
    except (OSError, subprocess.TimeoutExpired): return ''

def xr_parse(out):  # connected outputs -> current mode, preferred mode ('+'), all modes
    res = {}; name = None
    for l in out.splitlines():
        if not l.startswith(' '): name = l.split()[0] if ' connected' in l else None; res[name] = dict(cur=None, pref=None, modes=[]) if name else None; continue
        t = l.split()
        if name and t:
            res[name]['modes'].append(t[0]); fl = ' '.join(t[1:])
            if '*' in fl: res[name]['cur'] = t[0]
            if '+' in fl: res[name]['pref'] = t[0]
    return {k: v for k, v in res.items() if k and v}

def tv_safe(res):  # TVs always accept the standard TV sizes; PC-style sizes (1360x768, 1024x768 ...) can leave a TV's screen black
    m = re.match(r'^(\d+)x(\d+)$', res or '')
    if not m: return '1280x720'
    return res if res in ('1280x720', '1920x1080') else ('1920x1080' if int(m[2]) > 800 else '1280x720')

def xr_custom(name, res, modes, env):  # add a 16:9 mode by hand (used when the TV's own list of sizes is missing)
    # default = standard TV/DMT timings: the TV knows the picture shape (no stretching). If the TV crops the edges (overscan) set the TV to
    # Just Scan / Screen Fit / PC mode. Alternative: echo pc > /etc/flipos/hdmi.timing  (PC-style CVT timings, some TVs then stretch the picture).
    pc = rd('/etc/flipos/hdmi.timing') == 'pc'; mode = res + ('_pc' if pc else '_tv')
    if mode not in modes:
        line = None if pc else CEA.get(res)
        if not line:
            try:
                w, h = res.split('x'); c = subprocess.run(['cvt', w, h, '60'], capture_output=True, text=True, timeout=10).stdout
                m = [l for l in c.splitlines() if l.startswith('Modeline')]
                line = m[0].split(None, 2)[2] if m else None
            except (OSError, subprocess.TimeoutExpired, ValueError): pass
        if not line: return
        xr(['--newmode', mode] + line.split(), env); xr(['--addmode', name, mode], env)
    xr(['--output', name, '--mode', mode], env)

def overscan_matrix(w, h, pct):  # shrink the picture by pct % on every side: sample the desktop larger than the output, centred
    k = 1 / (1 - 2 * pct / 100.0)
    return f"{k:.5f},0,{-(k - 1) * w / 2:.2f},0,{k:.5f},{-(k - 1) * h / 2:.2f},0,0,1"

def apply_overscan(info, env):  # /etc/flipos/hdmi.overscan = percent per side (set with: sudo flipos-hdmi-size overscan 3)
    try: pct = float(rd('/etc/flipos/hdmi.overscan') or 0)
    except ValueError: pct = 0
    for name, v in info.items():
        cur = (v.get('cur') or '').split('_')[0]
        m = re.match(r'^(\d+)x(\d+)$', cur)
        key = (name, cur, pct)
        if not m or OVS_DONE.get(name) == key: continue
        OVS_DONE[name] = key
        xr(['--output', name, '--transform', overscan_matrix(int(m[1]), int(m[2]), pct) if pct > 0 else '1,0,0,0,1,0,0,0,1'], env)

def hdmi_mode_fix():  # keep the X11 desktop on the TV's real size, not the 4:3 fallback
    env = dict(os.environ, DISPLAY=':0', XAUTHORITY='/var/run/lightdm/root/:0')
    info = xr_parse(xr([], env))
    if not info: return
    if any(v['pref'] is None for v in info.values()):          # no preferred size listed = the TV's EDID was not read: ask the kernel to look again
        for p in glob.glob('/sys/class/drm/card*-HDMI-A-*/status'):
            if rd(p) == 'connected':
                try: open(p, 'w').write('detect')
                except OSError: pass
        time.sleep(1.5); info = xr_parse(xr([], env)) or info
    for name, v in info.items():
        if v['pref']:
            if v['cur'] != v['pref']: xr(['--output', name, '--auto'], env)
            elif rd(RES_LEARNED) != v['pref']:
                try: open(RES_LEARNED, 'w').write(v['pref'])       # remember the TV's real size for the times it does not answer
                except OSError: pass
        else:
            res = tv_safe((rd(RES_USER) or rd(RES_LEARNED) or '1280x720').strip())
            if re.match(r'^\d{3,4}x\d{3,4}$', res) and v['cur'] not in (res + '_tv', res + '_pc'): xr_custom(name, res, v['modes'], env)
    apply_overscan(xr_parse(xr([], env)) or info, env)

HDMI_SETTLE = 3
HDMI_FIX_UNTIL = 0.0   # until this time the watcher keeps checking that the desktop uses the monitor's preferred size
UP = {'lightdm': 'wf-panel-pi|pcmanfm|lxpanel|xfce4-panel|plasmashell|gnome-shell|cinnamon|mate-panel', 'flipos-kodi': 'kodi'}   # desktop shell / Kodi (not the login greeter)
def hdmi_up(unit):  # is the picture really there, not just a running service? (any user - the desktop may run as your own account)
    p = sh(['pgrep', UP[unit]]).split()
    return bool(p) and p[0].isdigit()

WAIT_UP = {'lightdm': 90, 'flipos-kodi': 45}   # seconds a slow start may take before it counts as failed (at boot the SD card is busy)

def hdmi_apply(force=False):
    with hdmi_lock: return _hdmi_apply(force)

def _hdmi_apply(force=False):  # returns True when HDMI shows what it should (or needs nothing), False when the desktop/Kodi did not come up
    mode = rd(HDMI_MODE, 'desktop')
    want = None if (not hdmi_connected() or mode == 'off') else ('flipos-kodi' if mode == 'kodi' else 'lightdm')
    act = lambda u: sh(['systemctl', 'is-active', u])
    on = [u for u in ('flipos-kodi', 'lightdm') if act(u) in ('active', 'activating')]
    if on == ([want] if want else []) and (not force or not want or hdmi_up(want)): return True   # already showing exactly this: never touch a working screen
    log(f'switching to {want or "nothing"} (mode={mode}, running={on})')
    wake_cancel(); bridge_stop()
    for u in ('flipos-kodi', 'lightdm'): sh(['systemctl', 'stop', u], 40)            # 1. switch everything off first
    for _ in range(30):                                                              # 2. wait until both are really down
        if all(act(u) not in ('active', 'activating', 'deactivating') for u in ('flipos-kodi', 'lightdm')): break
        time.sleep(.5)
    time.sleep(HDMI_SETTLE)                                                          # let the display settle
    if not want: return True
    if want == 'lightdm': sh(['plymouth', 'quit'])                                   # at boot a still-running splash screen can hold the display: let go of it
    if want == 'flipos-kodi': bridge_start()                                         # CEC stays with Kodi (it wakes the TV and takes the remote itself) unless the opt-in bridge is set
    for attempt in range(2):                                                         # 3. start the one you picked, and check it came up
        sh(['systemctl', 'reset-failed', want])
        with (cec_lock if want == 'flipos-kodi' else contextlib.nullcontext()):      # no stray cec-client may grab the adapter while Kodi opens it
            sh(['systemctl', 'start', want], 40)
        t0 = time.time()
        while time.time() - t0 < WAIT_UP[want]:                                      # a slow start is waited for, not killed and restarted
            time.sleep(.5); st = act(want)
            if st == 'active' and hdmi_up(want):
                log(f'{want} is up after {int(time.time() - t0)} s')
                if want == 'lightdm': set_fix_window(); wake_later(2)               # wake the TV and select this input (Kodi did that before it started)
                return True
            if st in ('failed', 'inactive'): break                                   # it died: no point waiting any longer
        log(f'{want} did not come up (attempt {attempt + 1}, state {act(want)})')
        if attempt == 0: sh(['systemctl', 'stop', want], 40); time.sleep(HDMI_SETTLE)   # one more try; the last attempt is left running
    return False

def hdmi_watch():  # plug in a monitor -> Kodi or desktop appears; unplug -> stops
    for _ in range(40):                                    # at boot: wait only for what the desktop needs (logins allowed, graphics up) - NOT for the whole
        if all(l == 'active' for l in sh(['systemctl', 'is-active', 'systemd-logind', 'systemd-user-sessions']).split()) and glob.glob('/dev/dri/card*'): break
        time.sleep(1)                                      # system (a slow network wait-online can keep it "starting" for 60-90 s and the screen stayed black)
    log('watcher started')
    last = None; off = 0; prev_eff = False; prev_c = False; retry_at = 0; tries = 0
    while True:
        try:                                               # this thread must never die: if it did, HDMI would stay black until the next restart
            c = hdmi_connected(); off = 0 if c else off + 1
            eff = c or off < 3                              # "unplugged" only after 3 polls (~6 s) without a monitor
            if c and not prev_eff:                          # a monitor was just plugged in: let it present its size first, or the Pi picks 4:3
                for _ in range(8):
                    if hdmi_edid_ok(): break
                    time.sleep(1.5)
                time.sleep(2)
            if c and not prev_c: set_fix_window()
            prev_c = c; prev_eff = eff
            if time.time() < HDMI_FIX_UNTIL: hdmi_mode_fix()   # no-op unless the size is not the monitor's preferred one
            if BR['want'] and not bridge_alive() and time.time() - BR['last'] > 10: log('cec: bridge stopped, restarting'); bridge_start()
            cur = (eff, rd(HDMI_MODE, 'desktop'))
            force = hdmi_force.is_set(); hdmi_force.clear()
            if force or cur != last:
                last = cur; tries = 0
                retry_at = 0 if hdmi_apply(force) else time.time() + 20
            elif retry_at and time.time() >= retry_at:      # the desktop/Kodi did not come up (slow or failed boot): try again, a working screen is left alone
                tries += 1; ok = hdmi_apply(True)
                retry_at = 0 if (ok or tries >= 4) else time.time() + 20 * (tries + 1)
                log(f'retry {tries}: {"up" if ok else "still not up"}')
            hdmi_force.wait(2)
        except Exception as e:
            log('watcher error:', repr(e)); time.sleep(2)

def hdmi(d):
    m = d.get('mode')
    if m not in ('desktop', 'kodi', 'off'): return 'bad mode'
    try: open(HDMI_MODE, 'w').write(m)
    except OSError as e: return f'cannot save: {e}'
    hdmi_force.set()   # the watcher switches right away (even if the mode is unchanged, e.g. Kodi was closed) - one request = one switch
    return f'HDMI mode: {m}' + ('' if hdmi_connected() else ' (no monitor plugged in yet)')

def desktop(d): return hdmi({'mode': 'desktop' if d.get('action') == 'start' else 'off'})

def sdr(d):  # play SDR audio on the Pi itself (HDMI audio / USB sound card)
    with sdr_lock:
        kill_sdr()
        if d.get('action') != 'start': return 'SDR stopped'
        try: f = float(d['freq']); m = d.get('mode', 'wbfm')
        except (KeyError, ValueError): return 'bad frequency'
        if not 0.5 <= f <= 1766 or m not in ('wbfm', 'fm', 'am', 'usb', 'lsb'): return 'bad frequency/mode'
        try:
            rf = subprocess.Popen(['rtl_fm', '-f', f'{f}M', '-M', m, '-s', '170k' if m == 'wbfm' else '24k', '-r', '48k']
                                  + (['-E', 'deemp'] if m == 'wbfm' else []) + ['-'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            ap = subprocess.Popen(['aplay', '-q', '-r', '48000', '-f', 'S16_LE', '-t', 'raw', '-c', '1', '-'], stdin=rf.stdout)
        except FileNotFoundError: return 'rtl-sdr / alsa-utils not installed'
        rf.stdout.close(); sdr_procs[:] = [rf, ap]; sdr_info.update(freq=f, mode=m, via='Pi audio')
    return f'Playing {f} MHz {m}'

def media(d):
    a = d.get('action')
    if a == 'kodi': return hdmi({'mode': 'kodi'})
    if a == 'plex': return sh(['systemctl', 'start', 'plexmediaserver']) or 'Plex server up: port 32400 /web'
    if a == 'stop': sh(['systemctl', 'stop', 'plexmediaserver']); return hdmi({'mode': 'off'})
    cmd = {'tv_on': 'on 0', 'tv_off': 'standby 0', 'tv_active': 'as'}.get(a)
    if not cmd: return 'bad request'
    if bridge_alive(): return 'sent' if bridge_cmd(cmd) else 'CEC bridge is not answering'
    if kodi_active():   # Kodi has the CEC adapter: ask Kodi, never open a second CEC client next to it
        r = sh(['kodi-send', '--action=' + {'tv_on': 'CECActivateSource', 'tv_active': 'CECActivateSource', 'tv_off': 'CECStandby'}[a]], 10)
        if 'not installed' in r: return 'Kodi owns the CEC port. Use the TV remote / Kodi for this (sudo apt install kodi-eventclients-kodi-send lets this menu do it too)'
        return 'asked Kodi to do it (CEC)'
    return cec(cmd) or 'sent'

# ---- 7. Fox hunting: RSSI of visible APs (use an external adapter on wlan1 if present)
FOX = {'starts': [], 'end': 0.0}
def fox_state():   # scanning = one scan lately; hunting = the screen keeps rescanning (a signal is being tracked)
    now = time.time(); FOX['starts'] = st = [t for t in FOX['starts'] if now - t < 20]
    if not st and now - FOX['end'] > 12: return {'on': False}
    return {'on': True, 'mode': 'hunting' if len(st) >= 2 else 'scanning'}

def fox(q):
    FOX['starts'].append(time.time())
    try: return _fox(q)
    finally: FOX['end'] = time.time()

def _fox(q):
    ifs = [i for i in re.findall(r'Interface (\w+)', sh(['iw', 'dev'])) if not i.startswith('ap')]
    i = (q.get('iface') or [''])[0] or (ifs[-1] if ifs else 'wlan0')
    if not ARG.match(i): return {'aps': []}
    aps = []
    for b in re.split(r'\nBSS ', '\n' + sh(['iw', 'dev', i, 'scan'], 25))[1:]:
        m, s, n = re.match(r'([0-9a-f:]{17})', b), re.search(r'signal: (-?[\d.]+)', b), re.search(r'SSID: (.*)', b)
        if m and s: aps.append({'bssid': m[1], 'ssid': n[1] if n else '', 'rssi': round(float(s[1]))})
    return {'iface': i, 'aps': aps}

def activity(): return {'sdr': sdr_state(), 'fox': fox_state()}   # cheap: polled by the web page every 2 s

# ---- Passive attack sensor: listens (never transmits) for ARP spoofing, port scans, SYN floods, rogue DHCP, new hosts
sens = dict(run=False, iface='', alerts=[], arp={}, scans={}, dhcp=set(), me_ips=[], last={})

def alert(level, msg, key=None, gap=60):
    now = time.time()
    if key is not None:
        if now - sens['last'].get(key, 0) < gap: return
        sens['last'][key] = now
    sens['alerts'].append({'t': time.strftime('%H:%M:%S'), 'l': level, 'm': msg}); del sens['alerts'][:-200]

def fmac(b): return ':'.join(f'{x:02x}' for x in b)

def parse_frame(f, me):
    if len(f) < 34: return
    now = time.time(); et = f[12:14]
    if et == b'\x08\x06' and len(f) >= 42:                                  # ARP
        smac, sip = fmac(f[22:28]), socket.inet_ntoa(f[28:32])
        if sip == '0.0.0.0' or smac == me: return
        old = sens['arp'].get(sip); sens['arp'][sip] = smac
        if old is None: alert('i', f'New host {sip} ({smac})', key=('new', sip), gap=600)
        elif old != smac: alert('!', f'ARP spoofing? {sip} changed {old} -> {smac}', key=('arp', sip), gap=30)
    elif et == b'\x08\x00':                                                 # IPv4
        t = 14 + (f[14] & 15) * 4; proto = f[23]; src = socket.inet_ntoa(f[26:30]); dst = socket.inet_ntoa(f[30:34])
        if src in sens['me_ips']: return
        if proto == 6 and len(f) >= t + 14 and (f[t + 13] & 0x12) == 0x02:    # TCP SYN
            sc = [x for x in sens['scans'].get(src, []) if now - x[0] < 10] + [(now, dst, int.from_bytes(f[t + 2:t + 4], 'big'))]
            sens['scans'][src] = sc
            if len({(x[1], x[2]) for x in sc}) >= 25: alert('!', f'Port scan from {src} ({len(sc)} SYNs in 10s)', key=('scan', src))
            if len(sc) >= 400: alert('!', f'SYN flood from {src}', key=('flood', src))
        elif proto == 17 and len(f) >= t + 4 and f[t:t + 4] == b'\x00\x43\x00\x44':   # DHCP server -> client
            sens['dhcp'].add(src)
            if len(sens['dhcp']) > 1: alert('!', 'Several DHCP servers (rogue?): ' + ', '.join(sorted(sens['dhcp'])), key='dhcp')

def sniff(iface):
    try:
        sk = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3)); sk.bind((iface, 0))
        sk.setsockopt(263, 1, struct.pack('iHH8s', socket.if_nametoindex(iface), 1, 0, b''))   # promiscuous
    except OSError as e:
        alert('!', f'Sensor could not start: {e}'); sens['run'] = False; return
    sk.settimeout(1); me = rd(f'/sys/class/net/{iface}/address')
    while sens['run']:
        try: f = sk.recv(2048)
        except socket.timeout: continue
        except OSError: break
        try: parse_frame(f, me)
        except Exception: pass
    sk.close()

def sensor_status():
    return {'running': sens['run'], 'iface': sens['iface'], 'hosts': len(sens['arp']), 'alerts': sens['alerts'][-40:][::-1]}

def sensor(d):
    a = d.get('action', 'status')
    if a == 'start' and not sens['run']:
        i = d.get('iface') or (re.search(r'dev (\S+)', sh(['ip', 'route', 'show', 'default'])) or [0, ''])[1]
        if not ARG.match(i or ''): return 'No network interface found (connect to a network first)'
        sens.update(run=True, iface=i, arp={}, scans={}, dhcp=set(), last={}, me_ips=sh(['hostname', '-I']).split())
        threading.Thread(target=sniff, args=(i,), daemon=True).start(); alert('i', f'Sensor started on {i}')
    elif a == 'stop': sens['run'] = False
    st = sensor_status()
    return '\n'.join([f"Sensor {'ON' if st['running'] else 'OFF'} on {st['iface'] or '-'}, hosts seen: {st['hosts']}"] +
                      [f"{x['t']} [{x['l']}] {x['m']}" for x in st['alerts']] or ['No alerts yet'])

# ---- Web page = the same UI as the device: flipdisplay renders frames, flipd relays frames and key presses
UI_URL = 'http://127.0.0.1:%s' % os.environ.get('FLIPOS_UI_PORT', 8081)

def ui_key(d):
    try:
        urllib.request.urlopen(urllib.request.Request(UI_URL + '/' + ('click' if 'x' in d else 'key'), data=json.dumps(d).encode()), timeout=5).read()
        return 'ok'
    except Exception as e: return f'UI service not running: {e}'

def power(d):
    return sh(['systemctl', 'reboot' if d.get('action') == 'reboot' else 'poweroff']) or 'ok'

POST = {'key': ui_key, 'sensor': sensor, 'hdmi': hdmi, 'sdr': sdr, 'router': router, 'tool': tool, 'scan': scan, 'desktop': desktop, 'media': media, 'power': power}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def authed(self, q):
        o = self.headers.get('Origin')
        if o and urlparse(o).netloc != self.headers.get('Host'): return False   # CSRF guard
        if self.client_address[0] in ('127.0.0.1', '::1'): return True
        return bool(TOKEN) and (self.headers.get('X-Token') == TOKEN or q.get('token', [''])[0] == TOKEN)
    def js(self, o):
        b = json.dumps(o).encode(); self.send_response(200)
        self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path.startswith(('/api/', '/sdr/')):
            if not self.authed(q): return self.send_error(403)
            if u.path == '/sdr/stream.mp3': return stream_sdr(self, q)
            if u.path == '/api/status': return self.js(status())
            if u.path == '/api/fox': return self.js(fox(q))
            if u.path == '/api/activity': return self.js(activity())
            if u.path == '/api/sensor': return self.js(sensor_status())
            if u.path == '/api/frame':
                try:
                    r = urllib.request.urlopen(UI_URL + '/frame.png?s=' + (q.get('s') or ['3'])[0], timeout=5); b = r.read()
                except Exception: return self.send_error(503)
                self.send_response(200); self.send_header('Content-Type', 'image/png'); self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Logical', r.headers.get('X-Logical', '240x160')); self.send_header('Content-Length', str(len(b)))
                self.end_headers(); return self.wfile.write(b)
            return self.send_error(404)
        p = os.path.normpath(os.path.join(UI, u.path.lstrip('/') or 'index.html'))
        if not p.startswith(UI) or not os.path.isfile(p): return self.send_error(404)
        b = open(p, 'rb').read(); self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_POST(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if not self.authed(q) or not u.path.startswith('/api/') or u.path[5:] not in POST: return self.send_error(403)
        try: d = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or '{}')
        except ValueError: return self.send_error(400)
        print('POST', u.path, flush=True)   # shows in: journalctl -u flipos-daemon
        self.js({'out': POST[u.path[5:]](d)})

if __name__ == '__main__':
    try: os.remove(CEC_FLAG)                                 # a CEC-bridge flag left over from before a restart would keep Kodi away from the adapters
    except OSError: pass
    if os.path.exists(HDMI_MODE):
        if not os.path.exists('/run/flipos-booted'):        # first start since power-on: HDMI always boots into the default (desktop), not into whatever was used last
            b = rd('/etc/flipos/hdmi.boot', 'desktop')
            if b in ('desktop', 'kodi', 'off'):
                try: open(HDMI_MODE, 'w').write(b)
                except OSError: pass
            try: open('/run/flipos-booted', 'w').close()
            except OSError: pass
        threading.Thread(target=hdmi_watch, daemon=True).start()
    print(f'flipd {VERSION} on :{PORT}', flush=True); ThreadingHTTPServer(('0.0.0.0', PORT), H).serve_forever()
