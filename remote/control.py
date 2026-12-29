"""iPad Control: a hotkey hands this PC's keyboard and mouse to the iPad, and the same hotkey takes them back.

The keyboard and mouse are only intercepted while the iPad has them. Commands go through SSH to helper/pointer on the
iPad, which starts when needed and stops a minute after the last use. Standard library only.
"""
import base64, ctypes, ctypes.wintypes as wt, json, os, queue, subprocess, sys, threading, time, traceback
from pathlib import Path

DATA = Path(os.environ.get("IPAD_CONTROL_DATA") or Path(__file__).with_name("data"))
DEFAULTS = {
    "hotkey": ["ctrl", "win"],
    "speed": 1.5,               # iPad pixels for each PC pixel
    "ctrl_is_cmd": True,        # Ctrl+C on the PC keyboard is Cmd+C on the iPad
    "match_layout": True,       # type whatever character this PC's keyboard layout produces
    "clipboard": True,          # Ctrl+V pastes the PC's text on the iPad; text copied on the iPad comes back
    "host": os.environ.get("IPAD_REMOTE_HOST", ""),
    "key": os.environ.get("IPAD_REMOTE_KEY") or str(Path.home() / ".ssh" / "ipad_ed25519"),
}
KEEP_OPEN = 60      # seconds the iPad helper stays ready after use
LOST_AFTER = 1.5    # seconds without an answer before treating the connection as lost
WARN_AFTER = 1.0    # seconds to retry silently and buffer input before warning on screen
REPLAY_LIMIT = 2.0  # max seconds after a drop that buffered input may still be replayed
RETRY_EVERY = 2.0   # seconds between background reconnect attempts while guarding the PC keyboard
CLIP_LIMIT = 500_000    # bytes of text; the iPad helper has the same limit
TEST = os.environ.get("IPAD_CONTROL_TEST") == "1"   # tests only: act on marked events and leave real ones alone
TEST_MARK = 0x1BAD0
COPY = os.environ.get("IPAD_CONTROL_COPY", "")      # tests only: lets a second copy run beside the one in use
TITLE = "iPad Control" + COPY


def log(text):
    try:
        DATA.mkdir(exist_ok=True)
        with open(DATA / "control.log", "a", encoding="utf8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except OSError:
        pass


# --- keys -------------------------------------------------------------------------------------------
# PC scan code -> USB keyboard usage. Keys that are not here (volume, media) stay with the PC.
SCAN = {0x01: 41, 0x0E: 42, 0x0F: 43, 0x1C: 40, 0x39: 44, 0x0C: 45, 0x0D: 46, 0x1A: 47, 0x1B: 48, 0x2B: 50, 0x27: 51,
        0x28: 52, 0x29: 53, 0x33: 54, 0x34: 55, 0x35: 56, 0x3A: 57, 0x56: 100, 0x57: 68, 0x58: 69,
        0x1D: 224, 0x2A: 225, 0x38: 226, 0x36: 229,
        0x37: 85, 0x4A: 86, 0x4E: 87, 0x4F: 89, 0x50: 90, 0x51: 91, 0x4B: 92, 0x4C: 93, 0x4D: 94, 0x47: 95, 0x48: 96,
        0x49: 97, 0x52: 98, 0x53: 99}
SCAN.update({s: 30 + i for i, s in enumerate(range(0x02, 0x0C))})       # 1 to 0
SCAN.update({s: 58 + i for i, s in enumerate(range(0x3B, 0x45))})       # F1 to F10
for first, letters in ((0x10, "qwertyuiop"), (0x1E, "asdfghjkl"), (0x2C, "zxcvbnm")):
    SCAN.update({first + i: 4 + ord(c) - 97 for i, c in enumerate(letters)})
EXTENDED = {0x36: 229, 0x1C: 88, 0x35: 84, 0x1D: 228, 0x38: 230, 0x5B: 227, 0x5C: 231, 0x47: 74, 0x48: 82, 0x49: 75, 0x4B: 80,
            0x4D: 79, 0x4F: 77, 0x50: 81, 0x51: 78, 0x52: 73, 0x53: 76}
SWAP = {224: 227, 228: 231, 227: 224, 231: 228}     # Ctrl <-> Cmd

GROUPS = {0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl", 0x10: "shift", 0xA0: "shift", 0xA1: "shift",
          0x12: "alt", 0xA4: "alt", 0xA5: "alt", 0x5B: "win", 0x5C: "win"}
MODIFIERS = {"ctrl": 2, "alt": 1, "shift": 4, "win": 8}
MASK_KEY = 0xE8     # does nothing; tells Windows that Win was part of a combination, so Start stays shut


def made_up(scan, extended):
    """Windows invents a few key presses of its own, such as a Shift around the arrow keys."""
    return scan > 0xFF or (extended and scan == 0x2A)


def usage_for(scan, extended, ctrl_is_cmd):
    if made_up(scan, extended):
        return None
    u = (EXTENDED if extended else SCAN).get(scan)
    return SWAP.get(u, u) if ctrl_is_cmd else u


def active_layout():
    fg = user32.GetForegroundWindow()
    tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    return user32.GetKeyboardLayout(tid) or user32.GetKeyboardLayout(0)


def char_for_key(vk, scan, extended, sent_keys, hkl=None):
    """Unicode code point this key press types on the active Windows keyboard layout, or None for non-text / shortcuts."""
    if made_up(scan, extended) or set(sent_keys) & {224, 226, 227, 228, 231}:
        return None
    layout = hkl or active_layout()
    sc = scan | (0xE000 if extended else 0)
    if not vk or hkl or (not extended and scan not in range(0x47, 0x54)):
        vk = user32.MapVirtualKeyExW(sc, 3, layout) or vk
    if not vk:
        return None
    state = (ctypes.c_ubyte * 256)()
    if set(sent_keys) & {225, 229}:
        state[0x10] = state[0xA0] = 0x80
    if 230 in sent_keys:
        state[0x11] = state[0x12] = state[0xA2] = state[0xA5] = 0x80
    buf = ctypes.create_unicode_buffer(8)
    n = user32.ToUnicodeEx(vk, sc, state, buf, 8, 4, layout)
    if n > 0:
        ch = ctypes.wstring_at(buf, n)
        if len(ch) == 1 and 32 < ord(ch) != 0x7F:
            return ord(ch)
    return None


def key_name(k):
    if isinstance(k, str):
        return {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Windows"}[k]
    buf = ctypes.create_unicode_buffer(40)
    scan = user32.MapVirtualKeyW(k, 4)
    ext = 1 << 24 if scan & 0xE000 or k in range(0x21, 0x2F) else 0
    user32.GetKeyNameTextW((scan & 0xFF) << 16 | ext, buf, 40)
    return buf.value or f"key {k}"


def hotkey_name(hotkey):
    order = ["ctrl", "alt", "shift", "win"]
    return " + ".join(key_name(k) for k in sorted(hotkey, key=lambda k: order.index(k) if k in order else 9))


def hotkey_problem(hotkey):
    mods = [k for k in hotkey if k in MODIFIERS]
    keys = [k for k in hotkey if k not in MODIFIERS]
    if len(keys) > 1:
        return "Use only one ordinary key."
    if not keys and len(mods) < 2:
        return "Use at least two keys."
    if keys and not [m for m in mods if m != "shift"] and keys[0] not in {0x13, 0x91, *range(0x70, 0x88)}:
        return "Add Ctrl, Alt or Windows, so ordinary typing doesn't set it off."
    return None


class Chord:
    """Fires when exactly the hotkey's keys are pressed, then all let go, with nothing else pressed in between.
    That leaves Ctrl+Win+D and other longer shortcuts alone."""

    def __init__(self, hotkey):
        self.hot, self.armed, self.spoiled = set(hotkey), False, False

    def feed(self, down):
        if down - self.hot:
            self.spoiled, self.armed = True, False
        elif down == self.hot and not self.spoiled:
            self.armed = True
        if down:
            return False
        fire, self.armed, self.spoiled = self.armed, False, False
        return fire


# --- the connection to the iPad ----------------------------------------------------------------------
def stamp():
    """Goes before mouse commands: iOS works out how fast a finger moves from these times, not from when they arrive."""
    return f"@{time.perf_counter() * 1000:.1f} "


class Link:
    """One run of the iPad helper. Movements are added together and sent about 120 times a second."""

    def __init__(self, command, on_event, on_clip):
        self.on_event, self.on_clip, self.lines, self.lock = on_event, on_clip, [], threading.Lock()
        self.dx = self.dy = 0.0
        self.ready, self.closed, self.fast = False, False, False
        self.heard = time.monotonic()
        self.p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  bufsize=0, creationflags=subprocess.CREATE_NO_WINDOW)
        for job in (self._read, self._write, self._errors):
            threading.Thread(target=job, daemon=True).start()

    def move(self, dx, dy):
        with self.lock:
            self.dx += dx
            self.dy += dy

    def send(self, line):
        with self.lock:
            self._flush_move()
            self.lines.append(line)

    def _flush_move(self):
        if self.dx or self.dy:
            self.lines.append(f"{stamp()}m {self.dx:.2f} {self.dy:.2f}")
            self.dx = self.dy = 0.0

    def _write(self):
        last_ping = 0
        try:
            while not self.closed:
                now = time.monotonic()
                with self.lock:
                    self._flush_move()
                    # Frequent while in use: the iPad's Wi-Fi dozes between messages and gets slow.
                    if now - last_ping > (0.05 if self.fast else 1.5):
                        self.lines.append("p")
                        last_ping = now
                    out, self.lines = self.lines, []
                if out:
                    self.p.stdin.write(("\n".join(out) + "\n").encode())
                time.sleep(0.008 if self.fast else 0.05)
        except OSError:
            pass
        self.close()

    def _read(self):
        for raw in self.p.stdout:
            line = raw.decode(errors="replace").strip()
            self.heard = time.monotonic()
            if line.startswith("ready"):
                self.ready = True
                self.on_event(self, "ready")
            elif line.split(" ")[0] == "clip":      # never logged: it is whatever was copied
                self.on_clip(base64.b64decode(line[5:]).decode("utf8", "replace") or None)
            elif line != "pong":
                log("iPad: " + line)
        self.close()
        self.on_event(self, "closed")

    def _errors(self):
        for raw in self.p.stderr:
            log("ssh: " + raw.decode(errors="replace").strip())

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.p.stdin.close()    # the helper lets go of everything and stops
        except OSError:
            pass
        threading.Thread(target=self._reap, daemon=True).start()

    def _reap(self):
        try:
            self.p.wait(2)
        except subprocess.TimeoutExpired:
            self.p.kill()


# --- Windows -----------------------------------------------------------------------------------------
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)


class KeyInfo(ctypes.Structure):
    _fields_ = [("vk", wt.DWORD), ("scan", wt.DWORD), ("flags", wt.DWORD), ("time", wt.DWORD), ("extra", ctypes.c_size_t)]


class MouseInfo(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("data", wt.DWORD), ("flags", wt.DWORD), ("time", wt.DWORD), ("extra", ctypes.c_size_t)]


user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
user32.SetWindowsHookExW.restype = wt.HHOOK
user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetKeyState.argtypes, user32.GetKeyState.restype = [ctypes.c_int], ctypes.c_short
user32.GetKeyboardLayout.argtypes, user32.GetKeyboardLayout.restype = [wt.DWORD], wt.HANDLE
user32.GetForegroundWindow.argtypes, user32.GetForegroundWindow.restype = [], wt.HWND
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.MapVirtualKeyW.argtypes, user32.MapVirtualKeyW.restype = [wt.UINT, wt.UINT], wt.UINT
user32.MapVirtualKeyExW.argtypes, user32.MapVirtualKeyExW.restype = [wt.UINT, wt.UINT, wt.HANDLE], wt.UINT
user32.ToUnicodeEx.argtypes = [wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_ubyte), wt.LPWSTR, ctypes.c_int, wt.UINT, wt.HANDLE]
user32.ToUnicodeEx.restype = ctypes.c_int
user32.OpenInputDesktop.restype = wt.HANDLE
user32.CloseDesktop.argtypes = [wt.HANDLE]
kernel32.GetModuleHandleW.restype = wt.HMODULE
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]


def keys_down():
    # Not keyboard keys: mouse buttons, and 0xC3 to 0xDA, game controllers, whose drifting sticks count as held keys.
    skip = {*range(8), 0x10, 0x11, 0x12, *range(0xC3, 0xDB), MASK_KEY, 0xFF}
    return {GROUPS.get(v, v) for v in range(256) if v not in skip and user32.GetAsyncKeyState(v) & 0x8000}


def group_down(k):
    vk = {"ctrl": (0x11,), "alt": (0x12,), "shift": (0x10,), "win": (0x5B, 0x5C)}.get(k, (k,))
    return any(user32.GetAsyncKeyState(v) & 0x8000 for v in vk)


# --- clipboard ---------------------------------------------------------------------------------------
user32.OpenClipboard.argtypes = [wt.HWND]
user32.GetClipboardData.argtypes, user32.GetClipboardData.restype = [wt.UINT], wt.HANDLE
user32.SetClipboardData.argtypes, user32.SetClipboardData.restype = [wt.UINT, wt.HANDLE], wt.HANDLE
kernel32.GlobalAlloc.argtypes, kernel32.GlobalAlloc.restype = [wt.UINT, ctypes.c_size_t], wt.HANDLE
kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [wt.HANDLE], ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = kernel32.GlobalFree.argtypes = [wt.HANDLE]
kernel32.GlobalSize.argtypes, kernel32.GlobalSize.restype = [wt.HANDLE], ctypes.c_size_t


def open_clipboard(hwnd=None):
    for _ in range(15):         # another program may be using it for a moment
        if user32.OpenClipboard(hwnd):
            return
        time.sleep(0.02)
    raise OSError("the clipboard is busy")


def read_clipboard():
    """The text on the PC's clipboard, or None if it holds something else."""
    if not user32.IsClipboardFormatAvailable(13):
        return None
    open_clipboard()
    try:
        h = user32.GetClipboardData(13)
        p = h and kernel32.GlobalLock(h)
        if not p:
            return None
        raw = ctypes.string_at(p, kernel32.GlobalSize(h) & ~1)
        kernel32.GlobalUnlock(h)
        return raw.decode("utf-16-le", "replace").split("\0")[0].replace("\r\n", "\n") or None
    finally:
        user32.CloseClipboard()


def write_clipboard(text):
    raw = (text.replace("\r\n", "\n").replace("\n", "\r\n") + "\0").encode("utf-16-le", "replace")
    # Windows wants an owner window. It goes again at once, so no program ever waits for it to answer.
    hwnd = user32.CreateWindowExW(0, "STATIC", "", 0, 0, 0, 0, 0, -3, None, None, None)
    try:
        open_clipboard(hwnd)
        try:
            user32.EmptyClipboard()
            h = kernel32.GlobalAlloc(2, len(raw))
            ctypes.memmove(kernel32.GlobalLock(h), raw, len(raw))
            kernel32.GlobalUnlock(h)
            if not user32.SetClipboardData(13, h):
                kernel32.GlobalFree(h)
                raise OSError("Windows refused the text")
        finally:
            user32.CloseClipboard()
    finally:
        user32.DestroyWindow(hwnd)


class Clipboard(threading.Thread):
    """Has the PC's text ready while the iPad is being controlled, so pasting never holds up the keyboard. Nothing is
    sent until Ctrl+V. Whichever side was copied on last is what gets pasted."""

    def __init__(self):
        super().__init__(daemon=True)
        self.lock, self.wake, self.active = threading.Lock(), threading.Event(), False
        self.text = self.seen = self.shared = None      # seen, shared: Windows' count of clipboard changes
        self.incoming = queue.Queue()

    def use(self, on):
        self.active = on
        self.wake.set()

    def from_ipad(self, text):
        self.incoming.put(text)
        self.wake.set()

    def for_paste(self):
        """The command to send before Cmd+V, None if the iPad's own clipboard should be pasted, False if too long."""
        with self.lock:
            if self.text is None or self.seen == self.shared:
                return None
            raw = self.text.encode("utf8", "replace")
            if len(raw) > CLIP_LIMIT:
                return False
            self.shared = self.seen
            return "clip " + base64.b64encode(raw).decode()

    def run(self):
        while True:
            self.wake.wait(0.15 if self.active else None)
            self.wake.clear()
            try:
                self._step()
            except Exception as e:
                log(f"clipboard: {type(e).__name__} {e}")
                time.sleep(0.5)

    def _step(self):
        while not self.incoming.empty():
            text = self.incoming.get()
            if text and text != self.text:
                write_clipboard(text)
            with self.lock:
                self.seen = self.shared = user32.GetClipboardSequenceNumber()
                self.text = text or self.text
        if not self.active:
            with self.lock:
                self.text = self.seen = None
        elif (n := user32.GetClipboardSequenceNumber()) != self.seen:
            text = read_clipboard()
            with self.lock:
                self.text, self.seen = text, n


class Keyboard:
    """Turns PC keys into iPad keys, and remembers what is held."""

    def __init__(self, settings, clipboard, send):
        self.settings, self.clipboard, self.send = settings, clipboard, send
        self.sent = {}      # key on the PC -> what the iPad was told

    def key(self, u, up, char_code=None):
        """False if this was a paste of more text than the iPad takes."""
        if up:
            for k in reversed(self.sent.pop(u, [u])):
                self.send(f"k {k} 0")
        elif u not in self.sent:                # the iPad does its own repeating
            if u == 25 and self.sent.keys() & {227, 231} and self.settings["clipboard"]:      # Cmd+V
                clip = self.clipboard.for_paste()
                if clip is False:
                    return False
                if clip:
                    self.send(clip)
            self.sent[u] = [u]
            if (char_code and 32 < char_code != 0x7F and u < 224
                    and self.settings.get("match_layout", True)
                    and not (self.sent.keys() & {224, 226, 227, 228, 231})):
                self.send(f"c {u} {char_code}")
            else:
                self.send(f"k {u} 1")
        return True

    def release(self):
        for u in list(self.sent):
            self.key(u, True)


class Control(threading.Thread):
    """Watches for the hotkey and owns the keyboard and mouse hooks. Everything here runs on this one thread,
    except request(), which any thread may use."""

    def __init__(self, settings, tell):
        super().__init__(daemon=True)
        self.settings, self.tell = settings, tell   # tell(state, text) reports to the window
        self.requests = queue.Queue()
        self.link, self.state = None, "off"         # off, connecting, on, reconnecting, stopping
        self.hooks, self.idle_since = [], 0
        self.lost_at = self.reconnect_started = self.next_retry = 0.0
        self.pending, self.buffering, self.warned = [], False, False
        self.pending_dx = self.pending_dy = 0.0
        self.recording = None
        self.stuck = set()      # ordinary keys that were already down before the hotkey was touched
        self.running = True
        self.key_proc, self.mouse_proc = HOOKPROC(self._key_hook), HOOKPROC(self._mouse_hook)
        self.registered = False
        self.use_hotkey(settings["hotkey"])
        self.clipboard = Clipboard()
        self.clipboard.start()

    def command(self):
        s = self.settings
        return s.get("command") or [
            r"C:\Windows\System32\OpenSSH\ssh.exe", "-T", "-i", s["key"], "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
            s["host"], "exec /var/root/ipad-remote/pointer"]

    def request(self, what, value=None):
        self.requests.put((what, value))

    def use_hotkey(self, hotkey):
        self.hot = set(hotkey)
        self.chord, self.live_chord = Chord(hotkey), Chord(hotkey)
        self.plain = [k for k in hotkey if k not in MODIFIERS]     # empty for a modifiers-only hotkey

    # --- hotkey while the PC has its keyboard
    def _register(self, on):
        if self.registered:
            user32.UnregisterHotKey(None, 1)
            self.registered = False
        if on and self.plain:
            mods = sum(MODIFIERS[k] for k in self.hot if k in MODIFIERS)
            self.registered = bool(user32.RegisterHotKey(None, 1, mods | 0x4000, self.plain[0]))
            if not self.registered:
                self.tell("problem", f"Another program already uses {hotkey_name(self.hot)}. Choose a different hotkey.")

    def _watch(self):
        if self.recording is not None:
            down = keys_down() - self.stuck
            if down:
                if "win" in down and "win" not in self.recording:
                    self._mask()
                self.recording |= down
            elif self.recording:
                hotkey, self.recording = self.recording, None
                self._recorded(hotkey)
            return
        if self.plain:
            return
        down = set()
        if any(group_down(k) for k in self.hot):
            down = keys_down()
            if self.stuck is None:
                self.stuck = {k for k in down if k not in MODIFIERS}
            down -= self.stuck
        else:
            self.stuck = None
        was = self.chord.armed
        if self.chord.feed(down):
            self.toggle()
        elif self.chord.armed and not was and "win" in self.hot:
            self._mask()

    @staticmethod
    def _mask():
        user32.keybd_event(MASK_KEY, 0, 0, 0)
        user32.keybd_event(MASK_KEY, 0, 2, 0)

    def _recorded(self, hotkey):
        problem = hotkey_problem(hotkey)
        if not problem:
            self.use_hotkey(hotkey)
            self.tell("hotkey", sorted(hotkey, key=str))
        self._register(True)
        if problem:
            self.tell("problem", problem)

    # --- switching
    def toggle(self):
        self.stop() if self.state in ("on", "connecting", "reconnecting") else self.start_control()

    def start_control(self):
        if self.state != "off":
            return
        if not self.settings.get("command") and not self.settings.get("host", "").strip():
            self.tell("problem", "Enter your iPad's SSH address (for example root@192.168.1.50) first.")
            return
        if self.link and not self.link.closed and self.link.ready:
            self._take()
            return
        self.state, self.started = "connecting", time.monotonic()
        self.tell("connecting", "Connecting to the iPad…")
        try:
            self.link = Link(self.command(), lambda link, what: self.request(what, link), self.clipboard.from_ipad)
        except OSError as e:
            log(f"could not start ssh: {e}")
            self.state = "off"
            self.tell("problem", "Could not start the connection to the iPad.")

    def _send(self, line):
        if self.state == "on" and self.link and not self.link.closed:
            self.link.send(line)
        elif self.state == "reconnecting" and (self.buffering or self.pending) and len(self.pending) < 256:
            self._flush_pending_move()
            self.pending.append(line)

    def _flush_pending_move(self):
        if self.pending_dx or self.pending_dy:
            self.pending.append(f"{stamp()}m {self.pending_dx:.2f} {self.pending_dy:.2f}")
            self.pending_dx = self.pending_dy = 0.0

    def _take(self):
        self.held_before = keys_down()
        self.pending, self.buffering, self.warned = [], False, False
        self.pending_dx = self.pending_dy = 0.0
        self.down, self.keyboard = set(), Keyboard(self.settings, self.clipboard, self._send)
        self.live_chord = Chord(self.hot)
        self.link.fast, self.link.heard = True, time.monotonic()
        self.saved_cursor = wt.POINT()
        user32.GetCursorPos(ctypes.byref(self.saved_cursor))
        if not TEST:    # the pointer waits mid-screen, so movement is never cut short by an edge
            user32.SetCursorPos(user32.GetSystemMetrics(0) // 2, user32.GetSystemMetrics(1) // 2)
        module = kernel32.GetModuleHandleW(None)
        self.hooks = [h for h in (user32.SetWindowsHookExW(13, self.key_proc, module, 0),
                                  user32.SetWindowsHookExW(14, self.mouse_proc, module, 0)) if h]
        self.state = "on"
        if len(self.hooks) < 2:
            log(f"hooks refused: {ctypes.get_last_error()}")
            self.stop("Windows would not hand over the keyboard and mouse.")
            return
        self.link.send(f"share {int(self.settings['clipboard'])}")
        self.link.send("show")
        self.clipboard.use(self.settings["clipboard"])
        self.tell("on", None)

    def _lose(self):
        """Keep the PC hooks engaged so interrupted typing never leaks into a PC window; try reconnecting at once."""
        if self.link:
            link, self.link = self.link, None
            link.close()
        now = time.monotonic()
        self.state, self.lost_at = "reconnecting", now
        self.buffering, self.warned = True, False
        mods = {u: ks for u, ks in self.keyboard.sent.items() if u >= 224}
        self.keyboard.sent = mods
        self.pending = [f"k {k} 1" for ks in mods.values() for k in ks]
        self.pending_dx = self.pending_dy = 0.0
        self.clipboard.use(False)
        self._try_reconnect(now)

    def _try_reconnect(self, now):
        if self.state != "reconnecting" or self.link is not None:
            return
        try:
            self.link = Link(self.command(), lambda link, what: self.request(what, link), self.clipboard.from_ipad)
            self.reconnect_started = now
        except OSError as e:
            log(f"could not start ssh: {e}")
            self.link = None
            self.next_retry = now + (0.25 if now - self.lost_at < WARN_AFTER else RETRY_EVERY)

    def _resume(self):
        now = time.monotonic()
        self.link.fast, self.link.heard = True, now
        self.state = "on"
        self.link.send(f"share {int(self.settings['clipboard'])}")
        self.link.send("show")
        self.clipboard.use(self.settings["clipboard"])
        if now - self.lost_at <= REPLAY_LIMIT:
            self._flush_pending_move()
            for line in self.pending:
                self.link.send(line)
        else:
            mods = {u: ks for u, ks in self.keyboard.sent.items() if u >= 224}
            self.keyboard.sent = mods
            for ks in mods.values():
                for k in ks:
                    self.link.send(f"k {k} 1")
        self.pending, self.buffering, self.warned = [], False, False
        self.pending_dx = self.pending_dy = 0.0
        self.tell("on", None)

    def stop(self, problem=None, wait_for_keys=False):
        was, self.state = self.state, "off"
        self.pending, self.buffering, self.warned = [], False, False
        self.pending_dx = self.pending_dy = 0.0
        if self.link and not self.link.closed:
            if was in ("connecting", "reconnecting"):
                self.link.close()
                self.link = None
            else:
                self.link.send("hide")
                self.link.fast = False
        self.clipboard.use(False)
        self.idle_since = time.monotonic()
        if was in ("on", "reconnecting") and wait_for_keys and self.down:
            self.state = "stopping"     # swallow the hotkey's own keys until they are let go
        else:
            self._unhook()
        self.tell("problem" if problem else "off", problem)

    def _unhook(self):
        if not self.hooks:
            return
        for h in self.hooks:
            user32.UnhookWindowsHookEx(h)
        self.hooks = []
        if not TEST:
            user32.SetCursorPos(self.saved_cursor.x, self.saved_cursor.y)

    # --- while the iPad has the keyboard and mouse
    def on_key(self, vk, scan, extended, up):
        """True if the PC should not see this key."""
        group = GROUPS.get(vk, vk)
        if up and group in self.held_before:    # it was pressed before the switch, so Windows is waiting for this
            self.held_before.discard(group)
            return False
        (self.down.discard if up else self.down.add)(group)
        if self.state == "stopping":
            if not self.down:
                self.request("unhook")
            return True
        if self.plain:
            if not up and self.down == self.hot:
                self.request("stop_wait")
                return True
        elif self.live_chord.feed(set(self.down)):
            self.request("stop")
        u = usage_for(scan, extended, self.settings["ctrl_is_cmd"])
        if u is None:
            self.down.discard(group)
            return made_up(scan, extended)
        if self.state == "reconnecting" and not self.buffering:
            if not up and u < 224:
                return True
            if up and u not in self.keyboard.sent:
                return True
        cp = char_for_key(vk, scan, extended, self.keyboard.sent.keys()) if not up and self.settings.get("match_layout", True) else None
        if not self.keyboard.key(u, up, cp):
            self.tell("note", "That text is too long to paste on the iPad")
        return True

    def on_mouse(self, message, dx, dy, data):
        if self.state not in ("on", "reconnecting"):
            return True
        if self.state == "reconnecting" and not self.buffering:
            return True
        high = ctypes.c_short(data >> 16).value
        if message == 0x200:
            if dx or dy:
                s = self.settings["speed"]
                if self.state == "on":
                    self.link.move(dx * s, dy * s)
                else:
                    self.pending_dx += dx * s
                    self.pending_dy += dy * s
        elif message in (0x201, 0x202):
            self._send(f"{stamp()}b {int(message == 0x201)}")
        elif message == 0x204 or (message == 0x20B and high == 1):      # right, or the side Back button
            self._send("back")
        elif message in (0x207, 0x208):                                 # middle
            self._send(f"home {int(message == 0x207)}")
        elif message == 0x20A:
            self._send(f"w 0 {high:g}")                                 # 120 for each click of the wheel
        elif message == 0x20E:
            self._send(f"w {-high:g} 0")
        return True

    def _key_hook(self, code, w, l):
        try:
            if code == 0:
                k = ctypes.cast(l, ctypes.POINTER(KeyInfo)).contents
                if not TEST or k.extra == TEST_MARK:
                    if self.on_key(k.vk, k.scan, bool(k.flags & 1), bool(k.flags & 0x80)):
                        return 1
        except Exception:
            log(traceback.format_exc())
            self.request("stop")
        return user32.CallNextHookEx(None, code, w, l)

    def _mouse_hook(self, code, w, l):
        try:
            if code == 0:
                m = ctypes.cast(l, ctypes.POINTER(MouseInfo)).contents
                if not TEST or m.extra == TEST_MARK:
                    at = wt.POINT()
                    user32.GetCursorPos(ctypes.byref(at))
                    if self.on_mouse(w, m.pt.x - at.x, m.pt.y - at.y, m.data):
                        return 1
        except Exception:
            log(traceback.format_exc())
            self.request("stop")
        return user32.CallNextHookEx(None, code, w, l)

    # --- the loop
    def _handle(self, what, value):
        if what == "ready" and value is self.link:
            if self.state == "connecting":
                self._take()
            elif self.state == "reconnecting":
                self._resume()
        elif what == "closed" and value is self.link:
            self.link = None
            if self.state == "connecting":
                self.stop("Can't reach the iPad. Is it awake, on Wi-Fi and jailbroken?")
            elif self.state == "on":
                self._lose()
            elif self.state == "reconnecting":
                now = time.monotonic()
                self.next_retry = now + (0.25 if now - self.lost_at < WARN_AFTER else RETRY_EVERY)
        elif what == "toggle":
            self.toggle()
        elif what == "stop" and self.state in ("on", "connecting", "reconnecting"):
            self.stop()
        elif what == "stop_wait" and self.state in ("on", "reconnecting"):
            self.stop(wait_for_keys=True)
        elif what == "unhook" and self.state == "stopping":
            self.state = "off"
            self._unhook()
        elif what == "record" and self.state == "off":
            self._register(False)
            self.recording, self.stuck = set(), {k for k in keys_down() if k not in MODIFIERS}
        elif what == "reset_link":
            if self.state == "off" and self.link:
                self.link.close()
                self.link = None
        elif what == "quit":
            self.running = False

    def run(self):
        try:
            self._loop()
        except Exception:
            log(traceback.format_exc())
        finally:
            self._unhook()
            self._register(False)
            if self.link:
                self.link.close()

    def _loop(self):
        self._register(True)
        msg, desktop_check = wt.MSG(), 0
        while self.running:
            user32.MsgWaitForMultipleObjects(0, None, False, 5 if self.state == "on" else 15, 0x04FF)
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == 0x312:
                    self.toggle()
            while True:
                try:
                    self._handle(*self.requests.get_nowait())
                except queue.Empty:
                    break
            now = time.monotonic()
            if self.state == "off":
                if self.link and now - self.idle_since > KEEP_OPEN:
                    self.link.close()
                    self.link = None
                self._watch()       # last: it may open a new connection
            elif self.state == "connecting":
                if now - self.started > 8:
                    self.stop("The iPad did not answer.")
            elif self.state == "on":
                if now - self.link.heard > LOST_AFTER:
                    self._lose()
                elif now - desktop_check > 0.25:    # Ctrl+Alt+Del, a lock or an admin prompt: hand everything back
                    desktop_check = now
                    d = user32.OpenInputDesktop(0, False, 0x100)
                    if d:
                        user32.CloseDesktop(d)
                    else:
                        self.stop()
            elif self.state == "reconnecting":
                if now - desktop_check > 0.25:
                    desktop_check = now
                    d = user32.OpenInputDesktop(0, False, 0x100)
                    if d:
                        user32.CloseDesktop(d)
                    else:
                        self.stop()
                        continue
                if self.buffering and now - self.lost_at >= WARN_AFTER:
                    self.buffering = False
                if not self.warned and now - self.lost_at >= WARN_AFTER:
                    self.warned = True
                    log("Lost the connection to the iPad; keeping PC keyboard locked while reconnecting.")
                    self.tell("lost", None)
                if self.pending and now - self.lost_at >= REPLAY_LIMIT:
                    self.pending = []
                    self.pending_dx = self.pending_dy = 0.0
                if self.link and now - self.reconnect_started > 6:
                    link, self.link = self.link, None
                    link.close()
                    self.next_retry = now + RETRY_EVERY
                elif self.link is None and now >= self.next_retry:
                    self._try_reconnect(now)


# --- tray icon ---------------------------------------------------------------------------------------
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
TRAY_CLASS, TRAY_CLICK, TRAY_OPEN, TRAY_QUIT = "iPadControlTray" + COPY, 0x8001, 0x8002, 0x8003


class WindowClass(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("proc", WNDPROC), ("extra1", ctypes.c_int), ("extra2", ctypes.c_int),
                ("instance", wt.HINSTANCE), ("icon", wt.HICON), ("cursor", wt.HANDLE), ("brush", wt.HBRUSH),
                ("menu", wt.LPCWSTR), ("name", wt.LPCWSTR)]


class NotifyIcon(ctypes.Structure):
    _fields_ = [("size", wt.DWORD), ("hwnd", wt.HWND), ("id", wt.UINT), ("flags", wt.UINT), ("message", wt.UINT),
                ("icon", wt.HICON), ("tip", wt.WCHAR * 128), ("state", wt.DWORD), ("state_mask", wt.DWORD),
                ("info", wt.WCHAR * 256), ("version", wt.UINT), ("info_title", wt.WCHAR * 64),
                ("info_flags", wt.DWORD), ("guid", ctypes.c_byte * 16), ("balloon_icon", wt.HICON)]


user32.DefWindowProcW.argtypes, user32.DefWindowProcW.restype = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], LRESULT
user32.RegisterClassW.argtypes = [ctypes.POINTER(WindowClass)]
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD] + [ctypes.c_int] * 4 + [
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
user32.CreateWindowExW.restype = wt.HWND
user32.FindWindowW.argtypes, user32.FindWindowW.restype = [wt.LPCWSTR, wt.LPCWSTR], wt.HWND
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.DestroyWindow.argtypes = [wt.HWND]
user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
user32.LoadImageW.restype = wt.HANDLE
user32.LoadIconW.argtypes, user32.LoadIconW.restype = [wt.HINSTANCE, ctypes.c_void_p], wt.HICON
user32.CreatePopupMenu.restype = wt.HMENU
user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
user32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID]
user32.DestroyMenu.argtypes = [wt.HMENU]
shell32 = ctypes.WinDLL("shell32")
shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NotifyIcon)]


class Tray(threading.Thread):
    """The icon by the clock. choose("open" | "switch" | "quit") is called on this thread."""

    def __init__(self, icon, choose):
        super().__init__(daemon=True)
        self.icon_file, self.choose, self.proc = icon, choose, WNDPROC(self._message)
        self.hwnd, self.shown = None, False

    def run(self):
        try:
            module = kernel32.GetModuleHandleW(None)
            cls = WindowClass(proc=self.proc, instance=module, name=TRAY_CLASS)
            user32.RegisterClassW(ctypes.byref(cls))
            self.restarted = user32.RegisterWindowMessageW("TaskbarCreated")
            self.hwnd = user32.CreateWindowExW(0, TRAY_CLASS, "", 0, 0, 0, 0, 0, None, None, module, None)
            icon = user32.LoadImageW(None, str(self.icon_file), 1, 0, 0, 0x10 | 0x40) or user32.LoadIconW(None, 32512)
            self.data = NotifyIcon(size=ctypes.sizeof(NotifyIcon), hwnd=self.hwnd, id=1, flags=7, message=TRAY_CLICK,
                                   icon=icon, tip=TITLE)
            self._add()
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            log(traceback.format_exc())
        finally:
            self.shown = False

    def _add(self):
        self.shown = bool(shell32.Shell_NotifyIconW(0, ctypes.byref(self.data)))

    def close(self):
        if self.hwnd:
            user32.PostMessageW(self.hwnd, TRAY_QUIT, 0, 0)
            self.join(2)

    def _menu(self):
        menu = user32.CreatePopupMenu()
        for n, text in ((1, "Open"), (2, "Control the iPad"), (3, "Quit")):
            user32.AppendMenuW(menu, 0x1000 if n == 1 else 0, n, text)     # Open is the double-click choice
        at = wt.POINT()
        user32.GetCursorPos(ctypes.byref(at))
        user32.SetForegroundWindow(self.hwnd)       # or the menu would not close when you click elsewhere
        n = user32.TrackPopupMenu(menu, 0x0182, at.x, at.y, 0, self.hwnd, None)
        user32.DestroyMenu(menu)
        if n:
            self.choose({1: "open", 2: "switch", 3: "quit"}[n])

    def _message(self, hwnd, message, w, l):
        if message == TRAY_CLICK:
            if l == 0x0202:
                self.choose("open")
            elif l == 0x0205:
                self._menu()
            return 0
        if message == TRAY_OPEN:
            self.choose("open")
            return 0
        if message == TRAY_QUIT:
            shell32.Shell_NotifyIconW(2, ctypes.byref(self.data))
            user32.DestroyWindow(hwnd)
            user32.PostQuitMessage(0)
            return 0
        if message == getattr(self, "restarted", None):     # Explorer restarted and lost the icon
            self._add()
            return 0
        return user32.DefWindowProcW(hwnd, message, w, l)


# --- window ------------------------------------------------------------------------------------------
def load_settings():
    s = dict(DEFAULTS)
    try:
        s.update(json.loads((DATA / "settings.json").read_text("utf8")))
    except (OSError, ValueError):
        pass
    if hotkey_problem(s["hotkey"]):
        s["hotkey"] = DEFAULTS["hotkey"]
    return s


def save_settings(s):
    DATA.mkdir(exist_ok=True)
    changed = {k: v for k, v in s.items() if v != DEFAULTS.get(k)}
    (DATA / "settings.json").write_text(json.dumps(changed, indent=1), "utf8")


def main():
    import tkinter as tk
    from tkinter import filedialog, ttk
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    kernel32.CreateMutexW(None, False, "iPadControl" + COPY)
    if ctypes.get_last_error() == 183:
        user32.PostMessageW(user32.FindWindowW(TRAY_CLASS, None), TRAY_OPEN, 0, 0)     # show the one already running
        return
    settings, news = load_settings(), queue.Queue()
    control = Control(settings, lambda state, text: news.put((state, text)))

    root = tk.Tk()
    if "--tray" in sys.argv:
        root.withdraw()
    root.title(TITLE)
    root.resizable(False, False)
    icon = Path(__file__).with_name("iPad.ico")
    if icon.exists():
        root.iconbitmap(str(icon))
    tray = Tray(icon, lambda what: news.put(("tray", what)))
    box = ttk.Frame(root, padding=18)
    box.grid()
    status = ttk.Label(box, font=("Segoe UI", 12, "bold"), wraplength=470)
    status.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))
    ttk.Label(box, text="iPad SSH").grid(row=1, column=0, sticky="w", padx=(0, 16), pady=(0, 6))
    host_var = tk.StringVar(value=settings["host"])
    ttk.Entry(box, textvariable=host_var, width=32).grid(row=1, column=1, columnspan=2, sticky="we", pady=(0, 6))
    ttk.Label(box, text="SSH key").grid(row=2, column=0, sticky="w", padx=(0, 16), pady=(0, 10))
    key_var = tk.StringVar(value=settings["key"])
    ttk.Entry(box, textvariable=key_var, width=30).grid(row=2, column=1, sticky="we", padx=(0, 6), pady=(0, 10))
    browse = ttk.Button(box, text="Browse…")
    browse.grid(row=2, column=2, pady=(0, 10))
    ttk.Label(box, text="Hotkey").grid(row=3, column=0, sticky="w", padx=(0, 16))
    hot = ttk.Label(box, width=26)
    hot.grid(row=3, column=1, sticky="w")
    change = ttk.Button(box, text="Change")
    change.grid(row=3, column=2)
    ttk.Label(box, text="Pointer speed").grid(row=4, column=0, sticky="w", pady=10)
    speed = ttk.Scale(box, from_=0.5, to=4, value=settings["speed"], length=200)
    speed.grid(row=4, column=1, columnspan=2, sticky="we")
    cmd = tk.BooleanVar(value=settings["ctrl_is_cmd"])
    ttk.Checkbutton(box, text="Ctrl works as the iPad's Cmd key (Ctrl+C copies)", variable=cmd,
                    command=lambda: keep("ctrl_is_cmd", cmd.get())).grid(row=5, column=0, columnspan=3, sticky="w")
    layout_match = tk.BooleanVar(value=settings["match_layout"])
    ttk.Checkbutton(box, text="Match this PC's keyboard layout on the iPad", variable=layout_match,
                    command=lambda: keep("match_layout", layout_match.get())).grid(row=6, column=0, columnspan=3, sticky="w", pady=(4, 0))
    clip = tk.BooleanVar(value=settings["clipboard"])
    ttk.Checkbutton(box, text="Share copied text (Ctrl+V pastes the PC's text on the iPad)", variable=clip,
                    command=lambda: keep("clipboard", clip.get())).grid(row=7, column=0, columnspan=3, sticky="w", pady=(4, 0))
    ttk.Label(box, foreground="#555", justify="left", text="Left: tap or drag    Right: Back    Middle: Home    Wheel: scroll"
              ).grid(row=8, column=0, columnspan=3, sticky="w", pady=(12, 0))

    banner = tk.Toplevel(root, bg="#1769e0")
    banner.title(TITLE + " banner")
    banner.overrideredirect(True)
    banner.attributes("-topmost", True)
    banner.withdraw()
    banner_text = tk.Label(banner, bg="#1769e0", fg="white", font=("Segoe UI", 13, "bold"), padx=22, pady=9)
    banner_text.pack()
    hide_job = None

    def keep(name, value):
        settings[name] = value
        save_settings(settings)

    def save_conn(*_):
        h, k = host_var.get().strip(), key_var.get().strip()
        if (h, k) != (settings["host"], settings["key"]):
            settings["host"], settings["key"] = h, k
            save_settings(settings)
            control.request("reset_link")
            if control.state == "off":
                ready_text()

    def pick_key():
        cur = Path(key_var.get() or (Path.home() / ".ssh"))
        start = cur.parent if cur.parent.exists() else Path.home()
        chosen = filedialog.askopenfilename(parent=root, title="Select SSH private key", initialdir=str(start))
        if chosen:
            key_var.set(chosen)

    host_var.trace_add("write", save_conn)
    key_var.trace_add("write", save_conn)
    browse["command"] = pick_key
    speed.bind("<ButtonRelease-1>", lambda e: keep("speed", round(speed.get(), 2)))

    def show_banner(text, seconds=None, alert=False):
        nonlocal hide_job
        if hide_job:
            root.after_cancel(hide_job)
            hide_job = None
        bg = "#c42b1c" if alert else "#1769e0"
        banner.configure(bg=bg)
        banner_text.configure(bg=bg, text=text)
        banner.update_idletasks()
        banner.geometry(f"+{(banner.winfo_screenwidth() - banner_text.winfo_reqwidth()) // 2}+24")
        banner.deiconify()
        if seconds:
            hide_job = root.after(int(seconds * 1000), banner.withdraw)

    def ready_text():
        name = hotkey_name(settings["hotkey"])
        hot["text"] = name
        if settings.get("command") or settings.get("host", "").strip():
            status["text"] = f"Ready. Press {name} to control the iPad."
        else:
            status["text"] = "Enter your iPad's SSH address (such as root@192.168.1.50) below."

    def record():
        change["state"] = "disabled"
        hot["text"] = "Press the new keys…"
        control.request("record")

    change["command"] = record

    def poll():
        try:
            while True:
                state, text = news.get_nowait()
                if state == "tray":
                    if text == "quit":
                        return leave()
                    if text == "switch":
                        control.request("toggle")
                    else:
                        root.deiconify()
                        root.lift()
                        root.focus_force()
                    continue
                if state == "note":
                    show_banner(text)
                    root.after(3000, lambda: control.state == "on" and news.put(("on", None)))
                    continue
                change["state"] = "normal" if state in ("off", "problem", "hotkey") else "disabled"
                if state == "on":
                    status["text"] = "Controlling the iPad."
                    show_banner(f"Controlling the iPad  ·  {hotkey_name(settings['hotkey'])} to come back")
                elif state == "lost":
                    key_txt = hotkey_name(settings["hotkey"])
                    status["text"] = f"Lost connection to the iPad (reconnecting…). PC typing stays blocked — press {key_txt} to return to the PC."
                    show_banner(f"iPad disconnected — PC typing blocked (reconnecting…)  ·  Press {key_txt} for PC", alert=True)
                elif state == "connecting":
                    status["text"] = text
                    show_banner(text)
                elif state == "hotkey":
                    keep("hotkey", text)
                    ready_text()
                else:
                    ready_text()
                    banner.withdraw()
                    if text:
                        log(text)
                        status["text"] = text
                        show_banner(text, 4)
        except queue.Empty:
            pass
        if not control.is_alive():
            status["text"] = "Something went wrong. Close this window and open it again."
        root.after(40, poll)

    def leave():
        control.request("quit")
        control.join(3)
        tray.close()
        root.destroy()

    def close():
        nonlocal told_tray
        if not tray.shown:      # no icon to come back from
            return leave()
        root.withdraw()
        if not told_tray:
            told_tray = True
            show_banner("iPad Control is still running, by the clock", 4)

    told_tray = False
    root.protocol("WM_DELETE_WINDOW", close)
    tray.start()
    ready_text()
    control.start()
    poll()
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log(traceback.format_exc())
        raise
