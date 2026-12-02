#!/usr/bin/env python3
"""Yeti X control for Linux: real mic gain + polar pattern (what G Hub sets).

  yeti-gain            open the GUI
  yeti-gain get        print current gain (0-100, same scale as G Hub)
  yeti-gain set N      set gain to N (0-100), saves it
  yeti-gain up|down    gain +/- 2
  yeti-gain pattern [cardioid|stereo|omni|bi]   show or set polar pattern
  yeti-gain restore    re-apply the saved gain
  yeti-gain watch      stay running, re-apply saved gain whenever the mic is plugged in

Protocol (Logitech HID++ 2.0 on the mic's 0xFF43 HID interface):
  feature 0x8370  fn2 [00 01]     -> read gain  (reply byte 7, 0-100)
                  fn3 [00 02 VV]  -> write gain (field 2 is write-only)
  feature 0x8330  fn1             -> read pattern, fn2 [P] -> set pattern
                  P: 1 stereo, 2 cardioid, 3 bi, 4 omni
"""
import os, re, sys, subprocess, time, struct, math, threading, glob, select

CTL_SW = "Mic Capture Switch"
STATE = os.path.expanduser("~/.config/yeti-gain/gain")

F_GAIN = 0x8370
F_PATTERN = 0x8330
PATTERNS = {"stereo": 1, "cardioid": 2, "bi": 3, "omni": 4}
PATTERN_NAMES = {v: k for k, v in PATTERNS.items()}


# ---------- ALSA (mute only) ----------
def card():
    try:
        for line in open("/proc/asound/cards"):
            m = re.match(r"\s*(\d+)\s+\[", line)
            if m and "Yeti X" in line:
                return m.group(1)
    except OSError:
        pass
    return None


def _amixer(*args):
    c = card()
    if c is None:
        raise RuntimeError("Yeti X not found")
    return subprocess.run(["amixer", "-c", c, *args], capture_output=True, text=True, check=True).stdout


def get_mute():
    return ": values=off" in _amixer("cget", f"name={CTL_SW}")


def set_mute(m):
    _amixer("cset", f"name={CTL_SW}", "off" if m else "on")


# ---------- HID++ ----------
_lock = threading.Lock()
_hid = {"fd": None, "feat": {}}


def _hid_open():
    if _hid["fd"] is not None:
        return _hid["fd"]
    for h in glob.glob("/sys/class/hidraw/hidraw*"):
        try:
            if "0AAF" not in open(h + "/device/uevent").read():
                continue
            if b"\x06\x43\xff" not in open(h + "/device/report_descriptor", "rb").read()[:16]:
                continue
            _hid["fd"] = os.open("/dev/" + os.path.basename(h), os.O_RDWR | os.O_NONBLOCK)
            _hid["feat"] = {}
            return _hid["fd"]
        except OSError:
            continue
    raise RuntimeError("Yeti X not found")


def _hid_close():
    if _hid["fd"] is not None:
        try:
            os.close(_hid["fd"])
        except OSError:
            pass
    _hid["fd"] = None
    _hid["feat"] = {}


def _tx(idx, fn, params=b""):
    """Short HID++ request. The Yeti X only delivers a reply once the next
    request arrives, so every request is followed by a harmless flush request."""
    fd = _hid_open()
    try:
        while select.select([fd], [], [], 0)[0]:
            os.read(fd, 64)
        req = (bytes([0x10, 0xFF, idx, (fn << 4) | 0x0C]) + params).ljust(7, b"\0")
        os.write(fd, req)
        time.sleep(0.02)
        os.write(fd, bytes.fromhex("10ff000e000000"))
        end = time.time() + 0.6
        while time.time() < end:
            if select.select([fd], [], [], 0.05)[0]:
                d = os.read(fd, 64)
                if len(d) > 4 and d[2] == idx and d[3] == req[3]:
                    return d
                if len(d) > 5 and d[2] == 0xFF and d[3] == idx and d[4] == req[3]:
                    raise RuntimeError(f"HID++ error {d[5]:#x}")
    except OSError:
        _hid_close()
        raise RuntimeError("Yeti X not found")
    raise RuntimeError("no reply from Yeti X")


def _feat(fid):
    if fid not in _hid["feat"]:
        n = _tx(1, 0)[4]  # feature set lives at index 1 on this mic
        for i in range(1, n + 1):
            r = _tx(1, 1, bytes([i]))
            _hid["feat"][(r[4] << 8) | r[5]] = i
        if fid not in _hid["feat"]:
            raise RuntimeError(f"feature {fid:#06x} not found")
    return _hid["feat"][fid]


def get_gain():
    with _lock:
        return _tx(_feat(F_GAIN), 2, b"\x00\x01")[7]


def set_gain(v, save=True):
    v = max(0, min(100, int(round(v))))
    with _lock:
        _tx(_feat(F_GAIN), 3, bytes([0x00, 0x02, v]))
    if save:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        with open(STATE, "w") as f:
            f.write(str(v))
    return v


def get_pattern():
    with _lock:
        return PATTERN_NAMES.get(_tx(_feat(F_PATTERN), 1)[4], "?")


def set_pattern(name):
    with _lock:
        _tx(_feat(F_PATTERN), 2, bytes([PATTERNS[name]]))
        time.sleep(0.3)
        return PATTERN_NAMES.get(_tx(_feat(F_PATTERN), 1)[4], "?")


def saved():
    try:
        return int(open(STATE).read().strip())
    except (OSError, ValueError):
        return None


def restore():
    v = saved()
    if v is not None:
        set_gain(v, save=False)
    return v


def watch():
    present = False
    while True:
        now = card() is not None
        if now and not present:
            _hid_close()
            for d in (1, 3):
                time.sleep(d)
                try:
                    restore()
                except Exception:
                    pass
        present = now
        time.sleep(2)


# ---------- GUI ----------
CSS = b"""
window, .root { background: #000; color: #c8c8c8; }
.box { padding: 4px 2px; }
.title { color: #8a8a8a; font-size: 11px; }
.big { font-size: 26px; font-weight: 600; color: #e6e6e6; font-feature-settings: "tnum"; }
.dim { color: #6a6a6a; font-size: 11px; }
button { background: #0c0c0c; color: #c8c8c8; border: 1px solid #333; border-radius: 0;
         box-shadow: none; text-shadow: none; padding: 2px 10px; min-height: 0; background-image: none; }
button:hover { background: #161616; }
button.on { color: #c86464; border-color: #5a2a2a; }
button.sel { color: #e6e6e6; border-color: #8a8a8a; background: #1a1a1a; }
scale trough { background: #1a1a1a; border: none; min-height: 4px; border-radius: 0; }
scale highlight { background: #8a8a8a; border-radius: 0; }
scale slider { margin: 0; background: #c8c8c8; border: none; min-width: 12px; min-height: 12px; border-radius: 0; box-shadow: none; }
levelbar trough { background: #111; border: 1px solid #2a2a2a; border-radius: 0; min-height: 6px; }
levelbar block { border-radius: 0; border: none; }
levelbar block.filled { background: #7a7a7a; }
levelbar block.high { background: #b0a060; }
levelbar block.full { background: #b05050; }
levelbar block.empty { background: transparent; }
"""


def gui():
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk, Gdk, GLib

    class Meter:
        """Reads the Yeti's input with pw-record and tracks the peak level."""
        def __init__(self):
            self.peak = 0.0
            self.clip_until = 0
            threading.Thread(target=self.run, daemon=True).start()

        def target(self):
            try:
                out = subprocess.run(["pw-cli", "ls", "Node"], capture_output=True, text=True).stdout
            except OSError:
                return None
            for block in out.split("\tid ")[1:]:
                if "alsa_input.usb-Blue_Microphones_Yeti_X" in block:
                    m = re.search(r'node\.name = "([^"]+)"', block)
                    if m:
                        return m.group(1)
            return None

        def run(self):
            while True:
                t = self.target()
                if not t:
                    time.sleep(2)
                    continue
                try:
                    proc = subprocess.Popen(
                        ["pw-record", "--target", t, "--rate", "48000", "--channels", "1",
                         "--format", "s16", "--raw", "-"],
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                    while True:
                        buf = proc.stdout.read(2400 * 2)
                        if not buf:
                            break
                        a = struct.unpack(f"<{len(buf)//2}h", buf[: len(buf) // 2 * 2])
                        p = max(abs(x) for x in a) / 32768
                        if p >= 0.98:
                            self.clip_until = time.time() + 1.5
                        self.peak = max(p, self.peak * 0.85)
                except Exception:
                    pass
                time.sleep(1)

    class App(Gtk.Application):
        def __init__(self):
            super().__init__(application_id="local.yeti.gain")

        def do_activate(self):
            prov = Gtk.CssProvider()
            prov.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, 800)

            w = Gtk.ApplicationWindow(application=self, title="Yeti X Gain")
            w.set_default_size(340, 1)
            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
            root.add_css_class("root")
            for s in ("top", "bottom", "start", "end"):
                getattr(root, f"set_margin_{s}")(10)
            w.set_child(root)

            # gain
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            box.add_css_class("box")
            head = Gtk.Box(spacing=6)
            t = Gtk.Label(label="MIC GAIN", xalign=0, hexpand=True)
            t.add_css_class("title")
            self.status = Gtk.Label(label="", xalign=1)
            self.status.add_css_class("dim")
            head.append(t)
            head.append(self.status)
            box.append(head)

            row = Gtk.Box(spacing=8)
            self.val = Gtk.Label(label="--", xalign=0, width_chars=4)
            self.val.add_css_class("big")
            row.append(self.val)
            self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
            self.scale.set_draw_value(False)
            self.scale.set_hexpand(True)
            self.scale.set_valign(Gtk.Align.CENTER)
            self.scale.connect("value-changed", self.on_scale)
            row.append(self.scale)
            box.append(row)

            btns = Gtk.Box(spacing=6)
            for lbl, d in (("−", -2), ("+", 2)):
                b = Gtk.Button(label=lbl)
                b.connect("clicked", lambda _b, d=d: self.scale.set_value(self.scale.get_value() + d))
                btns.append(b)
            btns.append(Gtk.Box(hexpand=True))
            self.mute = Gtk.Button(label="Mute")
            self.mute.connect("clicked", self.on_mute)
            btns.append(self.mute)
            box.append(btns)
            root.append(box)

            # pattern
            pbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            pbox.add_css_class("box")
            pl = Gtk.Label(label="PATTERN", xalign=0)
            pl.add_css_class("title")
            pbox.append(pl)
            prow = Gtk.Box(spacing=6, homogeneous=True)
            self.pbtns = {}
            for key, lbl in (("cardioid", "Cardioid"), ("stereo", "Stereo"), ("omni", "Omni"), ("bi", "Bi")):
                b = Gtk.Button(label=lbl)
                b.connect("clicked", lambda _b, k=key: self.on_pattern(k))
                prow.append(b)
                self.pbtns[key] = b
            pbox.append(prow)
            root.append(pbox)

            # meter
            mbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            mbox.add_css_class("box")
            mh = Gtk.Box()
            ml = Gtk.Label(label="INPUT PEAK", xalign=0, hexpand=True)
            ml.add_css_class("title")
            self.clip = Gtk.Label(label="", xalign=1)
            self.clip.add_css_class("dim")
            mh.append(ml)
            mh.append(self.clip)
            mbox.append(mh)
            self.bar = Gtk.LevelBar(min_value=0, max_value=1)
            self.bar.add_offset_value("high", 0.5)
            self.bar.add_offset_value("full", 0.9)
            mbox.append(self.bar)
            root.append(mbox)

            self.busy = False
            self.pending = None          # gain value waiting to be sent
            self.last_user = 0           # time of last slider move
            self.wake = threading.Event()
            threading.Thread(target=self.hid_loop, daemon=True).start()
            self.meter = Meter()
            GLib.timeout_add(50, self.tick)
            w.present()

        # --- background HID worker: sends slider changes, polls mic state ---
        def hid_loop(self):
            next_poll = 0
            while True:
                self.wake.wait(0.1)
                self.wake.clear()
                try:
                    if self.pending is not None:
                        v, self.pending = self.pending, None
                        set_gain(v)
                        continue
                    if time.time() >= next_poll:
                        next_poll = time.time() + 1.0
                        g = get_gain()
                        p = get_pattern()
                        try:
                            m = get_mute()
                        except Exception:
                            m = None
                        GLib.idle_add(self.show_state, g, p, m)
                except Exception:
                    GLib.idle_add(self.show_state, None, None, None)
                    time.sleep(1)

        def show_state(self, gain, pattern, muted):
            if gain is None:
                self.status.set_label("mic not found")
                self.scale.set_sensitive(False)
                return False
            self.status.set_label("")
            self.scale.set_sensitive(True)
            # don't fight the user while they're dragging
            if self.pending is None and time.time() - self.last_user > 1.5:
                self.busy = True
                self.scale.set_value(gain)
                self.busy = False
                self.val.set_label(str(gain))
            for k, b in self.pbtns.items():
                (b.add_css_class if k == pattern else b.remove_css_class)("sel")
            if muted is not None:
                self.mute.set_label("Muted" if muted else "Mute")
                (self.mute.add_css_class if muted else self.mute.remove_css_class)("on")
            return False

        def on_scale(self, s):
            if self.busy:
                return
            v = int(s.get_value())
            self.val.set_label(str(v))
            self.last_user = time.time()
            self.pending = v
            self.wake.set()

        def on_pattern(self, key):
            for k, b in self.pbtns.items():
                (b.add_css_class if k == key else b.remove_css_class)("sel")
            threading.Thread(target=lambda: self._try(set_pattern, key), daemon=True).start()

        def on_mute(self, _b):
            try:
                set_mute(not get_mute())
            except Exception:
                pass
            self.wake.set()

        @staticmethod
        def _try(f, *a):
            try:
                f(*a)
            except Exception:
                pass

        def tick(self):
            p = self.meter.peak
            self.bar.set_value(min(1, p))
            db = 20 * math.log10(p) if p > 1e-5 else -99
            self.clip.set_label("CLIPPING" if time.time() < self.meter.clip_until else f"{db:.0f} dBFS")
            return True

    App().run([])


def main():
    a = sys.argv[1:]
    try:
        if not a:
            gui()
        elif a[0] == "get":
            print(get_gain())
        elif a[0] == "set" and len(a) == 2:
            print(set_gain(float(a[1])))
        elif a[0] in ("up", "down"):
            print(set_gain(get_gain() + (2 if a[0] == "up" else -2)))
        elif a[0] == "pattern":
            if len(a) == 1:
                print(get_pattern())
            elif a[1] in PATTERNS:
                print(set_pattern(a[1]))
            else:
                print("pattern must be one of: " + ", ".join(PATTERNS))
                return 2
        elif a[0] == "restore":
            print(restore())
        elif a[0] == "watch":
            watch()
        else:
            print(__doc__)
            return 2
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
