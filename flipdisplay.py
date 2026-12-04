#!/usr/bin/env python3
"""flipdisplay - FlipOS main UI on an SPI LCD (ST7789 / ILI9341) + GPIO buttons. Thin client of flipd.
Set FLIPDISPLAY_SIM=1 to run without hardware (writes /tmp/flipdisplay.png, keys from stdin: w a s d r e v q)."""
import json, os, queue, re, sys, threading, time, urllib.request
import numpy as np
from PIL import Image, ImageDraw, ImageFont

C = dict(driver='st7789', width=240, height=240, rotation=0, spi_bus=0, spi_dev=0, speed=32000000, dc=25, rst=27, bl=18,
         xoff=0, yoff=0, invert=None, bgr=False,
         buttons=dict(up=5, down=6, left=16, right=24, run=26, esc=20, edit=21, view=19))
try: C.update(json.load(open('/etc/flipos/display.json')))
except (OSError, ValueError): pass
SIM = bool(os.environ.get('FLIPDISPLAY_SIM'))
BG, FG, DIM = (0, 0, 0), (255, 130, 0), (92, 46, 0)
KB = {'abc': ['1234567890', 'qwertyuiop', 'asdfghjkl-', 'zxcvbnm._@'],
      'ABC': ['1234567890', 'QWERTYUIOP', 'ASDFGHJKL-', 'ZXCVBNM._@'],
      'sym': ['!@#$%^&*()', '[]{}<>/\\|~', '+=_-:;"\'?,', '`.,;:\'"?!%']}
BOT = [('Aa', 'shift'), ('#+=', 'sym'), ('space', ' '), ('DEL', 'del'), ('OK', 'ok')]

class LCD:
    def __init__(s):
        s.last = None
        if SIM: return
        import spidev
        from gpiozero import OutputDevice
        s.spi = spidev.SpiDev(); s.spi.open(C['spi_bus'], C['spi_dev']); s.spi.max_speed_hz = C['speed']; s.spi.mode = 0
        s.dc = OutputDevice(C['dc'])
        if C['rst'] is not None:
            r = OutputDevice(C['rst'], initial_value=True); r.off(); time.sleep(.05); r.on(); time.sleep(.12)
        if C['bl'] is not None: s.bl = OutputDevice(C['bl'], initial_value=True)
        st = C['driver'] == 'st7789'
        s.cmd(0x01); time.sleep(.15); s.cmd(0x11); time.sleep(.12); s.cmd(0x3A, b'\x55')
        mad = ([0x00, 0x60, 0xC0, 0xA0] if st else [0x48, 0x28, 0x88, 0xE8])[C['rotation'] // 90 % 4]
        s.cmd(0x36, bytes([mad ^ (0x08 if C['bgr'] else 0)]))
        inv = st if C['invert'] is None else C['invert']
        s.cmd(0x21 if inv else 0x20); s.cmd(0x13); s.cmd(0x29)
    def cmd(s, c, data=b''):
        s.dc.off(); s.spi.writebytes([c])
        if data: s.dc.on(); s.spi.writebytes2(data)
    def show(s, img):
        if SIM: return img.save('/tmp/flipdisplay.png')
        a = np.asarray(img.convert('RGB'), dtype=np.uint16)
        buf = (((a[..., 0] & 0xF8) << 8) | ((a[..., 1] & 0xFC) << 3) | (a[..., 2] >> 3)).astype('>u2').tobytes()
        if buf == s.last: return
        s.last = buf; x0, y0, w, h = C['xoff'], C['yoff'], C['width'], C['height']
        s.cmd(0x2A, bytes([x0 >> 8, x0 & 255, (x0 + w - 1) >> 8, (x0 + w - 1) & 255]))
        s.cmd(0x2B, bytes([y0 >> 8, y0 & 255, (y0 + h - 1) >> 8, (y0 + h - 1) & 255]))
        s.cmd(0x2C, buf)

def api(p, b=None):
    try:
        r = urllib.request.Request('http://127.0.0.1:8080/api/' + p, data=json.dumps(b).encode() if b is not None else None)
        return json.load(urllib.request.urlopen(r, timeout=300))
    except Exception as e: return {'out': f'flipd error: {e}', 'aps': []}

FS = 14 if C['width'] >= 240 else 11
try: F = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf', FS)
except OSError: F = ImageFont.load_default()
LH, CW = FS + 3, F.getlength('M')

class Scr:
    def __init__(s, title, rows, k=('Back', '', '', 'Run'), sel=True, **h):
        s.title, s.rows, s.k, s.sel, s.h, s.i, s.o = title, rows, k, sel, h, 0, 0

class UI:
    def __init__(s):
        s.lcd = LCD(); s.q = queue.Queue(); s.st = dict(temp=0, watts=0, ip='-', host='flipos', load=0, mem=0); s.wh = []
        s.cols = int((C['width'] - 6) // CW); s.V = 8; s.modal = None; s.play = False; s.timer = None; s.stack = []
        s.cfg = dict(up_ssid='', up_pass='', ap_ssid='FlipOS', ap_pass='', down='eth0', freq=98.0, mode='wbfm', on=False)
        try: s.cfg.update(json.load(open('/etc/flipos/ui.json')))
        except (OSError, ValueError): pass
        s.apps = [('WiFi Router', 'STA fwd', s.router), ('SDR Radio', 'listen', s.sdr), ('Network Multitool', '', s.tools),
                  ('Network Scanner', 'nmap', s.scanner), ('HDMI / Media', 'Kodi/PC', s.media), ('Fox Hunt', 'WiFi', s.fox),
                  ('Power Meter', '', s.power), ('System', '', s.sys)]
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
    def modal_key(s, k):
        m = s.modal; b = m.get('b')
        if m.get('yn'):
            if k == 'run': s.modal = None; m['cb']()
            elif k == 'esc': s.modal = None
        else:  # on-screen keyboard: D-pad moves, Run types, Edit = delete, View = shift, Esc = cancel
            r, c = m['r'], m['c']
            def conv(c, r0, r1): return c // 2 if (r0 < 4 and r1 == 4) else c * 2 if (r0 == 4 and r1 < 4) else c
            if k in ('up', 'down'):
                nr = (r + (-1 if k == 'up' else 1)) % 5; m['c'] = conv(c, r, nr); m['r'] = nr
            elif k in ('left', 'right'): m['c'] = (c + (-1 if k == 'left' else 1)) % (10 if r < 4 else 5)
            elif k == 'esc': s.modal = None
            else:
                key = {'edit': 'del', 'view': 'shift'}.get(k) or (BOT[c][1] if r == 4 else KB[m['page']][r][c])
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
                s.out('Router', lambda: api('router', {'action': act, **c}),
                      lambda r: s.setc('on', 'RESULT: ON' in r.get('out', '')))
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
        return Scr('SDR Radio', lambda: [('Frequency', f"{c['freq']:.3f} MHz"), ('Mode', c['mode'].upper()), ('Audio', 'PLAYING' if s.play else 'stopped'),
                   ('-- presets --', '')] + [(p[0], f'{p[1]} {p[2]}') for p in P], k=('Back', 'Freq', '', 'Play'), lr=lr, run=run, edit=edit, leave=leave)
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
            elif i == 3: s.out('Sensor', lambda: {'out': 'Not implemented in v0.1.\nIdea: suricata / arpwatch.'})
            else: s.ask('CIDR 192.168.1.0/24' if i == 1 else 'Host to scan', '', lambda v: v and s.out('Scan', lambda: api('scan', {'kind': 'hosts' if i == 1 else 'ports', 'target': v})))
        return Scr('Network Scanner', lambda: [('Discover hosts (subnet)', ''), ('Discover (range)', '>'), ('Port + service scan', '>'), ('Passive sensor', 'n/a')], run=run)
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
        return Scr('Fox Hunt', rows, k=('Back', '', '', 'Hunt'), run=run, edit=lambda i: scan(), enter=scan)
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
        def run(i):
            if i > 1: s.confirm('Reboot?' if i == 2 else 'Shut down?', lambda: s.out('System', lambda: api('power', {'action': 'reboot' if i == 2 else 'poweroff'})))
        return Scr('System', lambda: [('Host', s.st['host']), ('IP', s.st['ip']), ('Reboot', ''), ('Shut down', '')], run=run)

    def render(s):
        W, H = C['width'], C['height']; im = Image.new('RGB', (W, H), BG); d = ImageDraw.Draw(im); c = s.cur
        top, bot = LH + 2, LH + 3; s.V = V = (H - top - bot) // LH
        d.text((3, 1), c.title[:s.cols // 2], font=F, fill=FG)
        t = f"{s.st['watts']:.1f}W {s.st['temp']:.0f}C"; d.text((W - 3 - F.getlength(t), 1), t, font=F, fill=FG); d.line((0, top - 1, W, top - 1), fill=DIM)
        if c.sel: c.o = max(min(c.o, c.i), c.i - V + 1)
        for j, (l, v) in enumerate(c.rows()[c.o:c.o + V]):
            y = top + j * LH; hl = c.sel and j + c.o == c.i; col = BG if hl else FG
            if hl: d.rectangle((0, y, W, y + LH - 1), fill=FG)
            d.text((3, y), str(l)[:max(1, s.cols - len(str(v)) - 1)], font=F, fill=col)
            if v: d.text((W - 3 - F.getlength(str(v)), y), str(v), font=F, fill=col)
        d.line((0, H - bot, W, H - bot), fill=DIM)
        for j, t in enumerate(c.k): d.text((j * W // 4 + 3, H - bot + 2), t[:int(W // 4 // CW)], font=F, fill=FG)
        if s.modal:
            m = s.modal
            if m.get('yn'):
                d.rectangle((6, top + LH, W - 6, top + LH * 5), fill=BG, outline=FG)
                d.text((10, top + LH + 2), m['l'][:s.cols - 3], font=F, fill=FG); d.text((10, top + LH * 3), 'RUN=yes  ESC=no', font=F, fill=FG)
            else:
                d.rectangle((0, 0, W, H), fill=BG)
                d.text((3, 1), m['l'][:s.cols - 1], font=F, fill=FG)
                d.text((3, LH + 1), '>' + ''.join(m['b'])[-(s.cols - 3):] + '_', font=F, fill=FG)
                kw = W // 10; t2 = 2 * LH + 6; kh = min(28, (H - t2 - LH - 6) // 5)
                for r in range(5):
                    w = kw if r < 4 else kw * 2
                    for ci in range(10 if r < 4 else 5):
                        lab = KB[m['page']][r][ci] if r < 4 else BOT[ci][0]; sel = (r == m['r'] and ci == m['c'])
                        x, y = ci * w, t2 + r * kh
                        d.rectangle((x, y, x + w - 2, y + kh - 2), outline=DIM, fill=FG if sel else BG)
                        d.text((x + (w - 2 - F.getlength(lab)) / 2, y + (kh - 2 - FS) / 2 - 1), lab, font=F, fill=BG if sel else FG)
                for j, t in enumerate(('Cancel', 'Del', 'Shift', 'Type')): d.text((j * W // 4 + 3, H - LH - 2), t[:int(W // 4 // CW)], font=F, fill=FG)
        return im
    def loop(s):
        last = 0
        while True:
            try: k = s.q.get(timeout=.2)
            except queue.Empty: k = None
            if k: s.press(k)
            if time.time() - last > 2:
                last = time.time(); s.bg(lambda: api('status'), s.setst)
            s.lcd.show(s.render())
    def setst(s, r):
        if 'temp' in r: s.st = r; s.wh = (s.wh + [r.get('watts', 0)])[-30:]

def main():
    ui = UI()
    if SIM:
        keys = dict(w='up', s='down', a='left', d='right', r='run', e='edit', v='view', q='esc')
        threading.Thread(target=lambda: [ui.q.put(keys[ch]) for line in sys.stdin for ch in line.strip() if ch in keys], daemon=True).start()
    else:
        from gpiozero import Button
        for name, pin in C['buttons'].items():
            b = Button(pin, pull_up=True, bounce_time=.03); b.when_pressed = lambda n=name: ui.q.put(n)
            if name in ('up', 'down', 'left', 'right'): b.hold_time = .4; b.hold_repeat = True; b.when_held = lambda n=name: ui.q.put(n)
            globals().setdefault('_btns', []).append(b)
    ui.loop()

if __name__ == '__main__': main()
