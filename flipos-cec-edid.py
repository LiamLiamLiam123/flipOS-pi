#!/usr/bin/python3
# FlipOS saved EDID for CEC: when the screen on the port gives the Pi no EDID (HPD "connected" but EDID 0 bytes - its DDC does not answer),
# the kernel cannot take the Pi's CEC physical address from the TV's HDMI vendor block. The CEC adapter then stays at f.f.f.f and the
# kernel refuses every CEC transmit (errno 64), so Kodi can never connect. This tool writes a small saved EDID (1080p TV, LPCM stereo)
# with the right CEC address into the kernel's per-connector EDID override and makes the port read it:
#   sudo flipos-cec edid 2      # the Pi is on the TV's HDMI input 2 -> CEC address 2.0.0.0 (a full address like 2.1.0.0 also works)
#   sudo flipos-cec edid off    # remove the saved EDID: the screen's own EDID is used again
# The override file is debugfs /sys/kernel/debug/dri/*/HDMI-A-N/edid_override (raw EDID bytes; the string "reset" clears it).
# drm_edid_read_ddc() skips an override EDID when the screen's DDC does not even answer the 1-byte probe, unless the connector is forced
# on: then this tool writes "on" to the connector's status. A forced port still follows HPD (TV off = disconnected), and a HPD high event
# reads the override again. The address is saved in /etc/flipos/cec-edid; the boot service and flipos-cec-perm call "apply" (no args).
import glob, os, re, subprocess, sys, time

SYS = os.environ.get('FLIPOS_SYS', '/sys')                  # same test hooks as flipos-cec-perm
DEV = os.environ.get('FLIPOS_DEV', '/dev')
CONF = os.environ.get('FLIPOS_CEC_EDID_CONF', '/etc/flipos/cec-edid')
DBG = SYS + '/kernel/debug'


def sh(args, t=5):
    try: return subprocess.run(args, capture_output=True, text=True, timeout=t).stdout
    except (OSError, subprocess.TimeoutExpired): return ''


def rd(p):
    try: return open(p, errors='replace').read()
    except OSError: return ''


def wr(p, data):  # one write() call: sysfs and debugfs take the whole value in one go
    if isinstance(data, str): data = data.encode()
    fd = os.open(p, os.O_WRONLY)
    try:
        if os.write(fd, data) != len(data): raise OSError('short write')
    finally: os.close(fd)


def die(msg, code=1):
    print(msg, file=sys.stderr); sys.exit(code)


def pa_fmt(pa): return '%d.%d.%d.%d' % ((pa >> 12) & 15, (pa >> 8) & 15, (pa >> 4) & 15, pa & 15)


def pa_parse(s):  # '2' -> 0x2000 (TV HDMI input 2); '2.1.0.0' -> 0x2100 (TV input 2, AVR input 1); else None
    s = s.strip()
    if re.fullmatch(r'[1-9]|1[0-5]', s): return int(s) << 12
    m = re.fullmatch(r'(\d{1,2})\.(\d{1,2})\.(\d{1,2})\.(\d{1,2})', s)
    if not m: return None
    n = [int(x) for x in m.groups()]
    if any(x > 15 for x in n) or not any(n) or n == [15, 15, 15, 15]: return None
    return (n[0] << 12) | (n[1] << 8) | (n[2] << 4) | n[3]


def port_of(cec):  # cecN -> HDMI-A-1 / HDMI-A-2 (the Pi 5 CEC device path names the HDMI block: 107c701400 = HDMI0, 107c706400 = HDMI1)
    p = os.path.realpath('%s/class/cec/%s/device' % (SYS, cec))
    if '701400' in p or 'hdmi0' in p or 'hdmi@0' in p: return 'HDMI-A-1'
    if '706400' in p or 'hdmi1' in p: return 'HDMI-A-2'
    return 'HDMI-A-1' if cec == 'cec0' else 'HDMI-A-2'


def cec_for(port):  # the cecN of that HDMI port (sysfs name)
    for d in sorted(glob.glob(SYS + '/class/cec/cec[0-9]*')):
        if port_of(os.path.basename(d)) == port: return os.path.basename(d)
    return None


def port_status(port):
    for p in sorted(glob.glob('%s/class/drm/card*-%s/status' % (SYS, port))): return rd(p).strip()
    return ''


def status_path(port):
    for p in sorted(glob.glob('%s/class/drm/card*-%s/status' % (SYS, port))): return p
    return None


def override_path(port):
    for p in sorted(glob.glob('%s/dri/*/%s/edid_override' % (DBG, port))): return p
    return None


def hdmi_ports():  # HDMI-A-1, HDMI-A-2 ... (the connector dirs are cardN-HDMI-A-N)
    return sorted({re.sub(r'^card\d+-', '', os.path.basename(p)) for p in glob.glob(SYS + '/class/drm/card*-HDMI-A-*') if os.path.isdir(p)})


def mount_debugfs():  # the DRM EDID override lives in debugfs; mount it if the system has not
    if DBG != '/sys/kernel/debug' or os.path.ismount(DBG): return
    try:
        os.makedirs(DBG, exist_ok=True)
        subprocess.run(['mount', '-t', 'debugfs', 'none', DBG], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired): pass


def cec_phys(cec):  # the adapter's CEC physical address as an int; -1 = f.f.f.f (none); None = no answer
    m = re.search(r'^phys_addr:\s*(\S+)', rd('%s/cec/%s/status' % (DBG, cec)), re.M)   # CEC debugfs: works while Kodi holds the adapter, and through a /dev/cec0 alias
    if not m: m = re.search(r'Physical Address\s*:\s*(\S+)', sh(['cec-ctl', '-d', '%s/%s' % (DEV, cec)]))
    if not m: return None
    x = re.fullmatch(r'([0-9a-fA-F])\.([0-9a-fA-F])\.([0-9a-fA-F])\.([0-9a-fA-F])', m.group(1))
    pa = int(''.join(x.groups()), 16) if x else 0
    return pa if pa and pa != 0xffff else -1


def wait_phys(cec, want, t=2):
    t0 = time.time()
    while True:
        if cec_phys(cec) == want: return True
        if time.time() - t0 >= t: return False
        time.sleep(.1)


def edid(pa):  # 256-byte EDID: 1920x1080p60 TV, LPCM stereo, HDMI vendor block with the CEC source physical address pa (0xA000 ...)
    a, b, c, d = (pa >> 12) & 15, (pa >> 8) & 15, (pa >> 4) & 15, pa & 15
    e = bytearray(256)
    e[0:8] = b'\x00\xff\xff\xff\xff\xff\xff\x00'
    e[8:10] = b'\x4a\x09'                       # maker "RPi"
    e[10:12] = b'\x01\x00'; e[12:16] = b'\x01\x00\x00\x00'
    e[16] = 1; e[17] = 36                       # week 1, 2026
    e[18] = 1; e[19] = 4                        # EDID 1.4
    e[20] = 0xa2                                # digital, 8 bit per colour, HDMI-a
    e[21] = 122; e[22] = 68; e[23] = 120        # 122 x 68 cm, gamma 2.2
    e[24] = 0x0a                                # RGB colour, first DTD is the preferred mode
    e[25:35] = bytes.fromhex('ee91a3544c99260f5054')   # sRGB chromaticity
    e[35] = 0x20                                # 640x480@60
    for i in range(38, 54, 2): e[i:i+2] = b'\x01\x01'
    e[54:72] = bytes.fromhex('023a801871382d40582c4500c4a84200001e')   # DTD: 1920x1080@60, +hsync +vsync
    for i in (72, 90, 108): e[i:i+18] = b'\x00\x00\x00\x10\x00' + bytes(13)   # dummy descriptors
    e[126] = 1
    e[127] = (-sum(e[:127])) & 0xff
    db = (bytes([0x49, 0x90, 0x1f, 0x04, 0x13, 0x05, 0x14, 0x11, 0x02, 0x01]) +     # CTA video: 1080p60 (native), 1080p50, 720p60/50, 1080i60/50, 576p, 480p, 640x480p
          bytes([0x23, 0x09, 0x07, 0x07]) +                                       # audio: LPCM 2 channels, 32/44.1/48 kHz, 16/20/24 bit
          bytes([0x83, 0x01, 0x00, 0x00]) +                                       # speakers: front left/right
          bytes([0x65, 0x03, 0x0c, 0x00, (a << 4) | b, (c << 4) | d]))            # HDMI vendor block: source physical address = CEC address
    e[128:132] = bytes([2, 3, 4 + len(db), 0x40])                                 # CTA-861 extension, basic audio
    e[132:132 + len(db)] = db
    e[255] = (-sum(e[128:255])) & 0xff
    return bytes(e)


def load_conf():
    d = {}
    for l in rd(CONF).splitlines():
        if '=' in l:
            k, v = l.split('=', 1); d[k.strip()] = v.strip()
    port, pa = d.get('port', ''), pa_parse(d.get('pa', ''))
    return (port, pa) if port in ('HDMI-A-1', 'HDMI-A-2') and pa else None


def reset_port(port):  # back to the screen's own EDID: clear the override, then let the port detect normally
    mount_debugfs()
    ov, st = override_path(port), status_path(port)
    for p, v in ((ov, 'reset'), (st, 'detect')):
        if p:
            try: wr(p, v)
            except OSError: pass


def apply(port, want, wait=0):  # make the kernel read the saved EDID on port and take its CEC address. -> (error, forced)
    t0 = time.time()
    while True:
        mount_debugfs()
        st, ov, cec = status_path(port), override_path(port), cec_for(port)
        ready = cec and (os.path.exists('%s/cec/%s/status' % (DBG, cec)) or os.path.exists('%s/%s' % (DEV, cec)))
        if st and ov and ready: break
        if time.time() - t0 >= wait:
            what = ('no DRM debugfs override file (is debugfs mounted? try: sudo mount -t debugfs none /sys/kernel/debug)' if not ov
                    else 'no connector status file' if not st else 'no CEC adapter (/dev/cec*)' if not cec else 'no CEC status file and no /dev/cec* node')
            return ('%s is not ready: %s' % (port, what), False)
        time.sleep(.5)
    try: wr(ov, edid(want))
    except OSError as e: return ('cannot write the EDID override %s: %s' % (ov, e), False)
    try:
        wr(st, 'detect')              # normal re-read: the screen's EDID if its DDC answers; the saved EDID wins when the kernel reads an EDID
        if wait_phys(cec, want): return ('', False)
        wr(st, 'on')                  # DDC probe fails: drm_edid_read() skips the override on an unforced port, so force the port on
        if wait_phys(cec, want): return ('', True)
    except OSError as e: return ('cannot write %s: %s' % (st, e), False)
    pa = cec_phys(cec)
    return ('/dev/%s (/sys/class/cec/%s) has %s after the saved EDID, not %s' % (cec, cec, 'no physical address (f.f.f.f)' if pa in (None, -1) else pa_fmt(pa), pa_fmt(want)), False)


def cmd_set(arg):
    want = pa_parse(arg)
    if not want: die('bad CEC address "%s": give the TV HDMI input number (1, 2, 3, 4 ...) or a full address such as 2.1.0.0' % arg, 2)
    conn = [p for p in hdmi_ports() if port_status(p) == 'connected']
    if not conn: die('no HDMI port reports a screen: turn the TV on, select the Pi input, then run this again')
    port = 'HDMI-A-2' if 'HDMI-A-2' in conn else conn[0]
    if len(conn) > 1: print('note: screens on %s; using %s' % (', '.join(conn), port))
    if not cec_for(port): die('%s has no CEC adapter (/dev/cec*): CEC is not available on that port' % port)
    mount_debugfs()
    if not override_path(port): die('no EDID override file for %s: debugfs is not mounted or DRM debugfs is off (try: sudo mount -t debugfs none /sys/kernel/debug)' % port)
    prev = load_conf()
    err, forced = apply(port, want)
    if err:
        if prev and prev[0] == port: apply(prev[0], prev[1])        # put the old saved EDID back
        else: reset_port(port)
        die('could not set the saved EDID: ' + err)
    try:
        os.makedirs(os.path.dirname(CONF), exist_ok=True)
        with open(CONF + '.tmp', 'w') as f: f.write('port=%s\npa=%s\n' % (port, pa_fmt(want)))
        os.replace(CONF + '.tmp', CONF)
    except OSError as e:
        if prev and prev[0] == port: apply(prev[0], prev[1])
        else: reset_port(port)
        die('cannot save %s: %s' % (CONF, e))
    if prev and prev[0] != port: reset_port(prev[0])              # moved to another port: leave the old one as it was
    print('Saved EDID for %s: CEC address %s.' % (port, pa_fmt(want)))
    print('/dev/%s Physical Address: %s%s' % (cec_for(port), pa_fmt(want), '  (port forced on: the screen does not answer the DDC probe)' if forced else ''))
    if os.path.isdir('/run/systemd/system'):
        for unit, name in (('flipos-kodi', 'Kodi'), ('lightdm', 'Desktop')):   # make Kodi / the X desktop use the EDID's modes now
            if sh(['systemctl', 'is-active', unit]).strip() not in ('active', 'activating'): continue
            sh(['systemctl', 'restart', unit], 45)
            print('%s restarted with the new EDID.' % name if sh(['systemctl', 'is-active', unit]).strip() == 'active'
                  else 'could not restart %s: run: sudo systemctl restart %s' % (name.lower(), unit))
    print('Keep CEC on in the TV menu. Check: sudo flipos-cec')
    if not want & 0xfff: print('If the TV remote still does nothing, the TV input number is not %d: run it with the other numbers instead.' % (want >> 12))


def cmd_off():
    c = load_conf()
    if not c:
        if not os.path.exists(CONF): print('No saved EDID is set.'); return
        m = re.search(r'^port=(HDMI-A-[12])\s*$', rd(CONF), re.M)   # unreadable saved file: still try to put its port back
        if m: reset_port(m.group(1))
        try: os.unlink(CONF)
        except OSError: pass
        print('Saved EDID file was invalid: removed it%s.' % (' and reset ' + m.group(1) if m else '')); return
    reset_port(c[0])
    try: os.unlink(CONF)
    except OSError: pass
    print("Saved EDID removed: %s uses the screen's own EDID again." % c[0])


def cmd_apply(wait):
    c = load_conf()
    if not c: return 0
    port, want = c
    err, forced = apply(port, want, wait)
    if err:
        print('saved EDID: ' + err, file=sys.stderr); return 1
    print('%s: saved EDID active, CEC address %s%s' % (port, pa_fmt(want), ' (port forced on: no DDC answer)' if forced else ''))
    return 0


def usage(code):
    print('Saved EDID for CEC, for a TV that gives the Pi no EDID on the port it is plugged into:')
    print('  sudo flipos-cec edid <N>       N = the TV HDMI input number the Pi is on (1, 2, 3, 4 ...): CEC address N.0.0.0')
    print('  sudo flipos-cec edid 2.1.0.0   full CEC address: TV input 2, then AVR input 1 (Pi plugged into the AVR)')
    print("  sudo flipos-cec edid off       remove the saved EDID: the screen's own EDID is used again")
    print('The saved EDID is a plain 1080p TV with stereo LPCM audio. Turn CEC on in the TV menu.')
    sys.exit(code)


def main():
    a = sys.argv[1:]
    if not a: usage(2)
    if a[0] in ('-h', '--help', 'help'): usage(0)
    if os.geteuid() != 0: die('run with sudo: sudo flipos-cec edid ' + ' '.join(a))
    if a[0] == 'apply':
        wait = 0
        if len(a) == 3 and a[1] == '--wait':
            try: wait = max(0, min(60, int(a[2])))
            except ValueError: wait = 0
        return cmd_apply(wait)
    if a[0] == 'off': cmd_off(); return 0
    if len(a) > 1: die('unexpected argument "%s" (use: sudo flipos-cec edid <TV HDMI input number>)' % a[1], 2)
    return cmd_set(a[0])


if __name__ == '__main__': sys.exit(main() or 0)
