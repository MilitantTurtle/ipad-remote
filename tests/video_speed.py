"""Measure the iPad's video: frames a second, delay and data rate while the wheel scrolls whatever is on screen.

    python video_speed.py [--out clip.h264] WIDTHxHEIGHTxKBIT[xHOW] ...      about 4 seconds each

The delay is from the iPad reading its screen to the last byte of that frame arriving here.
"""
import math, subprocess, sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "remote"))
import control as c

args = sys.argv[1:]
out = open(args[1], "wb") if args[:1] == ["--out"] else None
if out:
    args = args[2:]
command = c.Control.command(type("S", (), {"settings": c.load_settings()})())
p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
frames, clock, ready = [], [], threading.Event()


def say(line):
    p.stdin.write((line + "\n").encode())
    p.stdin.flush()


def listen():
    while line := p.stdout.readline():
        w = line.decode(errors="replace").split()
        if w[0] == "frame":
            data = p.stdout.read(int(w[3]))
            say("got " + w[1])
            frames.append((time.perf_counter(), float(w[4]), len(data), int(w[2]), float(w[5])))
            if out:
                out.write(data)
        elif w[0] == "time":
            clock.append((time.perf_counter(), float(w[1])))
        elif w[0] == "ready":
            ready.set()
        elif w[0] != "pong":
            print("iPad:", " ".join(w))


threading.Thread(target=listen, daemon=True).start()
if not ready.wait(12):
    sys.exit("no answer")
best = (9, 0)
for _ in range(20):             # how far apart the two clocks are, from the quickest answer
    a, n = time.perf_counter(), len(clock)
    say("time")
    while len(clock) == n:
        time.sleep(0.0005)
    b, ipad = clock[-1]
    best = min(best, (b - a, (a + b) / 2 - ipad))
offset = best[1]
print(f"clocks matched to within {best[0] * 500:.1f} ms")
for spec in args:
    say("video " + spec.replace("x", " "))
    time.sleep(0.8)
    say("t 614 410 0")          # in landscape: the left list in Settings, away from "Shut Down" on the right
    frames.clear()
    t0 = time.perf_counter()
    while (t := time.perf_counter() - t0) < 3:
        say(f"w 0 {60 * math.sin(t * 2.1):.1f}")
        time.sleep(0.016)
    f = list(frames)
    gaps = sorted(b[0] - a[0] for a, b in zip(f, f[1:]))
    late = sorted(a - b - offset for a, b, *_ in f)
    print(f"{spec}: {len(f) / 3:.1f} fps, gap middle {gaps[len(gaps) // 2] * 1000:.0f} 95% {gaps[int(len(gaps) * .95)] * 1000:.0f} "
          f"worst {gaps[-1] * 1000:.0f} ms, delay middle {late[len(late) // 2] * 1000:.0f} 95% {late[int(len(late) * .95)] * 1000:.0f} ms, "
          f"{sum(x[2] for x in f) * 8 / 3e6:.1f} Mbit/s, largest {max(x[2] for x in f) // 1024} KB, reading {sorted(x[4] for x in f)[len(f) // 2]:.0f} ms, "
          f"95% {sorted(x[4] for x in f)[int(len(f) * .95)]:.0f}")
    say("video 0 0 0")
    time.sleep(0.6)
p.stdin.close()
print("helper ended with", p.wait(8))
