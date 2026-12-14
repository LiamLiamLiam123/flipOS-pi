#!/usr/bin/env python3
"""flipd - FlipOS control daemon for Raspberry Pi 5 (stdlib only). Serves ui/ + a small JSON API."""
import glob, json, math, os, queue, re, shutil, socket, struct, subprocess, threading, time, urllib.request
VERSION = '2026-12-14b'
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
UI_DIRS = [os.path.join(HERE, 'ui'), '/opt/flipos/ui', os.path.join(os.getcwd(), 'ui')]
def ui_root():   # first folder that really has index.html (survives a half-copied install or a different working folder)
    for d in UI_DIRS:
        if os.path.isfile(os.path.join(d, 'index.html')): return os.path.realpath(d)
    return None
UI = ui_root() or os.path.join(HERE, 'ui')
MIME = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.json': 'application/json',
        '.png': 'image/png', '.svg': 'image/svg+xml', '.ico': 'image/x-icon', '.txt': 'text/plain; charset=utf-8'}
NO_UI = ('<!doctype html><meta charset=utf-8><title>FlipOS</title><body style="font:14px monospace;background:#0c0c0e;color:#ccc;padding:24px">'
         '<h2 style="color:#ff8200">FlipOS daemon is running, but its web page files are missing</h2>'
         '<p>Looked for <code>index.html</code> in: %s</p><p>Fix: re-run <code>sudo ./install.sh</code> from the FlipOS folder, or '
         '<code>sudo cp -r ui /opt/flipos/</code> then <code>sudo systemctl restart flipos-daemon</code>.</p>'
         '<p>The API still works: <a style="color:#ff8200" href="/api/status%s">/api/status</a></p>')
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

# ---- 2. SDR: rtl_fm -> (Pi speakers) + (mp3 stream to any number of browsers)
sdr_info = {}   # what the SDR is tuned to while it plays (shown on the web page)
SESS = {'subs': set(), 'pi': False, 'bytes': 0, 'ff': False}   # web listeners of the current SDR session (queues of mp3 chunks)
RATE = 48000
AUDIO_CFG = '/etc/flipos/audio.device'   # auto | off | pulse | an ALSA device such as plughw:CARD=Device,DEV=0
AUDIO_LOG, SDR_LOG = '/run/flipos-audio.log', '/run/flipos-sdr.log'

def audio_cards():  # sound cards the Pi can play on (HDMI audio of each port, USB speakers/DACs, ...)
    return [dict(value=f'plughw:CARD={m[2]},DEV={m[4]}', label=f'{m[3].strip()} - {m[5].strip()}', hdmi='hdmi' in m[2].lower())
            for m in re.finditer(r'^card (\d+): (\S+) \[([^\]]*)\], device (\d+): (.*?) \[', sh(['aplay', '-l']), re.M)]

def pulse_cmd(extra=()):  # PipeWire/PulseAudio of the desktop user (Bluetooth speakers, whatever sink the user picked)
    try:
        import pwd; u = pwd.getpwnam('flip')
    except (ImportError, KeyError): return None
    d = f'/run/user/{u.pw_uid}'
    if not (os.path.exists(d + '/pulse/native') or os.path.exists(d + '/pipewire-0')): return None
    pre = ['runuser', '-u', u.pw_name, '--', 'env', f'XDG_RUNTIME_DIR={d}']
    if shutil.which('paplay'): return pre + ['paplay', '--raw', f'--rate={RATE}', '--format=s16le', '--channels=1', '--latency-msec=120']
    if shutil.which('pw-cat'): return pre + ['pw-cat', '-p', '--rate', str(RATE), '--format', 's16', '--channels', '1', '-']
    return None

def alsa_cmd(dev, buf=200000): return ['aplay', '-q', '-D', dev, '-t', 'raw', '-r', str(RATE), '-f', 'S16_LE', '-c', '1', '-B', str(buf), '-']

def audio_sink():  # command that plays raw 48 kHz mono s16 from stdin on the Pi's speakers, or None (= off / nothing found)
    w = rd(AUDIO_CFG, 'auto') or 'auto'
    if w == 'off': return None
    if w in ('pulse', 'pipewire'): return pulse_cmd()
    if w != 'auto': return alsa_cmd(w)
    c = pulse_cmd()
    if c: return c
    cards = audio_cards()
    if not cards: return alsa_cmd('default')
    usb = [x for x in cards if 'usb' in (x['label'] + x['value']).lower()]
    oth = [x for x in cards if not x['hdmi']]
    if usb or oth: return alsa_cmd((usb or oth)[0]['value'])
    for x in cards:                                   # only HDMI audio: take the port that has a screen/TV plugged in
        n = re.search(r'hdmi-?(\d)', x['value'].lower())
        if n and any(rd(q) == 'connected' for q in glob.glob(f'/sys/class/drm/card*-HDMI-A-{int(n[1]) + 1}/status')): return alsa_cmd(x['value'])
    return alsa_cmd(cards[0]['value'])

def sink_name(c):
    if not c: return 'off'
    return 'PipeWire/PulseAudio (Bluetooth or the desktop sink)' if c[0] == 'runuser' else ('ALSA ' + c[c.index('-D') + 1] if '-D' in c else c[0])

def tail(p, n=3): return ' | '.join(rd(p).splitlines()[-n:])[:300]

def kill_sdr():
    for p in sdr_procs:
        try: p.kill()
        except OSError: pass
    sdr_procs.clear(); sdr_info.clear()
    for q in list(SESS['subs']): q.put(None)      # ends the browsers' streams

def sdr_state():
    if sdr_procs and sdr_procs[0].poll() is None and sdr_info: return dict(on=True, listeners=len(SESS['subs']), mp3=SESS['bytes'], **sdr_info)   # a dead rtl_fm (no dongle) is not "in use"
    return {'on': False}

def sdr_pump(rf, sinks):   # one rtl_fm -> every output (Pi speakers and the mp3 encoder for the browsers)
    try:
        while True:
            c = os.read(rf.stdout.fileno(), 4096)
            if not c: break
            for x in sinks[:]:
                try: x.stdin.write(c); x.stdin.flush()
                except (OSError, ValueError): sinks.remove(x)
    except OSError: pass
    for x in sinks:
        try: x.stdin.close()
        except (OSError, ValueError): pass

def sdr_mp3(ff, subs):
    try:
        while True:
            c = os.read(ff.stdout.fileno(), 4096)
            if not c: break
            SESS['bytes'] += len(c)
            for q in list(subs):
                if q.qsize() > 300:               # slow browser: drop old audio instead of growing
                    try: q.get_nowait()
                    except queue.Empty: pass
                q.put(c)
    except OSError: pass
    for q in list(subs): q.put(None)

def sdr_start(f, m, pi):   # caller holds sdr_lock. Returns None, or a problem text when it did not start
    kill_sdr()
    try:
        rf = subprocess.Popen(['rtl_fm', '-f', f'{f}M', '-M', m, '-s', '170k' if m == 'wbfm' else '24k', '-r', '48k']
                              + (['-E', 'deemp'] if m == 'wbfm' else []) + ['-'], stdout=subprocess.PIPE, stderr=open(SDR_LOG, 'w'))
    except FileNotFoundError: return 'rtl_fm not installed (sudo apt install rtl-sdr)'
    try: ff = subprocess.Popen(['ffmpeg', '-loglevel', 'quiet', '-fflags', 'nobuffer', '-flags', 'low_delay', '-probesize', '32', '-analyzeduration', '0', '-f', 's16le', '-ar', str(RATE), '-ac', '1', '-i', '-', '-flush_packets', '1',
                                '-f', 'mp3', '-b:a', '64k', '-'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except FileNotFoundError: ff = None            # no ffmpeg: Pi speakers still work, the browser cannot listen
    ap, note, cmd = None, '', (audio_sink() if pi else None)
    if cmd:
        try: ap = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=open(AUDIO_LOG, 'w'))
        except (FileNotFoundError, OSError) as e: note = f'Pi speaker output failed to start: {e}'
    elif pi: note = 'no sound output found on the Pi (see Pi speakers in the web page, or: aplay -l)'
    time.sleep(.7)
    if rf.poll() is not None:                      # the dongle did not start: say why (this used to fail silently = "no sound")
        why = tail(SDR_LOG) or 'rtl_fm stopped'
        for x in (ff, ap):
            if x: x.kill()
        return 'RTL-SDR did not start: ' + why + (' - is the dongle plugged in? (lsusb | grep -i rtl)' if 'usb' in why.lower() or 'device' in why.lower() or 'found' in why.lower() else '')
    if ap and ap.poll() is not None: note = 'Pi speaker output failed: ' + (tail(AUDIO_LOG) or 'sound device busy or missing'); ap = None
    subs = SESS['subs'] = set(); SESS.update(pi=bool(ap), bytes=0, ff=bool(ff))
    sinks = [x for x in (ff, ap) if x]
    threading.Thread(target=sdr_pump, args=(rf, sinks), daemon=True).start()
    if ff: threading.Thread(target=sdr_mp3, args=(ff, subs), daemon=True).start()
    sdr_procs[:] = [rf] + [x for x in (ff, ap) if x]
    sdr_info.update(freq=f, mode=m, via='Pi speakers' if ap else 'browser')
    return note or None

def stream_sdr(h, q):   # /sdr/stream.mp3 joins the running SDR session (or, with f= and m=, starts one for the browser only)
    with sdr_lock:
        if q.get('f'):
            try: f = float(q['f'][0]); m = q.get('m', ['wbfm'])[0]
            except ValueError: return h.send_error(400)
            if not 0.5 <= f <= 1766 or m not in ('wbfm', 'fm', 'am', 'usb', 'lsb'): return h.send_error(400)
            if not (sdr_state().get('on') and sdr_info.get('freq') == f and sdr_info.get('mode') == m):
                e = sdr_start(f, m, False)
                if e and not sdr_state().get('on'): return h.send_error(503, e.replace('\n', ' ')[:150])
        if not sdr_state().get('on'): return h.send_error(409, 'SDR is not playing')
        subs, qq = SESS['subs'], queue.Queue(); subs.add(qq)
    h.send_response(200); h.send_header('Content-Type', 'audio/mpeg'); h.send_header('Cache-Control', 'no-store'); h.end_headers()
    try:
        while True:
            c = qq.get()
            if c is None: break
            h.wfile.write(c)
    except OSError: pass
    finally:
        subs.discard(qq)
        with sdr_lock:
            if SESS['subs'] is subs and not subs and not SESS['pi']: kill_sdr()   # browser-only SDR stops when the last listener leaves

def tone(hz, ms, vol=.5):  # raw s16 mono sine burst with short fades (no clicks)
    n = int(RATE * ms / 1000); fade = max(1, min(n // 4, RATE // 200)); a = 32767 * vol
    return b''.join(struct.pack('<h', int(a * min(1, i / fade, (n - i) / fade) * math.sin(2 * math.pi * hz * i / RATE))) for i in range(n))

def silence(ms): return b'\0\0' * int(RATE * ms / 1000)

def sdr_check():  # what the server side of the browser audio looks like (the page shows this when it hears nothing)
    st = sdr_state()
    return {'sdr_on': st['on'], 'ffmpeg': bool(shutil.which('ffmpeg')), 'encoder_running': SESS['ff'], 'mp3_bytes': SESS['bytes'], 'listeners': len(SESS['subs']),
            'rtl_fm': bool(shutil.which('rtl_fm')), 'rtl_log': tail(SDR_LOG), 'version': VERSION}

def audio_info():
    c = audio_sink()
    return {'device': rd(AUDIO_CFG, 'auto') or 'auto', 'using': sink_name(c), 'cards': [dict(value=x['value'], label=x['label']) for x in audio_cards()],
            'pulse': bool(pulse_cmd())}

def audio(d):  # POST: {device: auto|off|pulse|<alsa>} saves the Pi speaker choice; {test: true} plays a short two-tone on it
    if 'device' in d:
        v = str(d['device']).strip()
        if v not in ('auto', 'off', 'pulse') and not re.match(r'^[A-Za-z0-9_:=,.\-]{1,80}$', v): return 'bad device'
        try: open(AUDIO_CFG, 'w').write(v)
        except OSError as e: return f'cannot save: {e}'
    if d.get('test'):
        c = audio_sink()
        if not c: return 'Pi speakers are off or no sound output was found (aplay -l)'
        try:
            r = subprocess.run(c, input=tone(660, 250) + silence(80) + tone(880, 250) + silence(150), capture_output=True, timeout=15)
            return f'Test tone sent to {sink_name(c)}' + ('' if r.returncode == 0 else f' - FAILED: {r.stderr.decode(errors="replace").strip()[:200]}')
        except (OSError, subprocess.TimeoutExpired) as e: return f'Test failed: {e}'
    return 'Pi speakers: ' + sink_name(audio_sink())

def sdr(d):  # play the SDR on the Pi's speakers and/or the browsers that listen
    with sdr_lock:
        if d.get('action') != 'start': kill_sdr(); return 'SDR stopped'
        try: f = float(d['freq']); m = d.get('mode', 'wbfm')
        except (KeyError, ValueError): return 'bad frequency'
        if not 0.5 <= f <= 1766 or m not in ('wbfm', 'fm', 'am', 'usb', 'lsb'): return 'bad frequency/mode'
        pi = d.get('pi'); pi = (rd(AUDIO_CFG, 'auto') != 'off') if pi is None else bool(pi)
        e = sdr_start(f, m, pi)
        if e and not sdr_state().get('on'): return e
    return f'Playing {f} MHz {m}' + (f' ({e})' if e else '')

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
def cec_port(dev):  # which HDMI connector a /dev/cecN belongs to, read from sysfs (the numbering can differ from the port order)
    p = os.path.realpath(f'/sys/class/cec/{os.path.basename(dev)}/device')
    if '701400' in p or 'hdmi0' in p or 'hdmi@0' in p: return 'HDMI-A-1'
    if '706400' in p or 'hdmi1' in p: return 'HDMI-A-2'
    return 'HDMI-A-1' if dev.endswith('cec0') else 'HDMI-A-2'

def hdmi_candidates():  # (adapter, HDMI port) for every CEC adapter whose HDMI port has a screen plugged in
    out = []
    for dev in sorted(glob.glob('/dev/cec[0-9]*')):
        port = cec_port(dev)
        if any(rd(p) == 'connected' for p in glob.glob(f'/sys/class/drm/card*-{port}/status')): out.append((dev, port))
    return out

def edid_size(port):  # bytes of EDID the kernel read from the screen on this port (0 = not readable / no screen)
    for p in glob.glob(f'/sys/class/drm/card*-{port}/edid'):
        try: return len(open(p, 'rb').read())
        except OSError: pass
    return 0

def edid_cec_addr(port):  # the CEC physical address this port's screen gives the Pi (HDMI vendor block): '' = none in the EDID, so CEC cannot work there
    for p in glob.glob(f'/sys/class/drm/card*-{port}/edid'):
        try: e = open(p, 'rb').read()
        except OSError: continue
        for off in range(128, len(e), 128):
            b = e[off:off + 128]
            if len(b) < 128 or b[0] != 2 or b[2] <= 4: continue
            i = 4
            while i < b[2]:
                tag, ln = b[i] >> 5, b[i] & 31
                if tag == 3 and ln >= 5 and b[i + 1:i + 4] == bytes([3, 12, 0]): return '%d.%d.%d.%d' % (b[i + 4] >> 4, b[i + 4] & 15, b[i + 5] >> 4, b[i + 5] & 15)
                i += ln + 1
    return ''

def cmdline_cec_blocker():  # known Pi 5 kernel bug: a 'D' in a video= boot option (forced output) makes the driver skip the CEC setup, so the adapter stays f.f.f.f
    c = rd('/proc/cmdline')
    if re.search(r'video=[^ ]*D(?:,|\s|$)', c): return 'a "D" in a video= boot option can stop the kernel CEC setup (remove it: sudo flipos-hdmi-size auto, then sudo reboot)'
    return ''

def cec_dev():  # the CEC adapter of the HDMI port that has a TV/monitor connected (prefer the port whose screen gave the Pi a CEC address)
    c = hdmi_candidates()
    for dev, port in c:
        if edid_cec_addr(port): return dev
    return c[0][0] if c else None

WAKE = None
def log(*a): print('hdmi:', *a, flush=True)   # shows in: journalctl -u flipos-daemon

CEC = {'state': 'idle', 'detail': '', 'tries': 0, 'gen': 0}    # idle (Kodi not running) | waiting | ok | failed  - shown on the web page + in /api/activity
def kodi_cec_dev():  # the /dev/cecN that Kodi really has open right now (None = Kodi never connected to a CEC adapter)
    for pid in sh(['pgrep', '-x', 'kodi-gbm|kodi-wayland|kodi-x11|kodi.bin|kodi']).split():
        if not pid.isdigit(): continue
        try:
            for fd in os.listdir(f'/proc/{pid}/fd'):
                try: t = os.readlink(f'/proc/{pid}/fd/{fd}')
                except OSError: continue
                if t.startswith('/dev/cec'): return t
        except OSError: pass
    return None

KODI_LOG_GLOB = '/home/*/.kodi/temp/kodi.log'
CEC_ERR = re.compile(r'could not opening a connection to the CEC adapter|libCEC couldn.t|could not initialise libCEC', re.I)
def kodi_cec_errors(window=45):  # how many "could not open a connection to the CEC adapter" Kodi logged in the last <window> s (each Kodi CEC connection retries every ~20 s)
    import datetime
    n, now = 0, datetime.datetime.now()
    for k in glob.glob(KODI_LOG_GLOB):
        for l in rd(k).splitlines():
            if CEC_ERR.search(l):
                try: t = datetime.datetime.strptime(l[:19], '%Y-%m-%d %H:%M:%S')
                except ValueError: continue
                if 0 <= (now - t).total_seconds() < window: n += 1
    return n

def kodi_cec_log():  # what Kodi itself wrote about CEC
    for k in glob.glob(KODI_LOG_GLOB):
        l = [x.split(' ', 3)[-1][:140] for x in rd(k).splitlines() if re.search(r'cec', x, re.I)]
        if l: return ' | '.join(l[-3:])
    return ''

def cec_guard_start():
    CEC.update(kicks=0, gen=CEC['gen'] + 1); threading.Thread(target=cec_guard, args=(CEC['gen'],), daemon=True).start()

def cec_guard(gen):  # watches Kodi's CEC connection. It judges the screens' EDIDs, not cec-ctl: Kodi holds the adapter, so cec-ctl cannot ask it
    CEC.update(state='waiting', detail='waiting for Kodi to open the CEC adapter')
    t0 = time.time()
    while True:
        time.sleep(4)
        if CEC['gen'] != gen: return
        if not kodi_running(): CEC.update(state='idle', detail=''); return
        try: hid = int(rd('/run/flipos-cec-hidden', '0') or 0)
        except ValueError: hid = 0
        n, dev = kodi_cec_errors(), kodi_cec_dev()
        ports = [p for _, p in hdmi_candidates()]
        if dev and ports and not any(edid_cec_addr(p) for p in ports):     # no connected screen gives the Pi a CEC address: CEC cannot initialise anywhere
            if CEC.get('kicks', 0) < 5:                                    # first let the kernel read the EDIDs again a few times
                hdmi_redetect(); CEC['kicks'] = CEC.get('kicks', 0) + 1
                CEC.update(state='waiting', detail='no screen has given the Pi a CEC address yet; re-reading the EDID (' + str(CEC['kicks']) + ')'); continue
            what = 'no CEC address in its EDID (no HDMI vendor block)' if max([edid_size(p) for p in ports] or [0]) >= 128 else 'EDID not readable (0 bytes) - cable, HDMI switch, or the screen is off'
            b = cmdline_cec_blocker()
            if b: what += '; also ' + b
            if CEC['state'] != 'failed': log('cec: no CEC address on', ' '.join(ports), '- Kodi cannot connect there', b or '')
            CEC.update(state='failed', detail='the screen on ' + ' '.join(ports) + ' gives the Pi ' + what + ', so CEC cannot initialise: turn CEC on in the TV, try the other HDMI port - run: sudo flipos-cec test')
        elif n > 3 * hid:      # more errors than the hidden adapter(s) alone can explain (1 per ~20 s each = at most 3 per 45 s)
            why = kodi_cec_log() or 'Kodi cannot open the CEC adapter'
            if CEC['state'] != 'failed': log('KODI CANNOT OPEN THE CEC ADAPTER:', why, '| adapters:', ' '.join(glob.glob('/dev/cec*')) or 'NONE')
            CEC.update(state='failed', detail=f'Kodi cannot open the CEC adapter of the port with the screen ({n} errors in 45 s): ' + why[:120] + ' - run: sudo flipos-cec test')
        elif dev and time.time() - t0 > 25:
            CEC.update(state='ok', detail=f'Kodi has {dev} open' + (' (the unused port\'s adapter is hidden from Kodi)' if hid else ''))
        elif time.time() - t0 > 90 and not dev: CEC.update(state='failed', detail='Kodi never opened a CEC adapter - run: sudo flipos-cec test')

def kodi_running():  # only used for the CEC status pill
    if sh(['systemctl', 'is-active', 'flipos-kodi']) in ('active', 'activating', 'deactivating'): return True
    p = sh(['pgrep', '-x', 'kodi-gbm|kodi-wayland|kodi-x11|kodi.bin']).split()
    return bool(p) and p[0].isdigit()

def cec_phys(dev):  # the adapter's CEC physical address: '1.0.0.0' = fine, 'f.f.f.f' = the kernel has not got one (screen's EDID not read) -> CEC cannot work at all
    m = re.search(r'Physical Address\s*:\s*(\S+)', sh(['cec-ctl', '-d', dev], 5))
    return m[1] if m else None

def hdmi_redetect():  # ask the kernel to read the screen's EDID again (the CEC physical address is taken from it)
    for p in glob.glob('/sys/class/drm/card*-HDMI-A-*/status'):
        if rd(p) == 'connected':
            try: open(p, 'w').write('detect')
            except OSError: pass
            rd(os.path.dirname(p) + '/modes')

def cec_wait_phys(timeout=24):  # before Kodi starts: make sure the adapter has a physical address, re-detecting every ~3 s. True = valid
    t0 = time.time(); d = cec_dev()
    while d and time.time() - t0 < timeout:
        ph = cec_phys(d)
        if ph is None or ph != 'f.f.f.f': return True      # no cec-ctl installed (None) = cannot tell, carry on
        hdmi_redetect(); time.sleep(3)
    return not d or cec_phys(d) != 'f.f.f.f'

def cec_free():   # before Kodi starts nothing else may hold a CEC adapter: a second holder makes libcec fail with errno=16 (EBUSY) and Kodi never connects
    sh(['pkill', '-x', 'cec-client|cec-ctl|cec-follower|cec-compliance'])
    me = str(os.getpid())
    for pid in os.listdir('/proc'):
        if not pid.isdigit() or pid in (me, '1'): continue
        try:
            if rd(f'/proc/{pid}/comm') in ('kodi', 'kodi.bin', 'cage', 'systemd', 'systemd-logind', 'flipos-kodi-stop'): continue
            if any(os.readlink(f'/proc/{pid}/fd/{fd}').startswith('/dev/cec') for fd in os.listdir(f'/proc/{pid}/fd')):
                log('cec: pid', pid, rd(f'/proc/{pid}/comm'), 'holds a CEC adapter - ending it so Kodi can use it')
                os.kill(int(pid), 9)
        except (OSError, ValueError): pass
    time.sleep(.3)
    sh(['/usr/local/bin/flipos-cec-perm', 'release'])      # nothing holds the nodes now, so a /dev/null hide or a cec0 alias always comes off
    time.sleep(.3)

def cec(*cmds):
    if kodi_running(): return None                        # Kodi owns the adapter: a second CEC client makes Kodi's \"could not open a connection to the CEC adapter\"
    d = cec_dev()
    if len(cmds) == 1: return sh(['cec-client', '-s', '-d', '1'] + ([d] if d else []), 25, cmds[0])
    return sh(['cec-client', '-d', '1', '-t', 'p', '-o', 'FlipOS'] + ([d] if d else []), 30, '\n'.join(cmds) + '\nq\n')

def tv_wake():  # Kodi sends "standby" to the TV when it quits; wake the TV again and make the Pi the active source
    cec('on 0', 'as')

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
    wake_cancel(); CEC.update(state='idle', detail='', gen=CEC['gen'] + 1)
    for u in ('flipos-kodi', 'lightdm'): sh(['systemctl', 'stop', u], 40)            # 1. switch everything off first
    for _ in range(30):                                                              # 2. wait until both are really down
        if all(act(u) not in ('active', 'activating', 'deactivating') for u in ('flipos-kodi', 'lightdm')): break
        time.sleep(.5)
    time.sleep(HDMI_SETTLE)                                                          # let the display settle
    if not want: return True
    if want == 'lightdm': sh(['plymouth', 'quit'])                                   # at boot a still-running splash screen can hold the display: let go of it
    if want == 'flipos-kodi':                                                        # wake the TV + select this input BEFORE Kodi starts; from then on only Kodi talks CEC
        cec_free()
        if cec_wait_phys(): tv_wake()
        else: log('cec: the adapter has no physical address (f.f.f.f):', cmdline_cec_blocker() or 'the screen gives the Pi no CEC address - see: sudo flipos-cec test')
    for attempt in range(2):                                                         # 3. start the one you picked, and check it came up
        sh(['systemctl', 'reset-failed', want])
        sh(['systemctl', 'start', want], 40)
        t0 = time.time()
        while time.time() - t0 < WAIT_UP[want]:                                      # a slow start is waited for, not killed and restarted
            time.sleep(.5); st = act(want)
            if st == 'active' and hdmi_up(want):
                log(f'{want} is up after {int(time.time() - t0)} s')
                if want == 'flipos-kodi': cec_guard_start()
                if want == 'lightdm': wake_later(2)                                # desktop: wake the TV afterwards. With Kodi it is done BEFORE Kodi starts (below)
                if want == 'lightdm': set_fix_window()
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

def media(d):
    a = d.get('action')
    if a == 'kodi': return hdmi({'mode': 'kodi'})
    if a == 'plex': return sh(['systemctl', 'start', 'plexmediaserver']) or 'Plex server up: port 32400 /web'
    if a == 'stop': sh(['systemctl', 'stop', 'plexmediaserver']); return hdmi({'mode': 'off'})
    cmd = {'tv_on': 'on 0', 'tv_off': 'standby 0', 'tv_active': 'as'}.get(a)
    if not cmd: return 'bad request'
    if kodi_running(): return 'Kodi is on HDMI and controls the TV itself over CEC (use the TV remote). Switch HDMI to Desktop or Off to use these buttons.'
    return cec(cmd) or 'sent'

# ---- 7. Fox hunting: RSSI of visible APs (use an external adapter on wlan1 if present)
FOX = {'starts': [], 'end': 0.0}
def fox_state():   # scanning = one scan lately; hunting = the screen keeps rescanning (a signal is being tracked)
    now = time.time(); FOX['starts'] = st = [t for t in FOX['starts'] if now - t < 20]
    if not st and now - FOX['end'] > 12: return {'on': False}
    r = {'on': True, 'mode': 'hunting' if len(st) >= 2 else 'scanning'}
    if now - FOX.get('at', 0) < 8: r.update(rssi=FOX['rssi'], ssid=FOX.get('ssid', ''))      # signal of the AP being hunted (the web page beeps from this)
    return r

def fox(q):
    FOX['starts'].append(time.time())
    try:
        r = _fox(q); b = (q.get('bssid') or [''])[0].lower()
        m = next((x for x in r.get('aps', []) if x['bssid'] == b), None) if b else None
        if m: FOX.update(rssi=m['rssi'], ssid=m['ssid'], bssid=b, at=time.time())
        return r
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

def fox_beeper():  # geiger-style beeps on the Pi's speakers while a fox hunt tracks an AP: closer = higher and faster
    proc = None
    def stop():
        nonlocal proc
        if proc:
            try: proc.stdin.close(); proc.wait(2)
            except Exception:
                try: proc.kill()
                except OSError: pass
        proc = None
    while True:
        try:
            live = time.time() - FOX.get('at', 0) < 6 and not sdr_state().get('on')       # the sound card is shared: the SDR has priority
            if not live: stop(); time.sleep(.3); continue
            if proc is None:
                c = audio_sink()
                if not c: time.sleep(2); continue
                if c[0] == 'aplay': c = alsa_cmd(c[c.index('-D') + 1], 60000)
                proc = subprocess.Popen(c, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=open(AUDIO_LOG, 'w'))
                time.sleep(.3)
            if proc.poll() is not None: proc = None; time.sleep(2); continue
            r = max(0.0, min(1.0, (FOX['rssi'] + 95) / 65.0)); gap = max(80, 1200 - 1120 * r) / 1000.0; t0 = time.time()
            proc.stdin.write(tone(int(500 + 1000 * r) // 50 * 50, 70) + silence(gap * 1000 - 70)); proc.stdin.flush()
            time.sleep(max(0, gap - 0.12 - (time.time() - t0)))                              # stay about real time even if the sound card takes data faster
        except Exception as e:
            log('fox beeper:', repr(e)); stop(); time.sleep(2)

def activity(): return {'sdr': sdr_state(), 'fox': fox_state(), 'cec': {k: CEC[k] for k in ('state', 'detail')}}   # cheap: polled by the web page every 2 s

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

POST = {'key': ui_key, 'sensor': sensor, 'hdmi': hdmi, 'sdr': sdr, 'router': router, 'tool': tool, 'scan': scan, 'desktop': desktop, 'media': media, 'power': power, 'audio': audio}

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
            if u.path == '/api/audio': return self.js(audio_info())
            if u.path == '/api/sdrcheck': return self.js(sdr_check())
            if u.path == '/api/sensor': return self.js(sensor_status())
            if u.path == '/api/frame':
                try:
                    r = urllib.request.urlopen(UI_URL + '/frame.png?s=' + (q.get('s') or ['3'])[0], timeout=5); b = r.read()
                except Exception: return self.send_error(503)
                self.send_response(200); self.send_header('Content-Type', 'image/png'); self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Logical', r.headers.get('X-Logical', '240x160')); self.send_header('Content-Length', str(len(b)))
                self.end_headers(); return self.wfile.write(b)
            return self.send_error(404)
        if self.command == 'HEAD' and u.path.startswith('/sdr/'): self.send_response(200); self.send_header('Content-Type', 'audio/mpeg'); return self.end_headers()
        if u.path == '/favicon.ico': self.send_response(204); self.send_header('Content-Length', '0'); return self.end_headers()
        if u.path == '/healthz': return self.js({'ok': True, 'version': VERSION})
        root = ui_root()                                   # looked up on every request: copying the ui folder in later needs no restart
        if not root:
            b = (NO_UI % (', '.join(UI_DIRS), ('?token=' + (q.get('token') or [''])[0]) if q.get('token') else '')).encode()
            print('web: no index.html in', UI_DIRS, flush=True)
            self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(b))); self.end_headers(); return self.wfile.write(b)
        rel = u.path.lstrip('/')
        if rel in ('', 'index', 'index.htm'): rel = 'index.html'                      # "/" and "/index" both open the page
        p = os.path.realpath(os.path.join(root, rel))
        if os.path.isdir(p): p = os.path.join(p, 'index.html')
        if not (p == root or p.startswith(root + os.sep)) or not os.path.isfile(p):
            print('web: 404 for', u.path, '(page folder:', root + ')', flush=True)   # shows in: journalctl -u flipos-daemon
            return self.send_error(404, 'FlipOS page file not found: ' + u.path)
        b = open(p, 'rb').read(); self.send_response(200); self.send_header('Content-Type', MIME.get(os.path.splitext(p)[1].lower(), 'application/octet-stream'))
        self.send_header('Cache-Control', 'no-store'); self.send_header('Content-Length', str(len(b))); self.end_headers()
        if self.command != 'HEAD': self.wfile.write(b)
    do_HEAD = do_GET
    def do_POST(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if not self.authed(q) or not u.path.startswith('/api/') or u.path[5:] not in POST: return self.send_error(403)
        try: d = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or '{}')
        except ValueError: return self.send_error(400)
        print('POST', u.path, flush=True)   # shows in: journalctl -u flipos-daemon
        self.js({'out': POST[u.path[5:]](d)})

if __name__ == '__main__':
    if os.path.exists(HDMI_MODE):
        if not os.path.exists('/run/flipos-booted'):        # first start since power-on: HDMI always boots into the default (desktop), not into whatever was used last
            b = rd('/etc/flipos/hdmi.boot', 'desktop')
            if b in ('desktop', 'kodi', 'off'):
                try: open(HDMI_MODE, 'w').write(b)
                except OSError: pass
            try: open('/run/flipos-booted', 'w').close()
            except OSError: pass
        threading.Thread(target=hdmi_watch, daemon=True).start()
    threading.Thread(target=fox_beeper, daemon=True).start()
    print(f'flipd {VERSION} on :{PORT}  page folder: {ui_root() or "MISSING"}', flush=True)
    try: srv = ThreadingHTTPServer(('0.0.0.0', PORT), H)
    except OSError as e:
        # most common cause: Kodi's own web server (Settings > Services > Control) or another program already uses port 8080
        print(f'flipd: cannot listen on :{PORT} ({e}). Who has it: sudo ss -ltnp | grep :{PORT}', flush=True); raise SystemExit(1)
    srv.serve_forever()
