#!/usr/bin/env python3
"""flipdisplay - FlipOS main UI on an SPI LCD (ILI9486 / ST7789 / ILI9341) with XPT2046 touch and/or GPIO buttons. Thin client of flipd.
FLIPDISPLAY_SIM=1 runs without hardware (writes /tmp/flipdisplay.png; stdin: w a s d r e v q = keys, 't X Y' = tap)."""
import json, os, queue, re, sys, threading, time, urllib.request
import numpy as np
from PIL import Image, ImageDraw, ImageFont

C = dict(driver='ili9486', width=480, height=320, rotation=90, spi_bus=0, spi_dev=0, speed=16000000, dc=24, rst=25, bl=None,
         xoff=0, yoff=0, invert=None, bgr=False, buttons={}, touch=dict(bus=0, dev=1, irq=17))
try: C.update(json.load(open('/etc/flipos/display.json')))
except (OSError, ValueError): pass
SIM = bool(os.environ.get('FLIPDISPLAY_SIM'))
TOUCH = bool(C.get('touch'))
BG, FG, DIM = (0, 0, 0), (255, 130, 0), (92, 46, 0)
KB = {'abc': ['1234567890', 'qwertyuiop', 'asdfghjkl-', 'zxcvbnm._@'],
      'ABC': ['1234567890', 'QWERTYUIOP', 'ASDFGHJKL-', 'ZXCVBNM._@'],
      'sym': ['!@#$%^&*()', '[]{}<>/\\|~', '+=_-:;"\'?,', '`.,;:\'"?!%']}
BOT = [('Aa', 'shift'), ('#+=', 'sym'), ('space', ' '), ('DEL', 'del'), ('OK', 'ok')]
G1 = [0x0F, 0x1F, 0x1C, 0x0C, 0x0F, 0x08, 0x48, 0x98, 0x37, 0x0A, 0x13, 0x04, 0x11, 0x0D, 0x00]
G2 = [0x0F, 0x32, 0x2E, 0x0B, 0x0D, 0x05, 0x47, 0x75, 0x37, 0x06, 0x10, 0x03, 0x24, 0x20, 0x00]
INIT_9486 = [(0xB0, [0]), (0x11, []), ('d', .25), (0x3A, [0x55]), (0xC2, [0x44]), (0xC5, [0, 0, 0, 0]), (0xE0, G1), (0xE1, G2), (0xE2, G2),
             ('mad',), (0x11, []), ('d', .12), (0x29, []), ('d', .05)]

class LCD:
    def __init__(s):
        s.last = None; s.wide = C['driver'] == 'ili9486'
        if SIM: return
        import spidev
        from gpiozero import OutputDevice
        s.spi = spidev.SpiDev(); s.spi.open(C['spi_bus'], C['spi_dev']); s.spi.max_speed_hz = C['speed']; s.spi.mode = 0
        s.dc = OutputDevice(C['dc'])
        if C['rst'] is not None:
            r = OutputDevice(C['rst'], initial_value=True); r.off(); time.sleep(.05); r.on(); time.sleep(.15)
        if C['bl'] is not None: s.bl = OutputDevice(C['bl'], initial_value=True)
        rot = C['rotation'] // 90 % 4; bgr = 0x08 if C['bgr'] else 0
        if s.wide:  # Waveshare-style 3.5" RPi LCD: commands/params are padded to 16 bits, pixels are plain RGB565
            mad = [0x88, 0x28, 0x48, 0xE8][rot] ^ bgr
            for st in INIT_9486:
                if st[0] == 'd': time.sleep(st[1])
                elif st[0] == 'mad': s.cmd(0x36, bytes([mad]))
                else: s.cmd(st[0], bytes(st[1]))
        else:
            st7 = C['driver'] == 'st7789'
            s.cmd(0x01); time.sleep(.15); s.cmd(0x11); time.sleep(.12); s.cmd(0x3A, b'\x55')
            s.cmd(0x36, bytes([([0x00, 0x60, 0xC0, 0xA0] if st7 else [0x48, 0x28, 0x88, 0xE8])[rot] ^ bgr]))
            inv = st7 if C['invert'] is None else C['invert']
            s.cmd(0x21 if inv else 0x20); s.cmd(0x13); s.cmd(0x29)
    def cmd(s, c, data=b'', raw=False):
        s.dc.off(); s.spi.writebytes([0, c] if s.wide else [c])
        if data:
            s.dc.on()
            if s.wide and not raw: data = b''.join(b'\x00' + bytes([x]) for x in data)
            s.spi.writebytes2(data)
    def show(s, img):  # sends only the changed rectangle
        if SIM: return img.save('/tmp/flipdisplay.png')
        a = np.asarray(img.convert('RGB'), dtype=np.uint16)
        v = ((a[..., 0] & 0xF8) << 8) | ((a[..., 1] & 0xFC) << 3) | (a[..., 2] >> 3)
        if s.last is None: x0, y0, x1, y1 = 0, 0, v.shape[1] - 1, v.shape[0] - 1
        else:
            d = v != s.last
            if not d.any(): return
            ys, xs = np.where(d.any(1))[0], np.where(d.any(0))[0]; x0, x1, y0, y1 = int(xs[0]), int(xs[-1]), int(ys[0]), int(ys[-1])
        s.last = v; sub = v[y0:y1 + 1, x0:x1 + 1]; X0, X1, Y0, Y1 = C['xoff'] + x0, C['xoff'] + x1, C['yoff'] + y0, C['yoff'] + y1
        s.cmd(0x2A, bytes([X0 >> 8, X0 & 255, X1 >> 8, X1 & 255])); s.cmd(0x2B, bytes([Y0 >> 8, Y0 & 255, Y1 >> 8, Y1 & 255]))
        s.cmd(0x2C, sub.astype('>u2').tobytes(), raw=True)

class Touch(threading.Thread):  # XPT2046 on SPI CE1, pen IRQ on a GPIO; puts ('tap', (rawx, rawy)) on the queue
    def __init__(s, q):
        super().__init__(daemon=True)
        import spidev
        from gpiozero import Button
        t = C['touch']; s.q = q; s.spi = spidev.SpiDev(); s.spi.open(t.get('bus', 0), t.get('dev', 1))
        s.spi.max_speed_hz = t.get('speed', 2000000); s.spi.mode = 0; s.irq = Button(t.get('irq', 17), pull_up=True)
    def rd(s, cmd): r = s.spi.xfer2([cmd, 0, 0]); return ((r[1] << 8) | r[2]) >> 3
    def run(s):
        down = False
        while True:
            if s.irq.is_pressed:
                if not down:
                    time.sleep(.04)
                    if s.irq.is_pressed:
                        down = True; xs, ys = [], []
                        for _ in range(7): xs.append(s.rd(0xD0)); ys.append(s.rd(0x90))
                        xs.sort(); ys.sort(); s.q.put(('tap', (xs[3], ys[3])))
            else: down = False
            time.sleep(.02)

def api(p, b=None):
    try:
        r = urllib.request.Request('http://127.0.0.1:8080/api/' + p, data=json.dumps(b).encode() if b is not None else None)
        return json.load(urllib.request.urlopen(r, timeout=300))
    except Exception as e: return {'out': f'flipd error: {e}', 'aps': []}

FS = 20 if C['width'] >= 400 else 14 if C['width'] >= 240 else 11
try: F = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf', FS)
except OSError: F = ImageFont.load_default()
RH = FS + (12 if TOUCH else 3); TB = FS + 6; BB = RH; SB = 40 if TOUCH else 0; CW = F.getlength('M')

class Scr:
    def __init__(s, title, rows, k=('Back', '', '', 'Run'), sel=True, lr_rows=(), **h):
        s.title, s.rows, s.k, s.sel, s.lr_rows, s.h, s.i, s.o = title, rows, k, sel, lr_rows, h, 0, 0

class UI:
    def __init__(s):
        s.lcd = LCD(); s.q = queue.Queue(); s.st = dict(temp=0, watts=0, ip='-', host='flipos', load=0, mem=0); s.wh = []
        s.cols = int((C['width'] - 6) // CW); s.V = 8; s.modal = None; s.play = False; s.timer = None; s.stack = []
        s.cal = None; s.cal_pts = None; s.cal_t0 = time.time()
        try: s.cal = json.load(open('/etc/flipos/touch.json'))
        except (OSError, ValueError): pass
        if TOUCH and not SIM and not s.cal: s.cal_pts = []
        s.cfg = dict(up_ssid='', up_pass='', ap_ssid='FlipOS', ap_pass='', down='eth0', freq=98.0, mode='wbfm', on=False)
        try: s.cfg.update(json.load(open('/etc/flipos/ui.json')))
        except (OSError, ValueError): pass
        s.apps = [('WiFi Router', 'STA fwd', s.router), ('SDR Radio', 'listen', s.sdr), ('Network Multitool', '', s.tools),
                  ('Network Scanner', 'nmap', s.scanner), ('HDMI / Media', 'Kodi/PC', s.media), ('Fox Hunt', 'WiFi', s.fox),
                  ('Attack Sensor', 'passive', s.sensor), ('Power Meter', '', s.power), ('System', '', s.sys)]
        s.go(Scr('FlipOS', lambda: [(a[0], a[1]) for a in s.apps], k=('', '', 'Info', 'Open'),
                 run=lambda i: s.go(s.apps[i][2]()), view=lambda i: s.go(s.sys())))
    cur = property(lambda s: s.stack[-1])
    def save(s):
        try: json.dump(s.cfg, open('/etc/flipos/ui.json', 'w'))
        except OSError: pass
    def setc(s, k, v): s.cfg[k] = v; s.save()
    def go(s, sc): s.stack.append(sc); sc.h.get('enter', lambda: 0)()
    def back(s):
        if len(s.stack) > 1: s.stack.pop().h.get('leave', lambda: 0)()
    def bg(s, fn, cb): threading.Thread(target=lambda: cb(fn()), daemon=True).start()
    def wrap(s, t): return [l for x in str(t).split('\n') for l in (re.findall('.{1,%d}' % s.cols, x) or [''])]
    def out(s, title, fn, post=None):
        v = Scr(title, lambda: [(l, '') for l in v.L], k=('Back', '', '', ''), sel=False); v.L = s.wrap('Running...'); s.go(v)
        def done(r):
            v.L = s.wrap(r.get('out') or '(no output)'); v.o = 0
            if post: post(r)
        s.bg(fn, done)
    def ask(s, label, val, cb): s.modal = dict(l=label, b=list(str(val)), cb=cb, r=0, c=0, page='abc')
    def confirm(s, label, cb): s.modal = dict(l=label, yn=1, cb=cb)
    def kb_geom(s):
        W, H = C['width'], C['height']; t2 = 2 * RH + 6
        return W // 10, t2, min(48, (H - t2 - BB - 4) // 5)
    def modal_key(s, k):
        m = s.modal; b = m.get('b')
        if m.get('yn'):
            if k == 'run': s.modal = None; m['cb']()
            elif k == 'esc': s.modal = None
            return
        r, c = m['r'], m['c']
        def conv(c, r0, r1): return c // 2 if (r0 < 4 and r1 == 4) else c * 2 if (r0 == 4 and r1 < 4) else c
        if k in ('up', 'down'):
            nr = (r + (-1 if k == 'up' else 1)) % 5; m['c'] = conv(c, r, nr); m['r'] = nr
        elif k in ('left', 'right'): m['c'] = (c + (-1 if k == 'left' else 1)) % (10 if r < 4 else 5)
        elif k == 'esc': s.modal = None
        else:
            key = {'edit': 'del', 'view': 'shift', 'ok': 'ok'}.get(k) or (BOT[c][1] if r == 4 else KB[m['page']][r][c])
            if key == 'shift': m['page'] = 'ABC' if m['page'] == 'abc' else 'abc'
            elif key == 'sym': m['page'] = 'abc' if m['page'] == 'sym' else 'sym'
            elif key == 'del': b and b.pop()
            elif key == 'ok': s.modal = None; m['cb'](''.join(b))
            else:
                b.append(key)
                if m['page'] == 'ABC': m['page'] = 'abc'
    def press(s, k):
        if s.modal: return s.modal_key(k)
        c = s.cur; n = len(c.rows())
        if k in ('up', 'down'):
            d = -1 if k == 'up' else 1
            if c.sel: c.i = max(0, min(n - 1, c.i + d))
            else: c.o = max(0, min(max(0, n - s.V), c.o + d))
        elif k in ('left', 'right'): c.h.get('lr', lambda i, d: 0)(c.i, -1 if k == 'left' else 1)
        elif k == 'esc': s.back()
        elif k in c.h: c.h[k](c.i)
    # ---- touch
    def map(s, raw):
        c = s.cal
        if not c: return raw
        W, H = C['width'], C['height']
        x = 20 + (raw[c['a']] - c['a0']) / (c['a1'] - c['a0']) * (W - 40); y = 20 + (raw[c['b']] - c['b0']) / (c['b1'] - c['b0']) * (H - 40)
        return int(min(W - 1, max(0, x))), int(min(H - 1, max(0, y)))
    def finish_cal(s):
        p0, p1, p2 = s.cal_pts; a = 0 if abs(p1[0] - p0[0]) >= abs(p1[1] - p0[1]) else 1
        cal = dict(a=a, a0=p0[a], a1=p1[a], b=1 - a, b0=p0[1 - a], b1=p2[1 - a])
        if cal['a1'] == cal['a0'] or cal['b1'] == cal['b0']: s.cal_pts = []; return
        s.cal, s.cal_pts = cal, None
        try: json.dump(cal, open('/etc/flipos/touch.json', 'w'))
        except OSError: pass
    def scroll(s, d):
        c = s.cur; n = len(c.rows())
        if c.sel: c.i = max(0, min(n - 1, c.i + d * max(1, s.V - 1)))
        else: c.o = max(0, min(max(0, n - s.V), c.o + d * max(1, s.V - 1)))
    def tap(s, raw):
        if s.cal_pts is not None:
            s.cal_pts.append(raw)
            if len(s.cal_pts) == 3: s.finish_cal()
            return
        x, y = s.map(raw); W, H = C['width'], C['height']
        if s.modal: return s.modal_tap(x, y)
        c = s.cur; n = len(c.rows())
        if y >= H - BB:
            j = min(3, x * 4 // W)
            if c.k[j]: s.press(['esc', 'edit', 'view', 'run'][j])
        elif y >= TB:
            up = y < (TB + H - BB) // 2
            if n > s.V and x >= W - SB: s.scroll(-1 if up else 1)
            elif c.sel:
                i = (y - TB) // RH + c.o
                if i < n:
                    c.i = i
                    if i in c.lr_rows and x < W // 3: c.h['lr'](i, -1)
                    elif i in c.lr_rows and x > W * 2 // 3: c.h['lr'](i, 1)
                    else: s.press('run')
            else: s.scroll(-1 if up else 1)
    def modal_tap(s, x, y):
        m = s.modal; W, H = C['width'], C['height']
        if m.get('yn'): return s.modal_key('run' if x < W // 2 else 'esc')
        if y >= H - BB: return s.modal_key(['esc', 'edit', 'view', 'ok'][min(3, x * 4 // W)])
        kw, t2, kh = s.kb_geom()
        if y >= t2 and (y - t2) // kh < 5:
            r = (y - t2) // kh; ci = x // (kw if r < 4 else kw * 2)
            if ci < (10 if r < 4 else 5): m['r'], m['c'] = int(r), int(ci); s.modal_key('run')

    # ---- apps
    def router(s):
        c = s.cfg
        rows = lambda: [('Router', 'ON' if c['on'] else 'OFF'), ('Uplink SSID', c['up_ssid'] or '(current)'),
                        ('Uplink pass', '****' if c['up_pass'] else '-'), ('Downstream', 'eth0 LAN' if c['down'] == 'eth0' else 'WiFi AP'),
                        ('AP SSID', c['ap_ssid']), ('AP pass', '****' if c['ap_pass'] else '(set me)')]
        def edit(i):
            f = [None, 'up_ssid', 'up_pass', None, 'ap_ssid', 'ap_pass'][i]
            if f: s.ask(rows()[i][0], c[f], lambda v: s.setc(f, v))
        def run(i):
            if i == 0:
                act = 'stop' if c['on'] else 'start'
                s.out('Router', lambda: api('router', {'action': act, **c}), lambda r: s.setc('on', 'RESULT: ON' in r.get('out', '')))
            elif i == 3: s.setc('down', 'ap' if c['down'] == 'eth0' else 'eth0')
            else: edit(i)
        return Scr('WiFi Router', rows, k=('Back', 'Edit', '', 'Run'), run=run, edit=edit)
    def sdr(s):
        c = s.cfg; M = ['wbfm', 'fm', 'am', 'usb', 'lsb']; P = [('FM broadcast', 98, 'wbfm'), ('Airband guard', 121.5, 'am'), ('Marine ch16', 156.8, 'fm'), ('2m ham call', 146.52, 'fm')]
        def tune(now=False):
            if s.timer: s.timer.cancel()
            if s.play:
                s.timer = threading.Timer(0 if now else .5, lambda: api('sdr', {'action': 'start', 'freq': c['freq'], 'mode': c['mode']})); s.timer.start()
        def lr(i, d):
            if i == 0: s.setc('freq', round(max(.5, min(1766, c['freq'] + d * (.1 if c['mode'] == 'wbfm' else .0125))), 4)); tune()
            elif i == 1: s.setc('mode', M[(M.index(c['mode']) + d) % 5]); tune()
        def run(i):
            if i > 3: p = P[i - 4]; s.setc('freq', p[1]); s.setc('mode', p[2]); s.play = True; tune(True)
            elif s.play: s.play = False; s.bg(lambda: api('sdr', {'action': 'stop'}), lambda r: 0)
            else: s.play = True; tune(True)
        def edit(i):
            def ok(v):
                try: s.setc('freq', float(v)); tune()
                except ValueError: pass
            s.ask('Frequency MHz', c['freq'], ok)
        def leave(): s.play = False; s.bg(lambda: api('sdr', {'action': 'stop'}), lambda r: 0)
        return Scr('SDR Radio', lambda: [('Frequency', f"< {c['freq']:.3f} MHz >"), ('Mode', f"< {c['mode'].upper()} >"), ('Audio', 'PLAYING' if s.play else 'stopped'),
                   ('-- presets --', '')] + [(p[0], f'{p[1]} {p[2]}') for p in P], k=('Back', 'Freq', '', 'Play'), lr=lr, run=run, edit=edit, leave=leave, lr_rows=(0, 1))
    def tools(s):
        T = [('Ping', 'ping', 1), ('Traceroute', 'trace', 1), ('DNS lookup', 'dns', 1), ('Whois', 'whois', 1), ('Public IP', 'myip', 0),
             ('Interfaces', 'ifaces', 0), ('Routes', 'routes', 0), ('Neighbours/ARP', 'neigh', 0), ('iperf3 speed', 'speed', 1)]
        def run(i):
            t = T[i]; go = lambda a: s.out(t[0], lambda: api('tool', {'name': t[1], 'arg': a}))
            if t[2]: s.ask(t[0] + ' target', s.cfg.get('t_' + t[1], ''), lambda v: (s.setc('t_' + t[1], v), go(v)) if v else 0)
            else: go('')
        return Scr('Network Multitool', lambda: [(t[0], '>' if t[2] else '') for t in T], run=run)
    def scanner(s):
        def run(i):
            if i == 0: s.out('Hosts', lambda: api('scan', {'kind': 'hosts'}))
            elif i == 3: s.go(s.sensor())
            else: s.ask('CIDR 192.168.1.0/24' if i == 1 else 'Host to scan', '', lambda v: v and s.out('Scan', lambda: api('scan', {'kind': 'hosts' if i == 1 else 'ports', 'target': v})))
        return Scr('Network Scanner', lambda: [('Discover hosts (subnet)', ''), ('Discover (range)', '>'), ('Port + service scan', '>'), ('Passive attack sensor', '>')], run=run)
    def sensor(s):
        S = dict(d={}, on=True)
        def poll():
            while S['on']: S['d'] = api('sensor'); time.sleep(2)
        al = lambda: S['d'].get('alerts', [])
        def rows():
            d = S['d']
            return [('Sensor', 'ON' if d.get('running') else 'OFF  (Run = start)'), ('Hosts seen / alerts', f"{d.get('hosts', 0)} / {len(al())}")] + \
                   [(f"{a['t'][:5]} {a['l']} {a['m']}", '') for a in al()] or [('', '')]
        def run(i):
            if i == 0: s.bg(lambda: api('sensor', {'action': 'stop' if S['d'].get('running') else 'start'}), lambda r: 0)
            elif i >= 2 and i - 2 < len(al()): a = al()[i - 2]; s.out('Alert', lambda: {'out': f"{a['t']} [{a['l']}]\n{a['m']}"})
        return Scr('Attack Sensor', rows, k=('Back', '', '', 'Run'), run=run, enter=lambda: threading.Thread(target=poll, daemon=True).start(), leave=lambda: S.update(on=False))
    def media(s):
        A = ['plex', 'tv_on', 'tv_off', 'tv_active']; H = ['desktop', 'kodi', 'off']
        def run(i): s.out('HDMI', (lambda: api('hdmi', {'mode': H[i]})) if i < 3 else (lambda: api('media', {'action': A[i - 3]})))
        return Scr('HDMI / Media', lambda: [('On plug-in: Desktop', ''), ('On plug-in: Kodi', ''), ('HDMI output off', ''), ('Start Plex server', ''),
                   ('TV on (CEC)', ''), ('TV standby (CEC)', ''), ('Pi = active source', '')], run=run)
    def fox(s):
        L = {'aps': [], 'busy': 0}
        def scan():
            L['busy'] = 1; s.bg(lambda: api('fox'), lambda r: (L.update(aps=sorted(r.get('aps', []), key=lambda a: -a['rssi']), busy=0)))
        rows = lambda: [((a['ssid'] or a['bssid']), f"{a['rssi']}") for a in L['aps']] or [('Scanning...' if L['busy'] else 'No APs. Run=rescan', '')]
        def run(i):
            if L['busy']: return
            if L['aps']: s.go(s.hunt(L['aps'][i]))
            else: scan()
        return Scr('Fox Hunt', rows, k=('Back', 'Scan', '', 'Hunt'), run=run, edit=lambda i: scan(), enter=scan)
    def hunt(s, a):
        S = dict(r=a['rssi'], h=[], on=True)
        def loop():
            while S['on']:
                m = next((p for p in api('fox').get('aps', []) if p['bssid'] == a['bssid']), None)
                if m: S['r'] = m['rssi']; S['h'] = (S['h'] + [m['rssi']])[-40:]
                time.sleep(.5)
        threading.Thread(target=loop, daemon=True).start()
        def rows():
            r = S['r']; w = s.cols - 2; n = int(max(0, min(1, (r + 95) / 65)) * w)
            sp = ''.join('._-~=+*#'[max(0, min(7, int((v + 95) / 65 * 8)))] for v in S['h'][-w:])
            return [((a['ssid'] or a['bssid']), ''), ('Signal', f"{r} dBm {'HOT!' if r > -45 else 'warm' if r > -60 else 'cool' if r > -75 else 'cold'}"),
                    ('[' + '#' * n + ' ' * (w - n) + ']', ''), (sp, ''), ('Walk toward the strongest signal', '')]
        return Scr('Hunting', rows, k=('Back', '', '', 'Reset'), sel=False, run=lambda i: S.update(h=[]), leave=lambda: S.update(on=False))
    def power(s):
        st = lambda: s.st
        return Scr('Power Meter', lambda: [('Power (est.)', f"{st()['watts']:.2f} W"), ('SoC temp', f"{st()['temp']:.1f} C"), ('CPU load', f"{st()['load']:.2f}"),
                   ('RAM used', f"{st()['mem']}%"), (''.join('._-~=+*#'[max(0, min(7, int(v / 10 * 8)))] for v in s.wh), '')], k=('Back', '', '', ''), sel=False)
    def sys(s):
        def cal(): s.cal_pts = []; s.cal_t0 = time.time()
        def run(i):
            if i == 2: s.confirm('Reboot?', lambda: s.out('System', lambda: api('power', {'action': 'reboot'})))
            elif i == 3: s.confirm('Shut down?', lambda: s.out('System', lambda: api('power', {'action': 'poweroff'})))
            elif i == 4 and TOUCH: cal()
        return Scr('System', lambda: [('Host', s.st['host']), ('IP', s.st['ip']), ('Reboot', ''), ('Shut down', '')] + ([('Calibrate touch', '>')] if TOUCH else []), run=run)

    # ---- drawing
    def render_cal(s, d, im):
        W, H = C['width'], C['height']; i = len(s.cal_pts); x, y = [(20, 20), (W - 20, 20), (20, H - 20)][i]
        for t, yy in (('Touch calibration', H // 2 - FS * 2), (f'Tap the + ({i + 1}/3)', H // 2)): d.text(((W - F.getlength(t)) / 2, yy), t, font=F, fill=FG)
        d.line((x - 14, y, x + 14, y), fill=FG, width=3); d.line((x, y - 14, x, y + 14), fill=FG, width=3)
        return im
    def render(s):
        W, H = C['width'], C['height']; im = Image.new('RGB', (W, H), BG); d = ImageDraw.Draw(im)
        if s.cal_pts is not None: return s.render_cal(d, im)
        c = s.cur; s.V = V = (H - TB - BB) // RH; rs = c.rows(); strip = n_over = len(rs) > V and TOUCH
        RW = W - (SB if strip else 0)
        d.text((3, 2), c.title[:s.cols // 2], font=F, fill=FG)
        t = f"{s.st['watts']:.1f}W {s.st['temp']:.0f}C"; d.text((W - 3 - F.getlength(t), 2), t, font=F, fill=FG); d.line((0, TB - 1, W, TB - 1), fill=DIM)
        if c.sel: c.o = max(min(c.o, c.i), c.i - V + 1)
        for j, (l, v) in enumerate(rs[c.o:c.o + V]):
            y = TB + j * RH; hl = c.sel and j + c.o == c.i; col = BG if hl else FG; ty = y + (RH - FS) // 2 - 2
            if hl: d.rectangle((0, y, RW, y + RH - 1), fill=FG)
            else: d.line((0, y + RH - 1, RW, y + RH - 1), fill=DIM) if TOUCH else None
            d.text((3, ty), str(l)[:max(1, int((RW - 6) // CW) - len(str(v)) - 1)], font=F, fill=col)
            if v: d.text((RW - 3 - F.getlength(str(v)), ty), str(v), font=F, fill=col)
        if strip:
            d.line((RW, TB, RW, H - BB), fill=DIM)
            d.text((RW + (SB - CW) / 2, TB + 4), '▲', font=F, fill=FG); d.text((RW + (SB - CW) / 2, H - BB - FS - 8), '▼', font=F, fill=FG)
        self_bar = lambda labels: [(d.rectangle((j * W // 4, H - BB, (j + 1) * W // 4 - 1, H - 1), outline=DIM), d.text((j * W // 4 + (W // 4 - F.getlength(t)) / 2, H - BB + (BB - FS) // 2 - 2), t, font=F, fill=FG)) for j, t in enumerate(labels)]
        self_bar(c.k)
        if s.modal:
            m = s.modal
            if m.get('yn'):
                d.rectangle((0, 0, W, H), fill=BG); d.text((W // 2 - F.getlength(m['l']) / 2, H // 3), m['l'], font=F, fill=FG)
                for j, t in enumerate(('Yes  (Run)', 'No  (Esc)')):
                    d.rectangle((j * W // 2 + 8, H // 2, (j + 1) * W // 2 - 8, H // 2 + RH * 2), outline=FG, width=2)
                    d.text((j * W // 2 + (W // 2 - F.getlength(t)) / 2, H // 2 + RH - FS // 2), t, font=F, fill=FG)
            else:
                d.rectangle((0, 0, W, H), fill=BG)
                d.text((3, 2), m['l'][:s.cols - 1], font=F, fill=FG)
                d.text((3, RH + 2), '>' + ''.join(m['b'])[-(s.cols - 3):] + '_', font=F, fill=FG)
                kw, t2, kh = s.kb_geom()
                for r in range(5):
                    w = kw if r < 4 else kw * 2
                    for ci in range(10 if r < 4 else 5):
                        lab = KB[m['page']][r][ci] if r < 4 else BOT[ci][0]; sel = (r == m['r'] and ci == m['c']); x, y = ci * w, t2 + r * kh
                        d.rectangle((x, y, x + w - 2, y + kh - 2), outline=DIM, fill=FG if sel else BG)
                        d.text((x + (w - 2 - F.getlength(lab)) / 2, y + (kh - 2 - FS) / 2 - 2), lab, font=F, fill=BG if sel else FG)
                d.rectangle((0, H - BB, W, H), fill=BG); self_bar(('Cancel', 'Del', 'Shift', 'OK' if TOUCH else 'Type'))
        return im
    def loop(s):
        last = 0
        while True:
            try: k = s.q.get(timeout=.2)
            except queue.Empty: k = None
            if isinstance(k, tuple): s.tap(k[1])
            elif k: s.press(k)
            if s.cal_pts is not None and not s.cal_pts and time.time() - s.cal_t0 > 60: s.cal_pts = None   # no touch seen: give up for now
            if time.time() - last > 2:
                last = time.time(); s.bg(lambda: api('status'), s.setst)
            s.lcd.show(s.render())
    def setst(s, r):
        if 'temp' in r: s.st = r; s.wh = (s.wh + [r.get('watts', 0)])[-30:]

def main():
    ui = UI()
    if SIM:
        keys = dict(w='up', s='down', a='left', d='right', r='run', e='edit', v='view', q='esc')
        def feed():
            for line in sys.stdin:
                p = line.split()
                if len(p) == 3 and p[0] == 't': ui.q.put(('tap', (int(p[1]), int(p[2]))))
                else: [ui.q.put(keys[ch]) for ch in line.strip() if ch in keys]
        threading.Thread(target=feed, daemon=True).start()
    else:
        if TOUCH: Touch(ui.q).start()
        if C.get('buttons'):
            from gpiozero import Button
            for name, pin in C['buttons'].items():
                b = Button(pin, pull_up=True, bounce_time=.03); b.when_pressed = lambda n=name: ui.q.put(n)
                if name in ('up', 'down', 'left', 'right'): b.hold_time = .4; b.hold_repeat = True; b.when_held = lambda n=name: ui.q.put(n)
                globals().setdefault('_btns', []).append(b)
    ui.loop()

if __name__ == '__main__': main()
