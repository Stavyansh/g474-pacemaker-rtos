"""Stage 2 board check: VVI pacing logic, timing measured by the board itself.

Run with the board flashed:  python3 tools/vvi_check.py [/dev/ttyACM0]
All times come from the board's 1 MHz timer, so USB jitter only affects when
beats arrive, not how pacing is measured.
"""
import sys, time, threading, statistics, serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "/dev/ttyACM0"
s = serial.Serial(PORT, 921600, timeout=0.1)

markers = []            # (kind, t_us, extra)
replies = []
lock = threading.Lock()
stop = False

def reader():
    buf = b""
    while not stop:
        buf += s.read(4096)
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            p = line.decode(errors="replace").split()
            if not p:
                continue
            with lock:
                if p[0] == "M":
                    markers.append((p[1], int(p[2]), int(p[3])))
                elif p[0] == "R":
                    replies.append(" ".join(p[1:]))

threading.Thread(target=reader, daemon=True).start()

def cmd(c):
    with lock:
        n = len(replies)
    s.write(f"#{c}\n".encode())
    end = time.time() + 1
    while time.time() < end:
        with lock:
            if len(replies) > n:
                return replies[n]
        time.sleep(0.01)
    return None

def window(seconds, beat_ms=None):
    """Clear markers, optionally send V beats every beat_ms, return markers."""
    with lock:
        markers.clear()
    end = time.perf_counter() + seconds
    nxt = time.perf_counter()
    while time.perf_counter() < end:
        if beat_ms and time.perf_counter() >= nxt:
            s.write(b"V")
            nxt += beat_ms / 1000
        time.sleep(0.0005)
    time.sleep(0.05)
    with lock:
        return list(markers)

results = []
def check(name, ok, detail):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")

cmd("mode vvi"); cmd("lrl 60"); cmd("vrp 250"); cmd("magnet 0"); cmd("reset")
time.sleep(1.2)

# T1: no heartbeat -> pace every 1000 ms
m = window(6)
vp = [t for k, t, _ in m if k == "VP"]
gaps = [(b - a) / 1000 for a, b in zip(vp, vp[1:])]
errs = [e for k, _, e in m if k == "VP"]
check("T1 no heartbeat, LRL 60", len(vp) >= 5 and all(abs(g - 1000) < 1 for g in gaps),
      f"{len(vp)} paces, interval {min(gaps):.3f}-{max(gaps):.3f} ms, pace error max {max(errs)} us")

# T2: heart at 80 bpm -> fully inhibited
m = window(8, beat_ms=750)
vp = [t for k, t, _ in m if k == "VP"]
vs = [x for x in m if x[0] == "VS"]
lat = [e for k, _, e in m if k == "VS"]
check("T2 heart 80 bpm", len(vp) <= 1 and len(vs) >= 9,
      f"{len(vs)} senses, {len(vp)} paces (<=1 allowed at the start), sense->logic latency max {max(lat)} us")

# T3: heart at 40 bpm -> pace 1000 ms after each beat
m = window(9, beat_ms=1500)
ev = [(k, t) for k, t, _ in m if k in ("VS", "VP")]
pace_after_sense = [(t2 - t1) / 1000 for (k1, t1), (k2, t2) in zip(ev, ev[1:]) if k1 == "VS" and k2 == "VP"]
check("T3 heart 40 bpm", len(pace_after_sense) >= 4 and all(abs(d - 1000) < 1 for d in pace_after_sense),
      f"{len(pace_after_sense)} sense->pace intervals, {min(pace_after_sense):.3f}-{max(pace_after_sense):.3f} ms")

# T4: a beat 100 ms after a pace falls in the refractory period -> ignored
with lock:
    markers.clear()
t0 = time.time()
while time.time() - t0 < 3:
    with lock:
        got = any(k == "VP" for k, _, _ in markers)
    if got:
        break
    time.sleep(0.001)
time.sleep(0.1); s.write(b"V"); time.sleep(0.2)
with lock:
    m = list(markers)
check("T4 refractory", any(k == "VR" for k, _, _ in m), f"markers after pace: {[k for k, _, _ in m]}")

# T5: magnet -> fixed 85 bpm, ignores the heart
cmd("magnet 1"); time.sleep(0.8)
m = window(6, beat_ms=600)
vp = [t for k, t, _ in m if k == "VP"]
gaps = [(b - a) / 1000 for a, b in zip(vp, vp[1:])]
check("T5 magnet 85 bpm", len(gaps) >= 6 and all(abs(g - 60000 / 85) < 1 for g in gaps),
      f"{len(vp)} paces, interval {min(gaps):.3f}-{max(gaps):.3f} ms (expected {60000/85:.3f})")
cmd("magnet 0")

stop = True
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
