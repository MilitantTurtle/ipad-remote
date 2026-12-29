"""Do the video's frames arrive in order? Moves the drawn pointer steadily one way (no touches) over a still screen, and
follows it in the pictures.   python order_check.py [HOW ...]     needs numpy and ffmpeg"""
import subprocess, sys, threading, time
from pathlib import Path
import numpy as np

sys.path.insert(0, str(Path(__file__).parent.parent / "remote"))
import control as c

for how in sys.argv[1:] or ["1", "2"]:
    p = subprocess.Popen(c.Control.command(type("S", (), {"settings": c.load_settings()})()), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    clip, lock, ready = [], threading.Lock(), threading.Event()

    def say(line):
        with lock:
            p.stdin.write((line + "\n").encode())
            p.stdin.flush()

    def listen():
        while line := p.stdout.readline():
            w = line.split()
            if w[0] == b"frame":
                clip.append(p.stdout.read(int(w[3])))
                try:
                    say("got " + w[1].decode())
                except (OSError, ValueError):       # closed at the end
                    return
            ready.set()
    threading.Thread(target=listen, daemon=True).start()
    ready.wait(12)
    say(f"video 1536 2048 12000 {how}")
    time.sleep(1.2)
    say("t 768 200 0")
    say("show")
    for i in range(150):
        say(f"t 768 {200 + i * 11} 0")
        time.sleep(1 / 60)
    time.sleep(0.6)
    p.stdin.close()
    p.wait(8)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "h264", "-i", "-", "-vf", "crop=100:2048:750:0,format=gray", "-vsync", "0", "-f", "rawvideo", "-"],
                         input=b"".join(clip), capture_output=True).stdout
    v = np.frombuffer(raw, np.uint8).reshape(-1, 2048, 100).astype(int)
    seen = []
    for f in v:
        rows = np.flatnonzero((abs(f - v[0]) > 60).sum(1) > 3)
        if len(rows):
            seen.append(int(rows.min()))
    steps = np.diff(seen)
    print(f"HOW {how}: {len(v)} frames, pointer seen in {len(seen)}, from {seen[0]} to {seen[-1]}, backward jumps {(steps < -4).sum()}, largest step {steps.max()}")
