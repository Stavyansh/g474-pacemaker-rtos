"""Stage 1 check: board banner/uptime, ping round trip, event timestamps."""
import sys, time, statistics, serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "/dev/ttyACM0"
s = serial.Serial(PORT, 921600, timeout=0.5)
s.reset_input_buffer()

def read_until(prefix, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        line = s.readline().decode(errors="replace").strip()
        if line.startswith(prefix):
            return line
    return None

ok = True
up = read_until("I up")
print("uptime:", up); ok &= up is not None

rtts = []
for _ in range(50):
    t0 = time.perf_counter(); s.write(b"#ping\n")
    if read_until("R pong"): rtts.append((time.perf_counter() - t0) * 1e3)
print(f"ping: {len(rtts)}/50 replies, RTT median {statistics.median(rtts):.2f} ms, max {max(rtts):.2f} ms")
ok &= len(rtts) == 50

# Send V bytes 100 ms apart; board timestamps them in the RX interrupt.
ts = []
for _ in range(20):
    s.write(b"V"); s.flush()
    line = read_until("E V")
    if line: ts.append(int(line.split()[2]))
    time.sleep(0.1)
gaps = [(b - a) / 1000 for a, b in zip(ts, ts[1:])]
print(f"events: {len(ts)}/20, gap mean {statistics.mean(gaps):.2f} ms, spread {min(gaps):.2f}-{max(gaps):.2f} ms")
ok &= len(ts) == 20
print("PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
