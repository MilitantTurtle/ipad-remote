"""How smoothly the iPad itself draws during a sideways drag, with and without video.  Needs the probe on the iPad.
    python drag_speed.py off 1536x2048x12000 768x1024x5000 ...       about 4 seconds each; look at the iPad's screen first"""
import math, subprocess, sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "remote"))
import control as c

command = c.Control.command(type("S", (), {"settings": c.load_settings()})())
p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
frames, reads, ready, lock = [], [], threading.Event(), threading.Lock()


def say(line):
    with lock:
        p.stdin.write((line + "\n").encode())
        p.stdin.flush()


def listen():
    while line := p.stdout.readline():
        w = line.split()
        if w[0] == b"frame":
            p.stdout.read(int(w[3]))
            say("got " + w[1].decode())
            frames.append(time.perf_counter())
            reads.append(float(w[5]))
        elif w[0] == b"ready":
            ready.set()


threading.Thread(target=listen, daemon=True).start()
ready.wait(12)
for spec in sys.argv[1:]:
    say("video 0 0 0" if spec == "off" else "video " + spec.replace("x", " "))
    time.sleep(0.6)
    count = subprocess.Popen(command[:-1] + ["/var/root/ipad-remote/probe counter 2.5 0"], stdout=subprocess.PIPE, text=True)
    frames.clear()
    reads.clear()
    t0 = time.perf_counter()
    while (t := time.perf_counter() - t0) < 3.2:        # one held finger, across half the screen and back
        say(f"t 768 {1100 + 500 * math.cos(t * 3):.0f} 1")
        time.sleep(1 / 60)
    n, gaps = len(frames), sorted(b - a for a, b in zip(frames, frames[1:])) or [0]
    say("t 768 1600 0")
    said = [l for l in count.communicate()[0].splitlines() if l.startswith("RESULT")][0]
    print(f"{spec}: iPad drew {said.split(' in ')[0].split('up ')[1]}, video {n / 3.2:.1f} a second, "
          f"gap middle {gaps[len(gaps) // 2] * 1000:.0f} 95% {gaps[int(len(gaps) * .95)] * 1000:.0f} worst {gaps[-1] * 1000:.0f} ms, "
          f"reading {(sorted(reads) or [0])[len(reads) // 2]:.0f} ms")
    time.sleep(0.8)
p.stdin.close()
p.wait(8)
