#!/usr/bin/env python3
"""flipdisplay - FlipOS main UI on an SPI LCD (ILI9486 / ST7789 / ILI9341) with XPT2046 touch and/or GPIO buttons. Thin client of flipd.
FLIPDISPLAY_SIM=1 runs without hardware (writes /tmp/flipdisplay.png; stdin: w a s d r e v q = keys, 't X Y' = tap)."""
import glob, io, json, os, queue, re, sys, threading, time, urllib.request
VERSION = '2026-12-13f'
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import numpy as np
from PIL import Image, ImageDraw, ImageFont

C = dict(driver='ili9486', width=480, height=320, rotation=90, spi_bus=0, spi_dev=0, speed=16000000, dc=24, rst=25, bl=None,
         xoff=0, yoff=0, invert=None, bgr=False, buttons={}, touch=dict(bus=0, dev=1, irq=17), ui_port=8081, font_file=None, font_size=None, fb='auto', usb_keyboard=False)
try: C.update(json.load(open('/etc/flipos/display.json')))
except (OSError, ValueError): pass
SIM = bool(os.environ.get('FLIPDISPLAY_SIM'))
TOUCH = bool(C.get('touch'))
# Flipper One look: orange backlight, black pixels, mid shade for secondary text
O, K, M = (255, 130, 0), (0, 0, 0), (140, 70, 0)
KB = {'abc': ['1234567890', 'qwertyuiop', 'asdfghjkl-', 'zxcvbnm._@'],
      'ABC': ['1234567890', 'QWERTYUIOP', 'ASDFGHJKL-', 'ZXCVBNM._@'],
      'sym': ['!@#$%^&*()', '[]{}<>/\\|~', '+=_-:;"\'?,', '`.,;:\'"?!%']}
BOT = [('Aa', 'shift'), ('#+=', 'sym'), ('space', ' '), ('DEL', 'del'), ('OK', 'ok')]
G1 = [0x0F, 0x1F, 0x1C, 0x0C, 0x0F, 0x08, 0x48, 0x98, 0x37, 0x0A, 0x13, 0x04, 0x11, 0x0D, 0x00]
G2 = [0x0F, 0x32, 0x2E, 0x0B, 0x0D, 0x05, 0x47, 0x75, 0x37, 0x06, 0x10, 0x03, 0x24, 0x20, 0x00]
INIT_9486 = [(0xB0, [0]), (0x11, []), ('d', .25), (0x3A, [0x55]), (0xC2, [0x44]), (0xC5, [0, 0, 0, 0]), (0xE0, G1), (0xE1, G2), (0xE2, G2),
             ('mad',), (0x11, []), ('d', .12), (0x29, []), ('d', .05)]
W, H = C['width'], C['height']
S = 2 if W >= 400 else 1                 # pixel-perfect: the UI is drawn small and scaled up by whole pixels
LW, LH = W // S, H // S                  # logical screen (240x160 on the 3.5" panel)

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

def find_fb():  # a framebuffer made by a kernel SPI panel driver (fbtft / goodtft LCD-show / waveshare overlay)
    for p in sorted(glob.glob('/sys/class/graphics/fb[0-9]*')):
        try: n = open(p + '/name').read().strip().lower()
        except OSError: continue
        if any(t in n for t in ('ili', 'st77', 'tft', 'spi', 'waveshare', 'piscreen', 'hx83', 'ssd', 'mipi')): return '/dev/' + os.path.basename(p)
    return None

class FbLCD:  # draws into /dev/fbN; the kernel driver does all the panel-specific setup
    def __init__(s, path, geom=None):
        s.last = None; s.f = open(path, 'r+b', buffering=0)
        if geom: s.vw, s.vh, s.bpp = geom
        else:
            b = '/sys/class/graphics/' + os.path.basename(path)
            s.vw, s.vh = [int(x) for x in open(b + '/virtual_size').read().strip().split(',')]; s.bpp = int(open(b + '/bits_per_pixel').read())
        print(f'using framebuffer {path} {s.vw}x{s.vh} {s.bpp}bpp', flush=True)
    def show(s, img):
        if img.size != (s.vw, s.vh): img = img.resize((s.vw, s.vh), Image.NEAREST)
        a = np.asarray(img.convert('RGB'), dtype=np.uint16)
        if s.bpp == 16: buf = (((a[..., 0] & 0xF8) << 8) | ((a[..., 1] & 0xFC) << 3) | (a[..., 2] >> 3)).astype('<u2').tobytes()
        else: buf = np.dstack([a[..., 2], a[..., 1], a[..., 0], np.full(a.shape[:2], 255, np.uint16)]).astype(np.uint8).tobytes()
        if buf == s.last: return
        s.last = buf; s.f.seek(0); s.f.write(buf)

def unbind_console(root='/sys/class/vtconsole'):  # frees every framebuffer from the text console (login shell, boot text, cursor); HDMI shows the desktop/Kodi instead
    if os.path.exists('/etc/flipos/keep-console'): return
    for p in sorted(glob.glob(root + '/vtcon*')):
        try:
            if 'frame buffer' in open(p + '/name').read(): open(p + '/bind', 'w').write('0')
        except OSError: pass

def make_lcd():
    fb = C.get('fb', 'auto')
    if not SIM and fb != 'off':
        path = None if fb == 'auto' else fb
        if fb == 'auto':
            for _ in range(60):          # at boot the kernel screen driver can take a few seconds to appear
                path = find_fb()
                if path: break
                time.sleep(.5)
        if path:
            unbind_console()
            try:
                try: open('/sys/class/graphics/fbcon/cursor_blink', 'w').write('0')     # no blinking console cursor over the UI
                except OSError: pass
                return FbLCD(path)
            except Exception as e: print('framebuffer unusable, using raw SPI:', e, flush=True)
    return LCD()

class NullLCD:
    def show(s, img): pass

class EvTouch(threading.Thread):  # touch through the kernel ads7846 input device (when a kernel overlay owns the panel)
    def __init__(s, q):
        super().__init__(daemon=True)
        import evdev
        s.e = evdev.ecodes; s.q = q; s.dev = None
        for p in evdev.list_devices():
            d = evdev.InputDevice(p)
            if 'ads7846' in d.name.lower() or 'touch' in d.name.lower(): s.dev = d; break
        if not s.dev: raise OSError('no touch input device')
    def run(s):
        e = s.e; x = y = None; pending = False
        for ev in s.dev.read_loop():
            if ev.type == e.EV_ABS and ev.code == e.ABS_X: x = ev.value
            elif ev.type == e.EV_ABS and ev.code == e.ABS_Y: y = ev.value
            elif ev.type == e.EV_KEY and ev.code == e.BTN_TOUCH: pending = ev.value == 1
            elif ev.type == e.EV_SYN and pending and x is not None and y is not None: pending = False; s.q.put(('tap', (x, y)))

class EvKeys(threading.Thread):  # (ignored while a desktop/Kodi is showing on HDMI - the keyboard belongs to that) any USB keyboard controls the UI: arrows, Enter, Esc, Backspace, Home, Tab = power menu, typing in prompts
    def __init__(s, q, ui):
        super().__init__(daemon=True)
        import evdev
        s.q = q; s.ui = ui; s.ev = evdev; e = evdev.ecodes; s.seen = set()
        s.sp = {e.KEY_UP: 'up', e.KEY_DOWN: 'down', e.KEY_LEFT: 'left', e.KEY_RIGHT: 'right', e.KEY_ENTER: 'enter', e.KEY_KPENTER: 'enter',
                e.KEY_ESC: 'esc', e.KEY_BACKSPACE: 'backspace', e.KEY_HOME: 'home', e.KEY_TAB: 'power'}
        s.ch = {getattr(e, 'KEY_' + c.upper()): (c, c.upper()) for c in 'abcdefghijklmnopqrstuvwxyz'}
        for d, sh in zip('1234567890', '!@#$%^&*()'): s.ch[getattr(e, 'KEY_' + d)] = (d, sh)
        for n, p in dict(MINUS='-_', EQUAL='=+', DOT='.>', COMMA=',<', SLASH='/?', SEMICOLON=';:', APOSTROPHE='\'"', SPACE='  ', LEFTBRACE='[{', RIGHTBRACE=']}', BACKSLASH='\\|', GRAVE='`~').items(): s.ch[getattr(e, 'KEY_' + n)] = (p[0], p[1])
    def watch(s, dev):
        e = s.ev.ecodes; shift = False
        try:
            for ev in dev.read_loop():
                if ev.type != e.EV_KEY: continue
                if ev.code in (e.KEY_LEFTSHIFT, e.KEY_RIGHTSHIFT): shift = ev.value > 0; continue
                if ev.value == 0 or s.ui.hdmi_active: continue
                if ev.code in s.sp: s.q.put(s.sp[ev.code])
                elif ev.code in s.ch: s.q.put(('text', s.ch[ev.code][1 if shift else 0]))
        except OSError: pass
        s.seen.discard(dev.path)
    def run(s):
        e = s.ev.ecodes
        while True:
            for p in s.ev.list_devices():
                if p in s.seen: continue
                try:
                    d = s.ev.InputDevice(p)
                    if e.KEY_A in d.capabilities().get(e.EV_KEY, []): s.seen.add(p); threading.Thread(target=s.watch, args=(d,), daemon=True).start()
                except OSError: pass
            time.sleep(5)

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

FS = C.get('font_size') or (10 if S == 2 else 12)
try: F = ImageFont.truetype(C.get('font_file') or '/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf', FS)
except OSError: F = ImageFont.load_default()
RH = FS + (6 if TOUCH else 3); TB = FS + 4; BB = FS + 6; SB = 10 if TOUCH else 0; CW = F.getlength('M')
SLOTS = ['esc', 'view', 'power', 'edit', 'run']      # Flipper One soft keys, left to right
LBL = {'esc': 0, 'view': 2, 'edit': 1, 'run': 3}     # index of each key's label in Scr.k = (esc, edit, view, run)

def icon(d, n, x, y, c):  # 11x11 pixel icons
    if n == 'dash': d.arc((x, y + 1, x + 10, y + 11), 180, 360, fill=c); d.line((x + 5, y + 7, x + 8, y + 3), fill=c); d.line((x, y + 9, x + 10, y + 9), fill=c)
    elif n == 'router': d.rectangle((x, y + 6, x + 10, y + 10), outline=c); d.point((x + 2, y + 8), c); d.point((x + 4, y + 8), c); d.line((x + 2, y + 6, x + 2, y + 1), fill=c); d.line((x + 8, y + 6, x + 8, y + 1), fill=c)
    elif n == 'sdr': d.line([(x, y + 5), (x + 2, y + 1), (x + 4, y + 9), (x + 6, y + 1), (x + 8, y + 9), (x + 10, y + 5)], fill=c)
    elif n == 'tools': d.line((x + 1, y + 2, x + 4, y + 5), fill=c); d.line((x + 4, y + 5, x + 1, y + 8), fill=c); d.line((x + 6, y + 9, x + 10, y + 9), fill=c)
    elif n == 'scan': d.ellipse((x, y, x + 7, y + 7), outline=c); d.line((x + 6, y + 6, x + 10, y + 10), fill=c)
    elif n == 'hdmi': d.rectangle((x, y + 1, x + 10, y + 8), outline=c); d.line((x + 3, y + 10, x + 7, y + 10), fill=c)
    elif n == 'fox': d.polygon([(x, y), (x + 3, y + 4), (x + 7, y + 4), (x + 10, y), (x + 10, y + 6), (x + 5, y + 10), (x, y + 6)], outline=c)
    elif n == 'shield': d.polygon([(x, y + 1), (x + 5, y), (x + 10, y + 1), (x + 10, y + 6), (x + 5, y + 10), (x, y + 6)], outline=c)
    elif n == 'power': d.arc((x + 1, y + 2, x + 9, y + 10), -60, 240, fill=c); d.line((x + 5, y, x + 5, y + 5), fill=c)
    elif n == 'gear':
        d.ellipse((x + 2, y + 2, x + 8, y + 8), outline=c)
        for dx, dy in ((5, 0), (5, 10), (0, 5), (10, 5)): d.point((x + dx, y + dy), c)

class Scr:
    def __init__(s, title, rows, k=('Back', '', '', 'Run'), sel=True, lr_rows=(), icons=None, **h):
        s.title, s.rows, s.k, s.sel, s.lr_rows, s.icons, s.h, s.i, s.o = title, rows, k, sel, lr_rows, icons, h, 0, 0

class UI:
    def __init__(s):
        try: s.lcd = make_lcd()
        except Exception as e: print('LCD init failed, web UI only:', e); s.lcd = NullLCD()
        s.q = queue.Queue(); s.st = dict(temp=0, watts=0, ip='-', host='flipos', load=0, mem=0, disk=0, up=0); s.wh = []
        s.cols = int((LW - 6) // CW); s.V = 8; s.modal = None; s.play = False; s.timer = None; s.stack = []; s.frame = None; s.sleeping = False; s.hdmi_active = False
        s.cal = None; s.cal_pts = None; s.cal_t0 = time.time()
        try: s.cal = json.load(open('/etc/flipos/touch.json'))
        except (OSError, ValueError): pass
        try: os.remove('/etc/flipos/touch.skipped')    # older versions made skipping permanent, which left touch uncalibrated
        except OSError: pass
        if TOUCH and not SIM and not s.cal: s.cal_pts = []
        s.cfg = dict(up_ssid='', up_pass='', ap_ssid='FlipOS', ap_pass='', down='eth0', freq=98.0, mode='wbfm', on=False)
        try: s.cfg.update(json.load(open('/etc/flipos/ui.json')))
        except (OSError, ValueError): pass
        s.apps = [('Dashboard', '', s.dash, 'dash'), ('WiFi Router', 'STA fwd', s.router, 'router'), ('SDR Radio', 'listen', s.sdr, 'sdr'),
                  ('Network Multitool', '', s.tools, 'tools'), ('Network Scanner', 'nmap', s.scanner, 'scan'), ('HDMI / Media', 'Kodi/PC', s.media, 'hdmi'),
                  ('Fox Hunt', 'WiFi', s.fox, 'fox'), ('Attack Sensor', 'passive', s.sensor, 'shield'), ('Power Meter', '', s.power, 'power'), ('System', '', s.sys, 'gear')]
        s.go(Scr('FlipOS', lambda: [(a[0], a[1]) for a in s.apps], k=('', '', 'Info', 'Open'), icons=[a[3] for a in s.apps],
                 run=lambda i: s.go(s.apps[i][2]()), view=lambda i: s.go(s.sys())))
    cur = property(lambda s: s.stack[-1])
    def save(s):
        try: json.dump(s.cfg, open('/etc/flipos/ui.json', 'w'))
        except OSError: pass
    def setc(s, k, v): s.cfg[k] = v; s.save()
    def go(s, sc): s.stack.append(sc); sc.h.get('enter', lambda: 0)()
    def back(s):
        if len(s.stack) > 1: s.stack.pop().h.get('leave', lambda: 0)()
    def home(s):
        while len(s.stack) > 1: s.back()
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
        t2 = 2 * RH + 2
        return LW // 10, t2, min(30, (LH - t2 - BB - 2) // 5)
    def modal_key(s, k):
        m = s.modal; b = m.get('b')
        if m.get('yn'):
            if k in ('run', 'ok'): s.modal = None; m['cb']()
            elif k == 'esc': s.modal = None
            return
        r, c = m['r'], m['c']
        def conv(c, r0, r1): return c // 2 if (r0 < 4 and r1 == 4) else c * 2 if (r0 == 4 and r1 < 4) else c
        if k in ('up', 'down'):
            nr = (r + (-1 if k == 'up' else 1)) % 5; m['c'] = conv(c, r, nr); m['r'] = nr
        elif k in ('left', 'right'): m['c'] = (c + (-1 if k == 'left' else 1)) % (10 if r < 4 else 5)
        elif k == 'esc': s.modal = None
        else:
            key = {'edit': 'del', 'view': 'shift', 'ok': 'ok', 'power': 'sym'}.get(k) or (BOT[c][1] if r == 4 else KB[m['page']][r][c])
            if key == 'shift': m['page'] = 'ABC' if m['page'] == 'abc' else 'abc'
            elif key == 'sym': m['page'] = 'abc' if m['page'] == 'sym' else 'sym'
            elif key == 'del': b and b.pop()
            elif key == 'ok': s.modal = None; m['cb'](''.join(b))
            else:
                b.append(key)
                if m['page'] == 'ABC': m['page'] = 'abc'
    def press(s, k):
        if s.cal_pts is not None: return s.skip_cal()
        if s.sleeping: s.sleeping = False; return
        if k == 'home': s.modal = None; s.home(); return
        if k == 'enter': k = 'ok' if (s.modal and 'b' in s.modal) else 'run'
        if k == 'backspace': k = 'edit' if (s.modal and 'b' in s.modal) else 'esc'
        if s.modal: return s.modal_key(k)
        if k == 'power':
            if s.cur.title != 'Power': s.go(s.powermenu())
            return
        c = s.cur; n = len(c.rows())
        if k in ('up', 'down'):
            d = -1 if k == 'up' else 1
            if c.sel: c.i = max(0, min(n - 1, c.i + d))
            else: c.o = max(0, min(max(0, n - s.V), c.o + d))
        elif k in ('left', 'right'): c.h.get('lr', lambda i, d: 0)(c.i, -1 if k == 'left' else 1)
        elif k == 'esc': s.back()
        elif k in c.h: c.h[k](c.i)
    def text(s, ch):  # typed on a real keyboard (web page)
        if s.cal_pts is not None: return s.skip_cal()
        if s.sleeping: s.sleeping = False; return
        m = s.modal
        if m and 'b' in m: m['b'].append(ch)
        elif not m:
            k = {'e': 'edit', 'v': 'view', 'r': 'run'}.get(ch.lower())
            if k: s.press(k)
    # ---- touch (physical panel -> logical coordinates)
    def map(s, raw):
        c = s.cal
        if not c: return int(min(W - 1, max(0, raw[0] * W / 4095))), int(min(H - 1, max(0, raw[1] * H / 4095)))   # rough default until calibrated
        x = 20 + (raw[c['a']] - c['a0']) / (c['a1'] - c['a0']) * (W - 40); y = 20 + (raw[c['b']] - c['b0']) / (c['b1'] - c['b0']) * (H - 40)
        return int(min(W - 1, max(0, x))), int(min(H - 1, max(0, y)))
    def finish_cal(s):
        p0, p1, p2 = s.cal_pts; a = 0 if abs(p1[0] - p0[0]) >= abs(p1[1] - p0[1]) else 1
        cal = dict(a=a, a0=p0[a], a1=p1[a], b=1 - a, b0=p0[1 - a], b1=p2[1 - a])
        if cal['a1'] == cal['a0'] or cal['b1'] == cal['b0']: s.cal_pts = []; return
        s.cal, s.cal_pts = cal, None
        try: json.dump(cal, open('/etc/flipos/touch.json', 'w'))
        except OSError: pass
    def skip_cal(s):  # leaves calibration for this session only; it asks again next start until it is done
        s.cal_pts = None
    def step(s, d):  # one row up/down (viewers scroll 3 lines)
        c = s.cur; n = len(c.rows())
        if c.sel: c.i = max(0, min(n - 1, c.i + d))
        else: c.o = max(0, min(max(0, n - s.V), c.o + 3 * d))
    def scroll(s, d):
        c = s.cur; n = len(c.rows())
        if c.sel: c.i = max(0, min(n - 1, c.i + d * max(1, s.V - 1)))
        else: c.o = max(0, min(max(0, n - s.V), c.o + d * max(1, s.V - 1)))
    def tap(s, raw):
        if s.cal_pts is not None:
            s.cal_pts.append(raw)
            if len(s.cal_pts) == 3: s.finish_cal()
            return
        x, y = s.map(raw); print(f'tap raw={raw} -> screen=({x},{y})', flush=True); s.tap_xy(x // S, y // S)
    def tap_xy(s, x, y):  # logical coordinates
        if s.cal_pts is not None: return s.skip_cal()
        if s.sleeping: s.sleeping = False; return
        if s.modal: return s.modal_tap(x, y)
        c = s.cur; n = len(c.rows())
        if y < TB:
            if x > LW - 16: s.press('power')
            elif x < LW // 2: s.home()
        elif y >= LH - BB:
            name = SLOTS[min(4, x * 5 // LW)]
            if name == 'power' or c.k[LBL[name]]: s.press(name)
        else:  # ESP32 Marauder style: top third = up, middle third = select, bottom third = down
            zone = (y - TB) * 3 // max(1, LH - BB - TB)
            if zone == 0: s.step(-1)
            elif zone == 2: s.step(1)
            elif c.sel and c.i < n:
                if c.i in c.lr_rows and x < LW // 3: c.h['lr'](c.i, -1)      # freq / mode rows: left third = lower, right third = higher
                elif c.i in c.lr_rows and x > LW * 2 // 3: c.h['lr'](c.i, 1)
                else: s.press('run')
    def modal_tap(s, x, y):
        m = s.modal
        if m.get('yn'): return s.modal_key('run' if x < LW // 2 else 'esc')
        if y >= LH - BB: return s.modal_key(['esc', 'view', 'power', 'edit', 'ok'][min(4, x * 5 // LW)])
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
                m = next((p for p in api('fox?bssid=' + a['bssid']).get('aps', []) if p['bssid'] == a['bssid']), None)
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

    def dash(s):
        st = lambda: s.st
        def up():
            u = int(st().get('up', 0)); return f"{u // 86400}d {u % 86400 // 3600}h" if u >= 86400 else f"{u // 3600}h {u % 3600 // 60}m"
        return Scr('Dashboard', lambda: [('CPU load', f"{st()['load']:.2f}", st()['load'] * 25), ('SoC temp', f"{st()['temp']:.0f}C", st()['temp'] / .85),
                   ('RAM', f"{st()['mem']}%", st()['mem']), ('Disk', f"{st().get('disk', 0)}%", st().get('disk', 0)),
                   ('Power', f"{st()['watts']:.1f}W", st()['watts'] * 10), ('Uptime', up()), ('IP', st()['ip'])], k=('Back', '', '', ''), sel=False)
    def powermenu(s):
        def run(i):
            s.back()
            if i == 0: s.sleeping = True
            elif i == 1: s.confirm('Reboot?', lambda: s.out('System', lambda: api('power', {'action': 'reboot'})))
            elif i == 2: s.confirm('Shut down?', lambda: s.out('System', lambda: api('power', {'action': 'poweroff'})))
        return Scr('Power', lambda: [('Sleep screen', ''), ('Reboot', ''), ('Shut down', ''), ('Close', '')], run=run)

    # ---- drawing (everything is drawn on the small logical canvas, then scaled up by whole pixels)
    def render_cal(s, d, im):
        i = len(s.cal_pts); x, y = [(20, 20), (W - 20, 20), (20, H - 20)][i]; x, y = x // S, y // S
        for t, yy in (('Touch calibration', LH // 2 - FS * 2), (f'Tap the + ({i + 1}/3) on the screen', LH // 2), ('Esc / any key = skip for now', LH // 2 + FS * 2)): d.text(((LW - F.getlength(t)) / 2, yy), t, font=F, fill=K)
        d.line((x - 6, y, x + 6, y), fill=K); d.line((x, y - 6, x, y + 6), fill=K)
        return im
    def bar(s, d, labels):  # the five soft keys: Esc, View, Power, Edit, Run
        y0 = LH - BB; sw = LW // 5; d.line((0, y0, LW, y0), fill=K)
        for j, name in enumerate(SLOTS):
            x = j * sw
            if j: d.line((x, y0 + 2, x, LH - 3), fill=M)
            if name == 'power' and 'power' not in labels: icon(d, 'power', x + (sw - 11) // 2, y0 + (BB - 11) // 2 + 1, K)
            else:
                t = labels.get(name, '')[:max(1, int(sw // CW))]; d.text((x + (sw - F.getlength(t)) / 2, y0 + (BB - FS - 2) // 2 + 1), t, font=F, fill=K)
    def render(s):
        im = Image.new('RGB', (LW, LH), O); d = ImageDraw.Draw(im); d.fontmode = '1'
        if s.sleeping: return Image.new('RGB', (LW, LH), K)
        if s.cal_pts is not None: return s.render_cal(d, im)
        c = s.cur; s.V = V = (LH - TB - BB) // RH; rs = c.rows(); RW = LW - (SB if (len(rs) > V and TOUCH) else 0)
        d.text((3, 1), c.title[:s.cols - 14], font=F, fill=K)                                     # status bar
        t = f"{s.st['watts']:.1f}W {s.st['temp']:.0f}C"; tx = LW - 16 - F.getlength(t)
        d.text((tx, 1), t, font=F, fill=K); icon(d, 'power', LW - 13, 1, K)
        for j in range(3): d.rectangle((tx - 14 + j * 4, TB - 4 - (j + 1) * 3, tx - 12 + j * 4, TB - 4), fill=K if s.st.get('ip', '-') not in ('', '-') else M)
        d.line((0, TB - 1, LW, TB - 1), fill=K)
        if c.sel: c.o = max(min(c.o, c.i), c.i - V + 1)
        for j, row in enumerate(rs[c.o:c.o + V]):
            l, v = row[0], row[1]; pct = row[2] if len(row) > 2 else None
            y = TB + j * RH; hl = c.sel and j + c.o == c.i; fg = O if hl else K; dim = O if hl else M; ty = y + (RH - FS - 2) // 2 + 1; x0 = 3
            if hl: d.rectangle((0, y, RW - 1, y + RH - 2), fill=K)
            if c.icons and j + c.o < len(c.icons): icon(d, c.icons[j + c.o], 3, y + (RH - 12) // 2, fg); x0 = 19
            vx = RW - 3
            if pct is not None:
                bx = RW - 64; d.rectangle((bx, y + 3, bx + 58, y + RH - 5), outline=fg); d.rectangle((bx + 1, y + 4, bx + 1 + int(56 * max(0, min(100, pct)) / 100), y + RH - 6), fill=fg); vx = bx - 4
            if v: d.text((vx - F.getlength(str(v)), ty), str(v), font=F, fill=dim)
            d.text((x0, ty), str(l)[:max(1, int((vx - x0 - (F.getlength(str(v)) if v else 0)) // CW))], font=F, fill=fg)
        if len(rs) > V:                                                                           # scroll bar
            h = LH - TB - BB; th = max(6, h * V // len(rs)); ty0 = TB + (h - th) * c.o // max(1, len(rs) - V)
            d.line((LW - 2, TB, LW - 2, LH - BB), fill=M); d.rectangle((LW - 3, ty0, LW - 1, ty0 + th), fill=K)
        if TOUCH:
            pos = c.i if c.sel else c.o; more_up = pos > 0; more_dn = (pos < len(rs) - 1) if c.sel else (c.o + V < len(rs)); ax = LW - 9
            if more_up: d.polygon([(ax, TB + 7), (ax + 6, TB + 7), (ax + 3, TB + 3)], fill=M)
            if more_dn: d.polygon([(ax, LH - BB - 8), (ax + 6, LH - BB - 8), (ax + 3, LH - BB - 4)], fill=M)
        s.bar(d, {'esc': c.k[0], 'edit': c.k[1], 'view': c.k[2], 'run': c.k[3]})
        if s.modal:
            m = s.modal; d.rectangle((0, 0, LW, LH), fill=O)
            if m.get('yn'):
                d.text(((LW - F.getlength(m['l'])) / 2, LH // 3), m['l'], font=F, fill=K)
                for j, tt in enumerate(('Yes (Run)', 'No (Esc)')):
                    x = j * LW // 2 + 8; d.rectangle((x, LH // 2, x + LW // 2 - 16, LH // 2 + RH + 4), outline=K, fill=K if j == 0 else O)
                    d.text((x + (LW // 2 - 16 - F.getlength(tt)) / 2, LH // 2 + 4), tt, font=F, fill=O if j == 0 else K)
            else:
                d.text((3, 1), m['l'][:s.cols - 1], font=F, fill=K); d.line((0, RH - 1, LW, RH - 1), fill=K)
                d.text((3, RH + 1), '>' + ''.join(m['b'])[-(s.cols - 3):] + '_', font=F, fill=K)
                kw, t2, kh = s.kb_geom()
                for r in range(5):
                    w = kw if r < 4 else kw * 2
                    for ci in range(10 if r < 4 else 5):
                        lab = KB[m['page']][r][ci] if r < 4 else BOT[ci][0]; sel = (r == m['r'] and ci == m['c']); x, y = ci * w, t2 + r * kh
                        d.rectangle((x + 1, y + 1, x + w - 2, y + kh - 2), outline=K if sel else M, fill=K if sel else O)
                        d.text((x + (w - F.getlength(lab)) / 2, y + (kh - FS - 2) // 2 + 1), lab, font=F, fill=O if sel else K)
                s.bar(d, {'esc': 'Cancel', 'view': 'Shift', 'power': '#+=', 'edit': 'Del', 'run': 'OK' if TOUCH else 'Type'})
        return im
    def loop(s):
        last = 0
        while True:
            try: k = s.q.get(timeout=.2)
            except queue.Empty: k = None
            if isinstance(k, tuple):
                if k[0] == 'tap': s.tap(k[1])
                elif k[0] == 'click': s.tap_xy(*k[1])
                elif k[0] == 'text': s.text(k[1])
            elif k: s.press(k)
            if s.cal_pts is not None and not s.cal_pts and time.time() - s.cal_t0 > 60: s.skip_cal()   # no touch seen: give up
            if time.time() - last > 2:
                last = time.time(); s.bg(lambda: api('status'), s.setst)
            im = s.render(); s.frame = im
            s.lcd.show(im if S == 1 else im.resize((W, H), Image.NEAREST))
    def setst(s, r):
        if 'temp' in r: s.hdmi_active = bool(r.get('hdmi_active')); s.st = r; s.wh = (s.wh + [r.get('watts', 0)])[-30:]

KEYS = {'up', 'down', 'left', 'right', 'esc', 'edit', 'view', 'run', 'power', 'enter', 'backspace', 'home'}
class WebH(BaseHTTPRequestHandler):  # 127.0.0.1 only; flipd relays it (with auth) to the web page
    ui = None
    def log_message(s, *a): pass
    def do_GET(s):
        u = urlparse(s.path)
        if u.path != '/frame.png' or s.ui.frame is None: return s.send_error(404)
        sc = max(1, min(6, int((parse_qs(u.query).get('s') or ['3'])[0]))); im = s.ui.frame; b = io.BytesIO()
        im.resize((im.width * sc, im.height * sc), Image.NEAREST).save(b, 'PNG'); b = b.getvalue()
        s.send_response(200); s.send_header('Content-Type', 'image/png'); s.send_header('X-Logical', f'{LW}x{LH}'); s.send_header('Content-Length', str(len(b))); s.end_headers(); s.wfile.write(b)
    def do_POST(s):
        try: d = json.loads(s.rfile.read(int(s.headers.get('Content-Length', 0))) or '{}')
        except ValueError: return s.send_error(400)
        u = urlparse(s.path).path
        if u == '/key':
            if d.get('text'): s.ui.q.put(('text', str(d['text'])[:1]))
            elif d.get('k') in KEYS: s.ui.q.put(d['k'])
        elif u == '/click': s.ui.q.put(('click', (int(d['x']), int(d['y']))))
        s.send_response(200); s.send_header('Content-Length', '2'); s.end_headers(); s.wfile.write(b'ok')

def main():
    ui = UI(); WebH.ui = ui
    try: threading.Thread(target=ThreadingHTTPServer(('127.0.0.1', int(C.get('ui_port', 8081))), WebH).serve_forever, daemon=True).start()
    except OSError as e: print('web frame server failed:', e)
    if SIM:
        keys = dict(w='up', s='down', a='left', d='right', r='run', e='edit', v='view', q='esc')
        def feed():
            for line in sys.stdin:
                p = line.split()
                if len(p) == 3 and p[0] == 't': ui.q.put(('tap', (int(p[1]), int(p[2]))))
                else: [ui.q.put(keys[ch]) for ch in line.strip() if ch in keys]
        threading.Thread(target=feed, daemon=True).start()
    else:
        if C.get('usb_keyboard'):    # off by default: a USB keyboard belongs to the desktop on HDMI, never to the small screen
            try: EvKeys(ui.q, ui).start()
            except Exception as e: print('keyboard input unavailable:', e)
        try:
            if TOUCH:
                try: EvTouch(ui.q).start()
                except Exception: Touch(ui.q).start()    # no kernel touch driver: read the XPT2046 directly
            if C.get('buttons'):
                from gpiozero import Button
                for name, pin in C['buttons'].items():
                    b = Button(pin, pull_up=True, bounce_time=.03); b.when_pressed = lambda n=name: ui.q.put(n)
                    if name in ('up', 'down', 'left', 'right'): b.hold_time = .4; b.hold_repeat = True; b.when_held = lambda n=name: ui.q.put(n)
                    globals().setdefault('_btns', []).append(b)
        except Exception as e: print('touch/buttons unavailable:', e)
    ui.loop()

if __name__ == '__main__': main()
