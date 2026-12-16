"""Headless hardware-in-the-loop run: heart scenario vs the board, outcome report.

  python3 hil_run.py --scenario brady --seconds 60 [--lrl 60] [--mode vvi]
Exit code 0 when the patient was safe (no R-on-T, no pause, no lost captures).
"""
import argparse, json, sys, time
from session import Session
from heart import SCENARIOS

ap = argparse.ArgumentParser()
ap.add_argument("--port", default="/dev/ttyACM0")
ap.add_argument("--scenario", default="brady", choices=SCENARIOS)
ap.add_argument("--seconds", type=float, default=30)
ap.add_argument("--mode", default="vvi")
ap.add_argument("--lrl", type=int, default=60)
ap.add_argument("--extra", action="append", default=[], help="extra board command, e.g. 'load 80'")
ap.add_argument("--seed", type=int, default=1)
ap.add_argument("--upload-at", type=float, action="append", default=[], help="trigger an ECG episode download at t seconds")
ap.add_argument("--json", action="store_true")
a = ap.parse_args()

s = Session(a.port, a.scenario, seed=a.seed)
for c in ["sched rtos", "load 0", f"mode {a.mode}", f"lrl {a.lrl}", "magnet 0", *a.extra, "reset"]:
    r = s.cmd(c)
    if not r or not r.startswith("R ok"):
        print(f"command '{c}' -> {r}", file=sys.stderr)
t_start = time.time()
for ua in sorted(a.upload_at):
    time.sleep(max(0, ua - (time.time() - t_start)))
    s.cmd("upload", wait=0)
time.sleep(max(0, a.seconds - (time.time() - t_start)))
snap = s.snapshot()
s.close()

o, st = snap["outcomes"], snap["stats"]
total = o["intrinsic"] + o["paced"]
rate = 60 * total / a.seconds
report = dict(scenario=a.scenario, seconds=a.seconds, mode=a.mode, lrl=a.lrl,
              board_cmds=a.extra, upload_at=a.upload_at,
              ventricular_rate_bpm=round(rate, 1), paced_pct=round(100 * o["paced"] / max(total, 1), 1),
              av_sync_pct=round(100 * o["av_synced"] / max(total, 1), 1),
              **o, board_pace_err_max_us=st.get("perr", "?/?").split("/")[1],
              board_sense_lat_max_us=st.get("slat", "?/?").split("/")[1])
safe = o["r_on_t"] == 0 and o["pauses"] == 0 and o["no_capture"] == 0
report["safe"] = safe
if a.json:
    print(json.dumps(report))
else:
    for k, v in report.items():
        print(f"{k:24s} {v}")
sys.exit(0 if safe else 1)
