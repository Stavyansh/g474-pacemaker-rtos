"""Stage 5 board check: CPU/stack report, task watchdog, hardware watchdog.

  python3 tools/safety_check.py [/dev/ttyACM0]
No heart is attached, so the board paces at 60 bpm the whole time.
"""
import sys, time, threading, serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "/dev/ttyACM0"
s = serial.Serial(PORT, 921600, timeout=0.01)
lines, lock = [], threading.Lock()
stop = False

def reader():
    buf = b""
    while not stop:
        buf += s.read(max(1, s.in_waiting))
        while b"\n" in buf:
            raw, buf = buf.split(b"\n", 1)
            with lock:
                lines.append((time.time(), raw.decode(errors="replace").strip()))
threading.Thread(target=reader, daemon=True).start()

def cmd(c):
    s.write(f"#{c}\n".encode()); time.sleep(0.3)

def grab(seconds):
    with lock:
        lines.clear()
    time.sleep(seconds)
    with lock:
        return list(lines)

def parse_kv(line):
    return {k: int(v) for k, v in (p.split("=") for p in line.split()[2 if line[0] == "C" else 1:])}

results = []
def check(name, ok, detail):
    results.append(ok); print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")

time.sleep(0.5)
for c in ("sched rtos", "load 0", "mode vvi", "lrl 60", "magnet 0", "reset"):
    cmd(c)

# T1 CPU report tracks the requested load
cmd("load 50")
got = grab(3.2)
cpu = [parse_kv(l) for _, l in got if l.startswith("C ")][-1]
check("T1 CPU per task at load 50", 450 <= cpu.get("diag", 0) <= 530 and cpu.get("IDLE", 0) >= 400,
      f"diag {cpu.get('diag', 0)/10:.1f} %, idle {cpu.get('IDLE', 0)/10:.1f} %, pace {cpu.get('pace', 0)/10:.1f} %")

# T2 stack headroom
stk = [parse_kv(l) for _, l in got if l.startswith("S ")][-1]
check("T2 stack headroom", min(stk.values()) >= 32,
      "free words " + ", ".join(f"{k}={v}" for k, v in sorted(stk.items())))

# T3 RTOS: hang the diagnostics task -> monitor restarts it, pacing unaffected
cmd("reset")
with lock:
    lines.clear()
cmd("hang diag")
got = grab(4)
restart = [l for _, l in got if l.startswith("W restarted diag")]
vp = [int(l.split()[3]) for _, l in got if l.startswith("M VP")]
rebooted = any(l.startswith("I hello") for _, l in got)
check("T3 RTOS: hung task restarted, pacing on time",
      len(restart) == 1 and not rebooted and len(vp) >= 3 and max(vp) < 100,
      f"{restart[0] if restart else 'no restart'}; {len(vp)} paces, worst error {max(vp) if vp else '-'} us")

# T4 super-loop: the same bug stops everything -> hardware watchdog reset
cmd("sched loop"); cmd("load 0")
with lock:
    lines.clear()
t0 = time.time(); cmd("hang diag")
got = grab(7)
hello = [(t - t0, l) for t, l in got if l.startswith("I hello")]
vp_t = [t - t0 for t, l in got if l.startswith("M VP")]
after = [t for t in vp_t if hello and t > hello[0][0]]
gap = after[0] if after else 0          # hang -> first pace after the reboot
check("T4 super-loop: hang -> watchdog reset",
      len(hello) == 1 and "reset=watchdog" in hello[0][1] and gap > 3.5,
      f"board rebooted {hello[0][0]:.1f} s after the hang ({hello[0][1].split()[-1]}), no pacing for {gap:.1f} s"
      if hello else "no reboot seen")

# T5 normal running: no false watchdog resets for 20 s (RTOS, load 80)
for c in ("sched rtos", "load 80"):
    cmd(c)
got = grab(20)
check("T5 no false resets, RTOS at 80 % load", not any(l.startswith(("I hello", "W ", "F ")) for _, l in got),
      f"{sum(l.startswith('M VP') for _, l in got)} paces in 20 s")
cmd("load 0")

stop = True
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
