"""Stands in for ssh and the iPad helper: sends a test video, and writes down what it is told.
fake_ipad.py <log> <video.h264, with access unit delimiters>.   F12 turns it, F10 ends it, F9 makes it go silent."""
import os, sys, threading, time

log, units = open(sys.argv[1], "a", newline="\n"), open(sys.argv[2], "rb").read().split(b"\0\0\0\1\x09")[1:]
out, lock, state = sys.stdout.buffer, threading.Lock(), {"video": False, "got": 0, "angle": 270, "silent": False}


def say(data):
    with lock:
        if not state["silent"]:
            out.write(data)
            out.flush()


def video():
    n = 0
    while True:
        for i, unit in enumerate(units):        # the first can be decoded by itself
            while state["video"] and n - state["got"] >= 4:
                time.sleep(0.002)
            if not state["video"]:
                break
            n += 1
            body = b"\0\0\0\1\x09" + unit
            say(f"frame {n} {int(i == 0)} {len(body)} {time.monotonic():.4f}\n".encode() + body)
            time.sleep(1 / 60)
        time.sleep(0.005)


threading.Thread(target=video, daemon=True).start()
say(b"ready 270\n")
for line in sys.stdin:
    w = line.split()
    if w == ["p"]:
        say(b"pong\n")
        continue
    if w[0] == "got":
        state["got"] = max(state["got"], int(w[1]))
        continue
    log.write(f"{time.monotonic():.3f} {line}")
    log.flush()
    if w[0] == "video":
        state["video"] = w[1] != "0"
    elif w[0] == "back":
        say(b"noback\n")
    elif w == ["k", "69", "1"]:
        state["angle"] = (state["angle"] + 90) % 360
        say(f"angle {state['angle']}\n".encode())
    elif w == ["k", "67", "1"]:
        break
    elif w == ["k", "66", "1"]:
        state["silent"] = True
log.write("0 ended\n")
log.flush()
os._exit(0)
