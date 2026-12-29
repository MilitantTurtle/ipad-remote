"""iPad Screen: a window showing the iPad's own H.264 video, with the PC's mouse, keyboard and clipboard.

It talks to helper/pointer on the iPad through SSH, like control.py. screen.html draws the picture; this file carries
messages between the page and the iPad, on 127.0.0.1 only and only for our own page.
"""
import asyncio, base64, ctypes, ctypes.wintypes as wt, hashlib, os, re, secrets, socket, struct, sys, threading, time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import control as c

TITLE = "iPad Screen" + c.COPY
TOKEN = secrets.token_urlsafe(24)       # only our own page can use the connection
ALLOWED = re.compile(r"(@\d{1,12}(\.\d)? )?((t|w|video) [-\d. ]{1,40}|(got|home) \d{1,9}|back|key|release)")     # what the page may tell the iPad
QUIET = 5           # seconds without a word from the iPad before giving up


def frame(op, payload):
    n = len(payload)
    size = bytes([n]) if n < 126 else b"\x7e" + n.to_bytes(2, "big") if n < 65536 else b"\x7f" + n.to_bytes(8, "big")
    return bytes([0x80 | op]) + size + payload


async def read_message(reader):
    """The next text from the page, or None when it closes."""
    h = await reader.readexactly(2)
    n = h[1] & 127
    if n > 125:
        n = int.from_bytes(await reader.readexactly(2 if n == 126 else 8), "big")
    if n > 65536 or not h[1] & 128 or h[0] & 15 == 8:
        return None
    key, data = await reader.readexactly(4), await reader.readexactly(n)
    return bytes(b ^ key[i & 3] for i, b in enumerate(data)).decode("utf8", "replace") if h[0] & 15 == 1 else ""


async def session(reader, writer, settings, clipboard):
    """One run of the iPad helper for as long as the page stays connected."""
    say = lambda text: writer.write(frame(1, text.encode()))
    if not settings.get("command") and not settings.get("host", "").strip():
        say("gone Open iPad Control first to enter your iPad's SSH address and key.")
        writer.write(frame(8, (1000).to_bytes(2, "big")))
        return
    ipad = await asyncio.create_subprocess_exec(
        *c.Control.command(type("S", (), {"settings": settings})()), limit=1 << 21, creationflags=0x08000000,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    heard = used = time.monotonic()
    focused = True
    if sock := writer.get_extra_info("socket"):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    send = lambda line: ipad.stdin.write((line + "\n").encode())
    keyboard, errors = c.Keyboard(settings, clipboard, send), []

    async def from_ipad():
        nonlocal heard
        while raw := await ipad.stdout.readline():
            heard, line = time.monotonic(), raw.decode("utf8", "replace").strip()
            w = line.split(" ")
            if w[0] == "frame":
                data = await ipad.stdout.readexactly(int(w[3]))
                writer.write(frame(2, struct.pack(">IB", int(w[1]), int(w[2])) + data))
                await writer.drain()
            elif w[0] == "clip":        # never logged
                clipboard.from_ipad(base64.b64decode(line[5:]).decode("utf8", "replace") or None)
            elif line != "pong":
                say(line)
        return "The connection to the iPad ended."

    async def from_page():
        nonlocal used, focused
        while (text := await read_message(reader)) is not None:
            if not text.startswith("got"):
                used = time.monotonic()
            if m := re.fullmatch(r"press (\d{1,3}) ([01])(?: (\d{1,7}))?", text):
                u = int(m[1])
                cp = int(m[3]) if m[3] else None
                if not keyboard.key(c.SWAP.get(u, u) if settings["ctrl_is_cmd"] else u, m[2] == "0", cp):
                    say("note That text is too long to paste on the iPad")
            elif text in ("focus 1", "focus 0"):
                focused = text[-1] == "1"
                on = focused and settings["clipboard"]
                clipboard.use(on)
                send(f"share {int(on)}")
            elif ALLOWED.fullmatch(text):
                if text == "release":
                    keyboard.release()
                send(text)
            await ipad.stdin.drain()
        return None

    async def pings():
        while time.monotonic() - heard < (QUIET if ready() else 10):
            send("p")
            # Often while in use: the iPad's Wi-Fi dozes between messages and gets slow.
            await asyncio.sleep(0.05 if focused or time.monotonic() - used < 15 else 0.5)
        return "The iPad stopped answering."

    async def problems():
        while raw := await ipad.stderr.readline():
            errors.append(raw.decode("utf8", "replace").strip())
            c.log("screen: " + errors[-1])
        await asyncio.Event().wait()

    ready = lambda: heard != started
    started = heard
    jobs = [asyncio.create_task(j()) for j in (from_ipad, from_page, pings, problems)]
    try:
        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        t = done.pop()
        why = t.result() if not t.exception() else None if t is jobs[1] else "The connection to the iPad ended."
        if why:
            why = why if ready() else "Can't reach the iPad. Is it awake, on Wi-Fi and jailbroken?"
            c.log("screen: " + why)
            say("gone " + why)
        writer.write(frame(8, (1000).to_bytes(2, "big")))
    finally:
        clipboard.use(False)
        for j in jobs:
            j.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        ipad.stdin.close()      # the helper lets go of everything and stops
        try:
            await asyncio.wait_for(ipad.wait(), 2)
        except asyncio.TimeoutError:
            ipad.kill()


async def handle(reader, writer, origin, clipboard):
    try:
        head = (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)).decode("latin1").split("\r\n")
        method, path, _ = head[0].split(" ")
        headers = {k.strip().lower(): v.strip() for k, _, v in (h.partition(":") for h in head[1:]) if k}
        ours = method == "GET" and "http://" + headers.get("host", "") == origin
        if ours and path == f"/{TOKEN}/":
            page = (HERE / "screen.html").read_bytes()
            writer.write((f"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {len(page)}\r\n"
                          "Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nConnection: close\r\n\r\n").encode() + page)
        elif ours and path == f"/{TOKEN}/ipad" and headers.get("origin") == origin:
            key = headers["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
            writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: "
                          + base64.b64encode(hashlib.sha1(key.encode()).digest()).decode() + "\r\n\r\n").encode())
            await session(reader, writer, c.load_settings(), clipboard)
        else:
            writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
    except (asyncio.IncompleteReadError, asyncio.TimeoutError, asyncio.LimitOverrunError, OSError, KeyError, ValueError) as e:
        c.log(f"screen: {type(e).__name__} {e}")
    finally:
        try:
            await writer.drain()
            writer.close()
        except OSError:
            pass


def start_server():
    ready, box = threading.Event(), {}
    clipboard = c.Clipboard()
    clipboard.start()

    async def main():
        server = await asyncio.start_server(lambda r, w: handle(r, w, box["origin"], clipboard), "127.0.0.1", 0)
        box["origin"] = "http://127.0.0.1:%d" % server.sockets[0].getsockname()[1]
        ready.set()
        await server.serve_forever()
    threading.Thread(target=lambda: asyncio.run(main()), daemon=True).start()
    if not ready.wait(10):
        raise RuntimeError("the local connection did not start")
    return f"{box['origin']}/{TOKEN}/"


class Api:
    _window = None

    def fullscreen(self):
        self._window.toggle_fullscreen()


def main():
    c.kernel32.CreateMutexW(None, False, "iPadScreen" + c.COPY)
    if ctypes.get_last_error() == 183:      # already open: bring it to the front
        hwnd = c.user32.FindWindowW(None, TITLE)
        c.user32.ShowWindow(wt.HWND(hwnd), 9)
        c.user32.SetForegroundWindow(hwnd)
        return
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("iPadScreen")
    import webview
    if port := os.environ.get("IPAD_SCREEN_DEBUG_PORT"):    # tests only
        webview.settings["REMOTE_DEBUGGING_PORT"] = int(port)
    api = Api()
    api._window = webview.create_window(TITLE, start_server(), js_api=api, width=1100, height=860, min_size=(420, 380),
                                        background_color="#111111")
    webview.start(gui="edgechromium", icon=str(HERE / "iPad.ico"))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        c.log(f"screen could not start: {type(e).__name__} {e}")
        ctypes.windll.user32.MessageBoxW(None, f"iPad Screen could not start.\n\n{type(e).__name__}: {e}", TITLE, 0x10)
