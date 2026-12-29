"""Tests for remote/control.py. Safe on a PC in use: the hook test only reacts to events it marks itself, those never
reach other programs, and real keys and mouse movements are left alone.

    python test_control.py            no iPad needed
    python test_control.py ipad       also checks the real connection (shows the pointer, taps nothing)
"""
import ctypes, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path

os.environ["IPAD_CONTROL_TEST"] = "1"
sys.path.insert(0, str(Path(__file__).parent.parent / "remote"))
import control as c

c.DATA = Path(tempfile.mkdtemp())
REAL = "ipad" in sys.argv[1:]

# Stands in for ssh and the iPad helper: writes down what it is told and answers pings.
FAKE = """
import sys, time
if len(sys.argv) > 2 and sys.argv[2].startswith("delay="):
    time.sleep(float(sys.argv[2].split("=", 1)[1]))
out = open(sys.argv[1], "a")
print("ready 270", flush=True)
quiet, lines = False, []
for line in sys.stdin:
    line = line.strip()
    if line == "p":
        if not quiet: print("pong", flush=True)
        continue
    out.write(line + "\\n"); out.flush()
    if line == "k 6 0" and lines and lines[0] == "share 1": print("clip SGkg4pyTCnR3bw==", flush=True)     # "Hi ✓", "two"
    if line == "k 27 0": print("clip", flush=True)      # a picture was copied
    lines.append(line)
    if (line == "k 6 1" or line.startswith("c 6 ")) and len(sys.argv) > 2: quiet = True   # stops answering after "c"
"""

PRIVATE_CLIPBOARD = r"""
import ctypes, sys
u = ctypes.WinDLL("user32", use_last_error=True)
u.CreateWindowStationW.restype = u.CreateDesktopW.restype = u.GetProcessWindowStation.restype = ctypes.c_void_p
u.CreateWindowStationW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
u.CreateDesktopW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
u.SetProcessWindowStation.argtypes = u.SetThreadDesktop.argtypes = [ctypes.c_void_p]
old = u.GetProcessWindowStation()
ws = u.CreateWindowStationW(None, 0, 0x37F, None)
assert ws and ws != old and u.SetProcessWindowStation(ws), ctypes.get_last_error()
d = u.CreateDesktopW("test", None, None, 0, 0x1FF, None)
assert d and u.SetThreadDesktop(d), ctypes.get_last_error()
sys.path.insert(0, sys.argv[1])
import control as c
name = ctypes.create_unicode_buffer(200)
u.GetUserObjectInformationW(ctypes.c_void_p(u.GetProcessWindowStation()), 2, name, 400, None)
assert name.value.startswith("Service-"), "not a clipboard of its own"


def empty():        # Windows keeps what an earlier run left there
    c.open_clipboard()
    u.EmptyClipboard()
    u.CloseClipboard()


empty()
assert c.read_clipboard() is None
for text in ("plain", "two\nlines \u2713 \U0001F600", "x" * 400000):
    n = u.GetClipboardSequenceNumber()
    c.write_clipboard(text)
    assert c.read_clipboard() == text and u.GetClipboardSequenceNumber() != n
empty()
print("ok")
"""


class Input(ctypes.Structure):
    class U(ctypes.Union):
        class K(ctypes.Structure):
            _fields_ = [("vk", ctypes.c_ushort), ("scan", ctypes.c_ushort), ("flags", ctypes.c_ulong),
                        ("time", ctypes.c_ulong), ("extra", ctypes.c_size_t)]

        class M(ctypes.Structure):
            _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("data", ctypes.c_ulong), ("flags", ctypes.c_ulong),
                        ("time", ctypes.c_ulong), ("extra", ctypes.c_size_t)]
        _fields_ = [("k", K), ("m", M)]
    _fields_ = [("type", ctypes.c_ulong), ("u", U)]


def key(vk, up=False):
    i = Input(type=1)
    i.u.k = Input.U.K(vk, c.user32.MapVirtualKeyW(vk, 0), (2 if up else 0) | (1 if vk in (0x5B, 0x25) else 0), 0, c.TEST_MARK)
    assert c.user32.SendInput(1, ctypes.byref(i), ctypes.sizeof(i)) == 1


def mouse(flags, dx=0, dy=0, data=0):
    i = Input(type=0)
    i.u.m = Input.U.M(dx, dy, data & 0xFFFFFFFF, flags, 0, c.TEST_MARK)
    assert c.user32.SendInput(1, ctypes.byref(i), ctypes.sizeof(i)) == 1


def until(check, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


class Logic(unittest.TestCase):
    def test_chord(self):
        def run(*steps):
            ch = c.Chord(["ctrl", "win"])
            return [ch.feed(set(s)) for s in steps]
        self.assertEqual(run(["ctrl"], ["ctrl", "win"], ["win"], []), [False, False, False, True])
        self.assertFalse(any(run(["ctrl"], ["ctrl", "win"], ["ctrl", "win", 68], ["ctrl", "win"], [])))  # Ctrl+Win+D
        self.assertFalse(any(run(["win"], [])))
        self.assertFalse(any(run(["shift", "ctrl"], ["shift", "ctrl", "win"], ["ctrl", "win"], [])))
        ch = c.Chord(["ctrl", "win"])
        for s in (["ctrl", "win", 68], []):
            ch.feed(set(s))
        ch.feed({"ctrl", "win"})
        self.assertTrue(ch.feed(set()))     # works again after a longer shortcut

    def test_keys(self):
        self.assertEqual([c.usage_for(s, False, True) for s in (0x1E, 0x32, 0x02, 0x0B, 0x3B, 0x44)], [4, 16, 30, 39, 58, 67])
        self.assertEqual((c.usage_for(0x1D, False, True), c.usage_for(0x1D, False, False)), (227, 224))
        self.assertEqual(c.usage_for(0x5B, True, True), 224)
        self.assertEqual((c.usage_for(0x48, True, True), c.usage_for(0x48, False, True)), (82, 96))    # arrow, keypad
        self.assertIsNone(c.usage_for(0x21D, False, True))      # the Ctrl that Windows invents for AltGr
        self.assertEqual((c.usage_for(0x36, True, True), c.usage_for(0x2A, False, True)), (229, 225))   # right, left Shift
        self.assertIsNone(c.usage_for(0x30, True, True))        # volume stays with the PC
        plain = [u for u in c.SCAN.values()]
        self.assertEqual(len(plain), len(set(plain)))

    def test_hotkey_rules(self):
        for ok in (["ctrl", "win"], ["ctrl", "alt", 0x50], [0x91], [0x78]):
            self.assertIsNone(c.hotkey_problem(ok))
        for bad in (["ctrl"], [0x41], ["shift", 0x41], ["ctrl", 0x41, 0x42], []):
            self.assertIsNotNone(c.hotkey_problem(bad))
        self.assertEqual(c.hotkey_name(["win", "ctrl"]), "Ctrl + Windows")
        self.assertEqual(c.hotkey_name([0x50, "alt", "ctrl"]), "Ctrl + Alt + P")

    def test_settings(self):
        s = c.load_settings()
        self.assertEqual(s["hotkey"], ["ctrl", "win"])
        s["hotkey"], s["speed"] = ["alt", "ctrl", 0x50], 2.25
        c.save_settings(s)
        self.assertEqual((c.load_settings()["hotkey"], c.load_settings()["speed"]), (["alt", "ctrl", 0x50], 2.25))
        (c.DATA / "settings.json").write_text("broken")
        self.assertEqual(c.load_settings()["hotkey"], ["ctrl", "win"])
        (c.DATA / "settings.json").unlink()


class Switching(unittest.TestCase):
    def begin(self, hotkey=("ctrl", "win"), command=None, fake_args=(), switch=True, clipboard=False):
        self.told, self.file = [], c.DATA / f"{self.id()}.txt"
        s = dict(c.DEFAULTS, hotkey=list(hotkey), speed=2.0, clipboard=clipboard,
                 command=command or [sys.executable, "-c", FAKE, str(self.file), *fake_args])
        self.ctl = c.Control(s, lambda *a: self.told.append(a))
        self.addCleanup(self.end)
        self.ctl.start()
        if switch:
            self.ctl.request("toggle")

    def end(self):
        self.ctl.request("quit")
        self.ctl.join(4)
        self.assertFalse(self.ctl.is_alive())
        self.assertEqual(self.ctl.hooks, [])

    def lines(self):
        return [l.split(" ", 1)[1] if l[0] == "@" else l for l in self.file.read_text().splitlines()]      # without the times

    def test_everything_goes_to_the_ipad(self):
        self.begin()
        self.assertTrue(until(lambda: self.ctl.state == "on"))
        key(0x41); key(0x41); key(0x41, True)                   # a, held long enough to repeat
        key(0xA2); key(0x43); key(0x43, True); key(0xA2, True)  # Ctrl+C
        mouse(2); mouse(4)                                      # left
        mouse(8); mouse(16)                                     # right
        mouse(32); mouse(64)                                    # middle
        mouse(0x800, data=-120)
        self.assertTrue(until(lambda: "w 0 -120" in self.lines()))
        cp_a = c.char_for_key(0x41, c.user32.MapVirtualKeyW(0x41, 0), False, ())
        want_a = f"c 4 {cp_a}" if cp_a else "k 4 1"
        self.assertEqual(self.lines(), ["share 0", "show", want_a, "k 4 0", "k 227 1", "k 6 1", "k 6 0", "k 227 0", "b 1", "b 0",
                                        "back", "home 1", "home 0", "w 0 -120"])
        self.assertFalse(c.user32.GetAsyncKeyState(0x41) & 0x8000)
        key(0xA2); key(0x5B); key(0x5B, True); key(0xA2, True)  # the hotkey
        self.assertTrue(until(lambda: self.ctl.state == "off"))
        self.assertTrue(until(lambda: self.lines()[-1] == "hide"))
        self.assertEqual(self.ctl.hooks, [])
        self.assertEqual([t[0] for t in self.told], ["connecting", "on", "off"])
        self.ctl.request("toggle")                              # still connected, so the second time is instant
        self.assertTrue(until(lambda: self.ctl.state == "on", 0.5))

    def test_movement(self):
        self.begin()
        self.assertTrue(until(lambda: self.ctl.state == "on"))
        for _ in range(50):
            self.ctl.on_mouse(0x200, 3, -1, 0)
        self.assertTrue(until(lambda: len(self.lines()) > 1))
        time.sleep(0.1)
        moves = [tuple(map(float, l.split()[1:])) for l in self.lines() if l.startswith("m ")]
        self.assertEqual((sum(m[0] for m in moves), sum(m[1] for m in moves)), (300, -100))
        self.assertLess(len(moves), 10)

    def test_ordinary_hotkey_does_not_leak(self):
        self.begin(["ctrl", "alt", 0x50])
        self.assertTrue(until(lambda: self.ctl.state == "on"))
        key(0xA2); key(0xA4); key(0x50)
        self.assertTrue(until(lambda: self.ctl.state == "stopping"))
        self.assertEqual(len(self.ctl.hooks), 2)                # still swallowing until the keys are up
        key(0x50); key(0x50, True); key(0xA4, True); key(0xA2, True)
        self.assertTrue(until(lambda: self.ctl.state == "off" and not self.ctl.hooks))
        self.assertNotIn("k 19 1", self.lines())

    def test_ipad_stops_answering(self):
        self.begin(fake_args=["quiet"])
        self.assertTrue(until(lambda: self.ctl.state == "on"))
        self.ctl.settings["command"] = [sys.executable, "-c", "raise SystemExit(255)"]
        start = time.monotonic()
        key(0x43); key(0x43, True)
        self.assertTrue(until(lambda: self.ctl.state == "reconnecting"))
        self.assertLess(time.monotonic() - start, 2.5)
        self.assertEqual(len(self.ctl.hooks), 2)                # keeps swallowing keys so typing never leaks to the PC
        self.assertTrue(until(lambda: any(t[0] == "lost" for t in self.told), 2.0))
        key(0xA2); key(0x5B); key(0x5B, True); key(0xA2, True)  # hotkey returns to the PC
        self.assertTrue(until(lambda: self.ctl.state == "off" and not self.ctl.hooks))

    def test_fast_drop_reconnects_and_delivers_buffered_keys(self):
        self.begin()
        self.assertTrue(until(lambda: self.ctl.state == "on" and "show" in self.lines()))
        self.ctl.settings["command"] = [sys.executable, "-c", FAKE, str(self.file), "delay=0.25"]
        self.ctl.link.p.kill()
        self.assertTrue(until(lambda: self.ctl.state == "reconnecting"))
        self.assertEqual(len(self.ctl.hooks), 2)
        key(0x41); key(0x41, True); key(0x42); key(0x42, True)  # typed during the <1 s reconnect gap
        self.assertTrue(until(lambda: self.ctl.state == "on", 1.5))
        self.assertNotIn("lost", [t[0] for t in self.told])     # reconnected under 1 s without flashing an error
        cp_a = c.char_for_key(0x41, c.user32.MapVirtualKeyW(0x41, 0), False, ())
        cp_b = c.char_for_key(0x42, c.user32.MapVirtualKeyW(0x42, 0), False, ())
        want = [f"c 4 {cp_a}" if cp_a else "k 4 1", "k 4 0", f"c 5 {cp_b}" if cp_b else "k 5 1", "k 5 0"]
        self.assertTrue(until(lambda: self.lines()[-4:] == want))

    def test_connection_drops(self):
        self.begin()
        self.assertTrue(until(lambda: self.ctl.state == "on"))
        self.ctl.settings["command"] = [sys.executable, "-c", "import time; time.sleep(0.05); raise SystemExit(255)"]
        self.ctl.link.p.kill()
        self.assertTrue(until(lambda: self.ctl.state == "reconnecting"))
        self.assertEqual(len(self.ctl.hooks), 2)                # PC keyboard stays guarded on drop
        key(0x41); key(0x41, True)
        self.assertFalse(c.user32.GetAsyncKeyState(0x41) & 0x8000)
        self.assertNotIn("lost", [t[0] for t in self.told])     # quiet for the first second
        self.assertTrue(until(lambda: any(t[0] == "lost" for t in self.told), 2.0))
        self.assertTrue(until(lambda: self.ctl.pending == [], 2.0))     # buffered keys wiped once replay window passes
        key(0x42); key(0x42, True)
        self.assertEqual((self.ctl.pending, len(self.ctl.hooks)), ([], 2))
        key(0xA2); key(0x5B); key(0x5B, True); key(0xA2, True)  # hotkey explicitly returns control to the PC
        self.assertTrue(until(lambda: self.ctl.state == "off" and not self.ctl.hooks))

    def test_cannot_connect(self):
        self.begin(command=[sys.executable, "-c", "raise SystemExit(255)"])
        self.assertTrue(until(lambda: self.told and self.told[-1][0] == "problem"))
        self.assertEqual((self.ctl.state, self.ctl.hooks), ("off", []))

    def test_missing_host_tells_the_user(self):
        told = []
        ctl = c.Control(dict(c.DEFAULTS, host=""), lambda *a: told.append(a))
        ctl.start_control()
        self.assertEqual((ctl.state, told[-1][0]), ("off", "problem"))
        self.assertIn("SSH address", told[-1][1])

    def test_clipboard_both_ways(self):
        """With a pretend PC clipboard, so the real one is left alone."""
        pc = {"text": "caf\u00e9\nline", "n": 5}

        def write(text):
            pc.update(text=text, n=pc["n"] + 1)
        saved = c.read_clipboard, c.write_clipboard, c.user32.GetClipboardSequenceNumber
        self.addCleanup(lambda: (setattr(c, "read_clipboard", saved[0]), setattr(c, "write_clipboard", saved[1]),
                                 setattr(c.user32, "GetClipboardSequenceNumber", saved[2])))
        c.read_clipboard, c.write_clipboard = lambda: pc["text"], write
        c.user32.GetClipboardSequenceNumber = lambda: pc["n"]

        def ctrl(vk):
            time.sleep(0.25)
            n = len(self.lines())
            key(0xA2); key(vk); key(vk, True); key(0xA2, True)
            self.assertTrue(until(lambda: self.lines()[-1] == "k 227 0" and len(self.lines()) > n))
            return self.lines()[n:]
        v = ["k 227 1", "k 25 1", "k 25 0", "k 227 0"]
        self.begin(clipboard=True)
        self.assertTrue(until(lambda: self.ctl.state == "on"))
        self.assertEqual(self.lines()[:1] or ["share 1"], ["share 1"])
        self.assertEqual(ctrl(0x56), ["k 227 1", "clip Y2Fmw6kKbGluZQ==", *v[1:]])     # sent just before the V
        self.assertEqual(ctrl(0x56), v)                                                 # and only once
        ctrl(0x43)
        self.assertTrue(until(lambda: pc["text"] == "Hi \u2713\ntwo"))                  # copied on the iPad
        self.assertEqual(ctrl(0x56), v)                                                 # the iPad has it already
        write("newer")
        ctrl(0x58)                                                                      # then a picture on the iPad
        self.assertEqual(ctrl(0x56), v)
        write("x" * (c.CLIP_LIMIT + 1))
        self.assertNotIn("k 25 1", ctrl(0x56))
        self.assertEqual(self.told[-1][0], "note")
        write(None)
        self.assertEqual(ctrl(0x56), v)
        self.ctl.request("toggle")
        self.assertTrue(until(lambda: self.ctl.clipboard.text is None and self.ctl.state == "off"))
        log = c.DATA / "control.log"
        self.assertNotIn("SGkg", log.read_text("utf8") if log.exists() else "")

    def test_keyboard_layouts(self):
        c.user32.LoadKeyboardLayoutW.argtypes, c.user32.LoadKeyboardLayoutW.restype = [c.wt.LPCWSTR, c.wt.UINT], c.wt.HANDLE
        c.user32.UnloadKeyboardLayout.argtypes = [c.wt.HANDLE]
        c.user32.GetKeyboardLayoutList.argtypes = [ctypes.c_int, ctypes.POINTER(c.wt.HANDLE)]
        existing = (c.wt.HANDLE * 32)()
        n_existing = c.user32.GetKeyboardLayoutList(32, existing)
        kept = {existing[i] for i in range(n_existing)}

        def load(klid):
            h = c.user32.LoadKeyboardLayoutW(klid, 0x80)    # KLF_NOTELLSHELL: never switches the PC's active layout
            self.assertTrue(h, klid)
            if h not in kept:
                self.addCleanup(lambda h=h: c.user32.UnloadKeyboardLayout(h))
            return h

        uk, us, de = load("00000809"), load("00000409"), load("00000407")
        real_active = c.active_layout
        current = [uk]
        self.addCleanup(lambda: setattr(c, "active_layout", real_active))
        c.active_layout = lambda: current[0]
        self.begin()
        self.assertTrue(until(lambda: self.file.exists() and "show" in self.lines()))

        def press(scan, *held, ext=False):
            n = len(self.lines())
            for vk, s, e in held:
                self.ctl.on_key(vk, s, e, False)
            self.ctl.on_key(0, scan, ext, False)
            self.ctl.on_key(0, scan, ext, False)        # held long enough to repeat
            for vk, s, e in reversed(held):             # the other keys are let go first
                self.ctl.on_key(vk, s, e, True)
            self.ctl.on_key(0, scan, ext, True)
            self.assertTrue(until(lambda: len(self.lines()) > n))
            time.sleep(0.05)
            return self.lines()[n:]

        shift, ctrl, altgr = (0xA1, 0x36, True), (0xA2, 0x1D, False), (0xA5, 0x38, True)
        # UK PC layout
        self.assertEqual(press(0x28, shift), ["k 229 1", f"c 52 {ord('@')}", "k 229 0", "k 52 0"])
        self.assertEqual(press(0x03, shift), ["k 229 1", f"c 31 {ord('\"')}", "k 229 0", "k 31 0"])
        self.assertEqual(press(0x04, shift), ["k 229 1", f"c 32 {ord('£')}", "k 229 0", "k 32 0"])
        self.assertEqual(press(0x2B), [f"c 50 {ord('#')}", "k 50 0"])
        self.assertEqual(press(0x2B, shift), ["k 229 1", f"c 50 {ord('~')}", "k 229 0", "k 50 0"])
        self.assertEqual(press(0x56), [f"c 100 {ord(chr(92))}", "k 100 0"])
        self.assertEqual(press(0x05, altgr), ["k 230 1", f"c 33 {ord('€')}", "k 230 0", "k 33 0"])
        self.assertEqual(press(0x2B, ctrl), ["k 227 1", "k 50 1", "k 227 0", "k 50 0"])     # shortcuts stay raw
        # US PC layout
        current[0] = us
        self.assertEqual(press(0x03, shift), ["k 229 1", f"c 31 {ord('@')}", "k 229 0", "k 31 0"])
        self.assertEqual(press(0x28, shift), ["k 229 1", f"c 52 {ord('\"')}", "k 229 0", "k 52 0"])
        # German QWERTZ PC layout
        current[0] = de
        self.assertEqual(press(0x15), [f"c 28 {ord('z')}", "k 28 0"])
        self.assertEqual(press(0x2C), [f"c 29 {ord('y')}", "k 29 0"])
        self.assertEqual(press(0x0C), [f"c 45 {ord('ß')}", "k 45 0"])
        self.assertEqual(press(0x10, altgr), ["k 230 1", f"c 20 {ord('@')}", "k 230 0", "k 20 0"])
        # Layout matching turned off: raw USB usages
        self.ctl.settings["match_layout"] = False
        self.assertEqual(press(0x15), ["k 28 1", "k 28 0"])

    def test_real_windows_clipboard(self):
        """In a separate Windows session area that has a clipboard of its own."""
        r = subprocess.run([sys.executable, "-c", PRIVATE_CLIPBOARD, str(Path(c.__file__).parent)], capture_output=True, text=True, timeout=20)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stderr)

    def pretend(self, *steps):
        """Pretend these keys are held, one step after another, instead of reading the real keyboard."""
        for held in steps:
            c.keys_down, c.group_down = (lambda h=set(held): set(h)), (lambda k, h=set(held): k in h)
            time.sleep(0.08)

    def pretend_keyboard(self):
        real = c.keys_down, c.group_down, c.Control._mask
        self.addCleanup(lambda: (setattr(c, "keys_down", real[0]), setattr(c, "group_down", real[1]),
                                 setattr(c.Control, "_mask", staticmethod(real[2]))))
        c.Control._mask = staticmethod(lambda: None)
        self.pretend([])

    def first_press(self, command=None):
        """As the owner uses it: the hotkey itself opens the connection, also after a long pause."""
        self.pretend_keyboard()
        self.begin(command=command, switch=False)
        time.sleep(0.1)
        for _ in range(2):
            self.pretend(["ctrl"], ["ctrl", "win"], [])
            self.assertTrue(until(lambda: self.ctl.state == "on"), self.told)
            time.sleep(0.3)
            self.assertEqual(self.ctl.state, "on")
            self.ctl.request("toggle")
            self.assertTrue(until(lambda: self.ctl.state == "off"))
            self.ctl.idle_since -= c.KEEP_OPEN + 1
            self.assertTrue(until(lambda: self.ctl.link is None))

    def test_first_press(self):
        self.first_press()

    @unittest.skipUnless(REAL, "needs the iPad")
    def test_first_press_on_the_real_ipad(self):
        self.first_press(c.Control.command(type("S", (), {"settings": c.load_settings()})()))

    def test_noticing_and_changing_the_hotkey(self):
        self.pretend_keyboard()
        self.begin()
        self.assertTrue(until(lambda: self.ctl.state == "on"))
        self.ctl.request("toggle")
        self.assertTrue(until(lambda: self.ctl.state == "off"))
        self.pretend(["ctrl"], ["ctrl", "win"], ["ctrl", "win", 0x44], ["ctrl", "win"], [])
        self.assertEqual(self.ctl.state, "off")                 # Ctrl+Win+D is not for us
        self.pretend(["ctrl"], ["ctrl", "win"], ["win"], [])
        self.assertTrue(until(lambda: self.ctl.state == "on"))
        self.ctl.request("toggle")
        self.assertTrue(until(lambda: self.ctl.state == "off"))
        self.ctl.request("record")
        self.pretend([], [0x41], [])                            # A alone is refused, and the old one stays
        self.assertEqual(self.told[-1][0], "problem")
        self.assertEqual(self.ctl.hot, {"ctrl", "win"})
        self.ctl.request("record")
        self.pretend([], ["ctrl"], ["ctrl", "shift"], ["shift"], [])
        self.assertEqual(self.told[-1], ("hotkey", ["ctrl", "shift"]))
        self.assertEqual(self.ctl.state, "off")
        self.pretend(["ctrl"], ["ctrl", "win"], [])
        self.assertEqual(self.ctl.state, "off")                 # the old one no longer works
        self.pretend(["ctrl", "shift"], [])
        self.assertTrue(until(lambda: self.ctl.state == "on"))

    def test_with_what_this_pc_really_reports(self):
        """The real key states, plus a pretend Ctrl+Win and a key that never comes up."""
        real, held = c.user32.GetAsyncKeyState, {0xD3, 0x87}    # a drifting controller stick, and a stuck F24
        mask = c.Control._mask
        self.addCleanup(lambda: (setattr(c.user32, "GetAsyncKeyState", real), setattr(c.Control, "_mask", staticmethod(mask))))
        c.Control._mask = staticmethod(lambda: None)
        typed = []      # whether real keys were pressed meanwhile, never which ones

        def state(v):
            if v in held:
                return -0x8000
            r = real(v)
            if r & 0x8000 and v > 7 and not 0xC3 <= v <= 0xDA:
                typed.append(True)
            return r
        c.user32.GetAsyncKeyState = state
        self.begin()
        self.assertTrue(until(lambda: self.ctl.state == "on"))
        self.ctl.request("toggle")
        self.assertTrue(until(lambda: self.ctl.state == "off"))
        time.sleep(0.1)
        for extra in ({0x11, 0xA2}, {0x11, 0xA2, 0x5B}, {0x5B}, set()):
            held |= extra
            time.sleep(0.08)
            held -= extra - {0xD3, 0x87}
        if typed:
            self.skipTest("someone was typing on this PC, which rightly cancels the hotkey: run it again")
        self.assertTrue(until(lambda: self.ctl.state == "on", 1))
        self.ctl.request("toggle")
        self.assertTrue(until(lambda: self.ctl.state == "off"))
        self.ctl.request("record")
        time.sleep(0.1)
        held |= {0x11, 0xA2, 0x12, 0xA4}
        time.sleep(0.1)
        held -= {0x11, 0xA2, 0x12, 0xA4}
        self.assertTrue(until(lambda: self.told[-1] == ("hotkey", ["alt", "ctrl"]), 1), self.told)

    @unittest.skipUnless(REAL, "needs the iPad")
    def test_real_ipad(self):
        self.begin(command=c.Control.command(type("S", (), {"settings": c.load_settings()})()))
        self.assertTrue(until(lambda: self.ctl.state == "on", 8))
        for _ in range(300):
            self.ctl.on_mouse(0x200, 1, 0, 0)
            time.sleep(0.008)
        self.assertEqual(self.ctl.state, "on")
        self.assertLess(time.monotonic() - self.ctl.link.heard, 0.5)
        self.ctl.request("toggle")
        self.assertTrue(until(lambda: self.ctl.state == "off"))


if __name__ == "__main__":
    unittest.main(argv=[a for a in sys.argv if a != "ipad"], verbosity=2)
