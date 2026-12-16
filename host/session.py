"""Hardware-in-the-loop session: the simulated heart talks to the pacemaker board.

Two threads:
  * heart thread: advances the heart model in real time and sends 'A'/'V'
    bytes the moment the heart beats;
  * reader thread: parses board lines. A pace marker (M VP) is applied to the
    heart immediately, so capture / R-on-T is judged at the real arrival time.
"""
import threading, time, serial
from heart import Heart, SCENARIOS


class Session:
    def __init__(self, port="/dev/ttyACM0", scenario="brady", seed=None):
        self.ser = serial.Serial(port, 921600, timeout=0.01)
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
        self.pace_results = []     # (host_t, 'capture' | 'R-on-T' | 'no-capture')
        self.stats = {}            # latest T line from the board
        self.info = []             # I / R / W / F lines
        self.cpu = {}              # CPU % per task (latest C line)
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
                sends = self.heart.step(self.now())
            if sends:
                self._write("".join(sends).encode())
            time.sleep(0.0002)

    def _reader(self):
        buf = b""
        while self.running:
            buf += self.ser.read(max(1, self.ser.in_waiting))   # return as soon as bytes arrive
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                self._handle(raw.decode(errors="replace").strip())

    def _handle(self, line):
        p = line.split()
        if not p:
            return
        t = self.now()
        if p[0] == "M" and len(p) >= 4:
            with self.lock:
                self.markers.append((t, p[1], int(p[2]), int(p[3])))
                if p[1] == "VP":
                    self.pace_results.append((t, self.heart.on_pace(t)))
                elif p[1] == "AP":
                    self.heart.on_atrial_pace(t)
        elif p[0] == "T":
            d = {"board_t": int(p[1])}
            for kv in p[2:]:
                k, _, v = kv.partition("=")
                d[k] = v
            with self.lock:
                self.stats = d
        elif p[0] == "C" and len(p) > 2:
            cpu = {}
            for kv in p[2:]:
                k, _, v = kv.partition("=")
                if v.isdigit():
                    cpu[k] = int(v) / 10.0
            with self.lock:
                self.cpu = cpu
        elif p[0] in ("I", "R", "W", "F"):
            with self.lock:
                self.info.append((t, line))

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

    def set_scenario(self, name):
        with self.lock:
            self.heart.set_scenario(SCENARIOS[name], self.now())

    def snapshot(self):
        """Copy of everything the viewer needs, taken under the lock."""
        with self.lock:
            o = self.heart.out
            return dict(now=self.now(), beats=list(self.heart.beats[-200:]),
                        markers=list(self.markers[-200:]), stats=dict(self.stats), cpu=dict(self.cpu),
                        outcomes=dict(intrinsic=o.intrinsic, paced=o.paced, no_capture=o.no_capture,
                                      r_on_t=o.r_on_t, pauses=o.pauses, av_synced=o.av_synced, atrial_paced=o.atrial_paced,
                                      longest_gap=o.longest_gap_s),
                        events=list(o.events[-50:]), info=list(self.info[-20:]))

    def close(self):
        self.running = False
        for th in self._threads:
            th.join(timeout=1)
        self.ser.close()
