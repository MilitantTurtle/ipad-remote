"""Drive the iPad pointer helper by hand and take pictures. Look at a picture before each tap.

    python pointer_drive.py <output folder> "show; m 100 50; wait 0.3; shot a; b 1; b 0; shot b"

`wait SECONDS`, `shot NAME` and `ping COUNT` are handled here; everything else goes to the helper.
Pictures need helper/probe on the iPad as /var/root/ipad-remote/probe, and ffmpeg on the PC.
"""
import subprocess, sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "remote"))
import control as c

settings = c.load_settings()
if not settings.get("host", "").strip():
    sys.exit("Set your iPad's SSH address in iPad Control (or IPAD_REMOTE_HOST) first.")
SSH = [r"C:\Windows\System32\OpenSSH\ssh.exe", "-T", "-i", settings["key"], "-o", "BatchMode=yes",
       "-o", "ConnectTimeout=8", settings["host"]]
out = Path(sys.argv[1])
turn = {0: "null", 90: "transpose=1", 180: "hflip,vflip", 270: "transpose=2"}
angle = 0
pong = threading.Event()

p = subprocess.Popen(SSH + ["exec /var/root/ipad-remote/pointer"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
started, ready = time.perf_counter(), threading.Event()


def listen():
    global angle
    for line in p.stdout:
        w = line.split()
        if w and w[0] in ("ready", "angle"):
            angle = int(w[1])
        if w == ["pong"]:
            pong.set()
        else:
            print("iPad:", line.strip())
        ready.set()


def say(line):
    p.stdin.write(line + "\n")
    p.stdin.flush()


def shot(name):
    r = subprocess.run(SSH + ["cd /var/root/ipad-remote && ./probe enc 1536 2048 0.3 ca s.h264 >/dev/null && cat s.h264 && rm s.h264"],
                       capture_output=True, timeout=20)
    ff = ["ffmpeg", "-v", "error", "-y", "-f", "h264", "-i", "-", "-update", "1", "-vf", turn[angle] + ",scale=iw/2:-1", str(out / f"{name}.png")]
    print("shot", name, "ok" if subprocess.run(ff, input=r.stdout).returncode == 0 else r.stderr)


threading.Thread(target=listen, daemon=True).start()
if not ready.wait(12):
    sys.exit("the helper did not start")
print(f"started in {time.perf_counter() - started:.1f} s")
alive = True


def keep_alive():
    while alive:
        time.sleep(1)
        try:
            say("p")
        except OSError:
            return


threading.Thread(target=keep_alive, daemon=True).start()
for c in filter(None, (x.strip() for x in sys.argv[2].split(";"))):
    w = c.split()
    if w[0] == "wait":
        time.sleep(float(w[1]))
    elif w[0] == "shot":
        shot(w[1])
    elif w[0] == "ping":
        t = []
        for _ in range(int(w[1])):
            pong.clear()
            a = time.perf_counter()
            say("p")
            pong.wait(2)
            t.append((time.perf_counter() - a) * 1000)
            time.sleep(0.02)
        t.sort()
        print(f"round trip: middle {t[len(t) // 2]:.1f} ms, 95% under {t[int(len(t) * .95)]:.1f} ms, worst {t[-1]:.1f} ms")
    else:
        say(c)
alive = False
p.stdin.close()
print("helper ended with", p.wait(8))
