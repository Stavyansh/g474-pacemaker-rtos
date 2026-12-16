"""Hardware-in-the-loop session: the simulated heart talks to the pacemaker board.

Two threads:
  * heart thread: advances the heart model in real time and sends 'A'/'V'
    bytes the moment the heart beats;
  * reader thread: parses board lines. A pace marker (M VP) is applied to the
    heart immediately, so capture / R-on-T is judged at the real arrival time.
"""
import threading, time, serial
from collections import deque
from heart import Heart, Outcomes, SCENARIOS


class Session:
    def __init__(self, port="/dev/ttyACM0", scenario="brady", seed=None):
        try:   # exclusive: a second monitor on the same board would mix two hearts' beats
            self.ser = serial.Serial(port, 921600, timeout=0.01, exclusive=True)
        except serial.SerialException as e:
            raise SystemExit(f"{port} is busy (another monitor or test is using the board): {e}")
        # Drop anything the ST-LINK buffered from an earlier session, so old
        # pace markers are not applied to this new heart.
        end = time.time() + 0.3
        while time.time() < end:
            self.ser.read(4096)
        self.ser.reset_input_buffer()
        self.t0 = time.perf_counter()
        self.lock = threading.Lock()
        self.wlock = threading.Lock()
        self.heart = Heart(SCENARIOS[scenario], 0.0, seed=seed)
        self.markers = []          # (host_t, kind, board_t_us, extra_us)
        self.sent = deque(maxlen=200)     # (host_t, 'A' | 'V') heartbeats sent to the board
        self.boot_t = 0.0
        self.link_rtt = None          # host time of the board's last boot message
        self.counts_since = 0.0    # host time the outcome counters were last cleared
        self.pace_results = []     # (host_t, 'capture' | 'R-on-T' | 'no-capture')
        self.stats = {}            # latest T line from the board
        self.info = []             # I / R / W / F lines
        self.bad_lines = 0
        self.stack_min = {}        # task -> lowest free stack words seen (S lines)
        self.cpu = {}              # CPU % per task (latest C line)
        self.trace = deque(maxlen=30000)
        self.rtos = deque(maxlen=40000)    # (board_us, kind, id, arg): S switch-in, R ready, B blocked,
                                           # G notified, Q queue level, F queue full (see trace.c)
        self.task_state = {}               # id -> (priority, state letter) from the board's "P" line
        self._running = None   # (board_us unwrapped, task id) per context switch
        self.task_names = {}       # task id -> name (N line)
        self._wrap = 0; self._last_raw = None
        self.board_sync = None     # (board_us unwrapped, host time) of the latest timestamped line
        self.running = True
        self._threads = [threading.Thread(target=self._heart_loop, daemon=True),
                         threading.Thread(target=self._reader, daemon=True)]
        for th in self._threads:
            th.start()

    def now(self):
        return time.perf_counter() - self.t0

    def _write(self, b: bytes):
        with self.wlock:
            self.ser.write(b)

    def _heart_loop(self):
        while self.running:
            with self.lock:
                now = self.now()
                sends = self.heart.step(now)
                self.sent.extend((now, ch) for ch in sends)
            if sends:
                self._write("".join(sends).encode())
            time.sleep(0.0002)

    def _reader(self):
        buf = b""
        while self.running:
            buf += self.ser.read(max(1, self.ser.in_waiting))   # return as soon as bytes arrive
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                try:
                    self._handle(raw.decode(errors="replace").strip())
                except (ValueError, IndexError):
                    self.bad_lines += 1      # garbled line (USB hiccup): skip it, keep reading

    def _unwrap(self, raw):
        """Board timer is 32-bit (wraps every 71.6 min): make it monotonic."""
        if self._last_raw is not None and raw < self._last_raw - (1 << 31):
            self._wrap += 1 << 32
        self._last_raw = raw if self._last_raw is None or raw > self._last_raw - (1 << 31) else raw
        return raw + self._wrap

    def _handle(self, line):
        p = line.split()
        if not p:
            return
        t = self.now()
        if p[0] == "M" and len(p) >= 4:
            with self.lock:
                bt = self._unwrap(int(p[2]))
                self.markers.append((t, p[1], bt, int(p[3])))
                if p[1] == "VP":
                    self.pace_results.append((t, self.heart.on_pace(t)))
                elif p[1] == "AP":
                    self.heart.on_atrial_pace(t)
        elif p[0] == "T":
            d = {"board_t": int(p[1])}
            with self.lock:
                self.board_sync = (self._unwrap(int(p[1])), t)
            for kv in p[2:]:
                k, _, v = kv.partition("=")
                d[k] = v
            with self.lock:
                self.stats = d
        elif p[0] == "K" and len(p) > 2:
            tb = self._unwrap(int(p[1]))
            entries, events = [], []
            for tok in p[2:]:
                if tok[0] == "d":
                    continue
                head, _, dt = tok.partition(":")
                tb += int(dt)
                if head[0].isdigit():
                    entries.append((tb, int(head)))
                    events.append((tb, "S", int(head), 0))
                    if int(head) < 240:
                        self._running = int(head)
                else:
                    tid, _, arg = head[1:].partition(".")
                    tid, arg = int(tid), int(arg or 0)
                    if head[0] == "B" and tid == 0:        # queue.c can't name the task: it's the running one
                        tid = self._running or 0
                    events.append((tb, head[0], tid, arg))
            with self.lock:
                self.trace.extend(entries)
                self.rtos.extend(events)
                if entries:
                    self.board_sync = (tb, t)
        elif p[0] == "P":
            st = {}
            for kv in p[1:]:
                k, _, v = kv.partition("=")
                if k.isdigit() and v[:-1].isdigit():
                    st[int(k)] = (int(v[:-1]), v[-1])
            with self.lock:
                self.task_state = st
        elif p[0] == "N":
            names = {}
            for kv in p[1:]:
                k, _, v = kv.partition("=")
                if k.isdigit():
                    names[int(k)] = v
            with self.lock:
                self.task_names = names
        elif p[0] == "C" and len(p) > 2:
            cpu = {}
            for kv in p[2:]:
                k, _, v = kv.partition("=")
                if v.isdigit():
                    cpu[k] = int(v) / 10.0
            with self.lock:
                self.cpu = cpu
        elif p[0] == "S":
            with self.lock:
                for kv in p[1:]:
                    k, _, v = kv.partition("=")
                    if v.isdigit():
                        self.stack_min[k] = min(int(v), self.stack_min.get(k, 1 << 30))
        elif p[0] in ("I", "R", "W", "F"):
            with self.lock:
                self.info.append((t, line))
                if line.startswith("I hello"):
                    # The board rebooted: its clock restarts at 0, so old board times no longer line up.
                    self.trace.clear(); self.rtos.clear(); self._wrap = 0; self._last_raw = None
                    self.board_sync = None; self.boot_t = t

    def cmd(self, c, wait=1.0):
        with self.lock:
            n = len(self.info)
        self._write(f"#{c}\n".encode())
        end = time.time() + wait
        while time.time() < end:
            with self.lock:
                new = [l for _, l in self.info[n:] if l.startswith("R")]
            if new:
                return new[0]
            time.sleep(0.005)
        return None

    def ping(self):
        """Laptop -> board -> laptop round trip for a short command, in seconds (None if no reply)."""
        with self.lock:
            n = len(self.info)
        t0 = self.now()
        self._write(b"#cfg\n")
        end = time.time() + 1.0
        while time.time() < end:
            with self.lock:
                hit = [t for t, l in self.info[n:] if l.startswith("R")]
            if hit:
                return hit[0] - t0
            time.sleep(0.002)
        return None

    def reset_counts(self):
        """Start a fresh experiment: clear the heart's verdicts and the board's timing stats."""
        with self.lock:
            self.heart.out = Outcomes()
            self.counts_since = self.now()
        self._write(b"#reset\n")

    def set_scenario(self, name):
        with self.lock:
            self.heart.set_scenario(SCENARIOS[name], self.now())

    def snapshot(self):
        """Copy of everything the viewer needs, taken under the lock."""
        with self.lock:
            o = self.heart.out
            return dict(now=self.now(), beats=list(self.heart.beats[-200:]),
                        markers=list(self.markers[-200:]), stats=dict(self.stats), cpu=dict(self.cpu),
                        trace=list(self.trace), task_names=dict(self.task_names),
                        rtos=list(self.rtos), task_state=dict(self.task_state),
                        board_now=(self.board_sync[0] + (self.now() - self.board_sync[1]) * 1e6) if self.board_sync else None,
                        outcomes=dict(intrinsic=o.intrinsic, paced=o.paced, no_capture=o.no_capture,
                                      r_on_t=o.r_on_t, pauses=o.pauses, av_synced=o.av_synced, atrial_paced=o.atrial_paced,
                                      longest_gap=o.longest_gap_s),
                        events=list(o.events[-50:]), info=list(self.info[-20:]),
                        all_info=list(self.info), stack_min=dict(self.stack_min),
                        sent=list(self.sent), counts_since=self.counts_since, boot_t=self.boot_t)

    def close(self):
        self.running = False
        for th in self._threads:
            th.join(timeout=1)
        self.ser.close()
