"""Opens the real iPad Control window for a few seconds and checks the tray behaviour. Does not contact the iPad.
Its menu flashes up once near the mouse.   python test_window.py <picture.png>   (needs ffmpeg for the picture)"""
import ctypes, os, subprocess, sys, time
from pathlib import Path

os.environ["IPAD_CONTROL_COPY"] = " test"      # so it can run while the owner's copy is open
sys.path.insert(0, str(Path(__file__).parent.parent / "remote"))
import control as c

u, g = c.user32, ctypes.WinDLL("gdi32")
ctypes.windll.shcore.SetProcessDpiAwareness(2)
for f in (u.GetWindowDC, g.CreateCompatibleDC, g.CreateCompatibleBitmap, g.SelectObject):
    f.restype = ctypes.c_void_p
app = [sys.executable.replace("python.exe", "pythonw.exe"), str(Path(c.__file__))]


def until(check, seconds=6):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


def window():
    return u.FindWindowW("TkTopLevel", c.TITLE)


def visible():
    w = window()
    return bool(w and u.IsWindowVisible(ctypes.c_void_p(w)))


def picture(path):
    w = ctypes.c_void_p(window())
    r = c.wt.RECT()
    u.GetWindowRect(w, ctypes.byref(r))
    W, H = r.right - r.left, r.bottom - r.top
    dc = ctypes.c_void_p(u.GetWindowDC(w))
    mem = ctypes.c_void_p(g.CreateCompatibleDC(dc))
    bmp = ctypes.c_void_p(g.CreateCompatibleBitmap(dc, W, H))
    g.SelectObject(mem, bmp)
    u.PrintWindow(w, mem, 2)
    head = (ctypes.c_int * 10)(40, W, -H, 1 | 32 << 16)
    buf = ctypes.create_string_buffer(W * H * 4)
    g.GetDIBits(mem, bmp, 0, H, buf, head, 0)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr0", "-s", f"{W}x{H}", "-i", "-", path],
                   input=buf.raw, check=True)


assert not u.FindWindowW(c.TRAY_CLASS, None), "iPad Control is already open: close it first"
p = subprocess.Popen(app)
try:
    assert until(visible), "window did not open"
    assert until(lambda: u.FindWindowW(c.TRAY_CLASS, None)), "no tray icon"
    time.sleep(0.5)
    if len(sys.argv) > 1:
        picture(sys.argv[1])
    u.PostMessageW(window(), 0x10, 0, 0)
    assert until(lambda: not visible()) and p.poll() is None, "closing should hide it, not end it"
    print("closing hides it: ok")
    assert subprocess.Popen(app).wait(8) == 0 and until(visible), "a second start should show the first"
    print("starting it again shows the same window: ok")
    tray = u.FindWindowW(c.TRAY_CLASS, None)
    time.sleep(0.6)     # the window is still coming to the front, which would close the menu
    u.PostMessageW(tray, c.TRAY_CLICK, 0, 0x0205)
    time.sleep(0.4)
    menu = u.FindWindowW("#32768", None)
    assert menu and u.IsWindowVisible(ctypes.c_void_p(menu)), "the menu closed: was someone using the PC?"
    for vk in (0x26, 0x0D):     # up to the last item, Quit; Enter
        u.PostMessageW(tray, 0x100, vk, 0)
    assert until(lambda: p.poll() is not None), "Quit did not end it"
    print("Quit in the tray menu ends it: ok", p.returncode)
finally:
    if p.poll() is None:
        p.kill()
