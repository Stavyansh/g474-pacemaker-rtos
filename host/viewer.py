"""Live pacemaker monitor: simulated heart <-> STM32 pacemaker, drawn as an ECG.

  host/.venv/bin/python host/viewer.py [--port /dev/ttyACM0] [--scenario brady]
"""
import argparse, sys
import numpy as np
import pyqtgraph as pg
from PyQt5 import QtCore, QtWidgets, QtGui
from session import Session
from heart import SCENARIOS
from ecg import ecg

WINDOW_S = 8.0
FS = 250

GREEN, RED, BLUE, GREY, YELLOW = "#3ddc84", "#ff4d4d", "#4da6ff", "#888888", "#ffcc33"
ORANGE, PURPLE = "#ff9f40", "#c38bff"


class Monitor(QtWidgets.QMainWindow):
    def __init__(self, sess: Session, scenario: str):
        super().__init__()
        self.s = sess
        self.setWindowTitle("g474-pacemaker-rtos - live monitor")
        self.resize(1360, 1080)
        pg.setConfigOptions(antialias=True, background="#0b0f14", foreground="#c8d0d8")

        central = QtWidgets.QWidget(); self.setCentralWidget(central)
        root = QtWidgets.QHBoxLayout(central)

        # --- plots ---------------------------------------------------------
        left = QtWidgets.QVBoxLayout(); root.addLayout(left, 3)
        self.caption = QtWidgets.QLabel("")
        fc = self.caption.font(); fc.setPointSize(15); fc.setBold(True); self.caption.setFont(fc)
        self.caption.setStyleSheet("color: #ffffff; background: #1c242e; padding: 8px; border-radius: 6px")
        self.caption.setWordWrap(True); self.caption.hide()
        left.addWidget(self.caption)
        plots = pg.GraphicsLayoutWidget()
        left.addWidget(plots)
        self.p_ecg = plots.addPlot(row=0, col=0, colspan=2)
        self.p_ecg.setYRange(-1.3, 2.3); self.p_ecg.setXRange(-WINDOW_S, 0)
        self.p_ecg.hideAxis("left"); self.p_ecg.showGrid(x=True, y=False, alpha=0.15)
        self.p_ecg.setLabel("bottom", "seconds")
        self.p_ecg.setMouseEnabled(False, False)
        self.ecg_curve = self.p_ecg.plot(pen=pg.mkPen(GREEN, width=2))
        self.spikes = self.p_ecg.plot(pen=pg.mkPen(RED, width=2), connect="pairs")
        self.aspikes = self.p_ecg.plot(pen=pg.mkPen(ORANGE, width=2), connect="pairs")
        self.danger = pg.ScatterPlotItem(size=16, symbol="x", pen=pg.mkPen(RED, width=3))
        self.pause_pts = pg.ScatterPlotItem(size=14, symbol="s", brush=YELLOW, pen=None)
        self.p_ecg.addItem(self.danger); self.p_ecg.addItem(self.pause_pts)

        plots.nextRow()
        self.p_mark = plots.addPlot(row=1, col=0, colspan=2)
        self.p_mark.setMaximumHeight(110); self.p_mark.setXLink(self.p_ecg)
        self.p_mark.setYRange(-0.5, 2.5); self.p_mark.hideAxis("bottom")
        self.p_mark.getAxis("left").setTicks([[(2, "heart"), (1, "sensed"), (0, "paced")]])
        # legend: purple/orange = atrium, blue/red = ventricle
        self.p_mark.setMouseEnabled(False, False)
        self.m_heart = pg.ScatterPlotItem(size=9, symbol="o", brush=GREEN, pen=None)
        self.m_vs = pg.ScatterPlotItem(size=11, symbol="t1", brush=BLUE, pen=None)
        self.m_vr = pg.ScatterPlotItem(size=11, symbol="t1", brush=GREY, pen=None)
        self.m_vp = pg.ScatterPlotItem(size=12, symbol="t", brush=RED, pen=None)
        self.m_as = pg.ScatterPlotItem(size=10, symbol="t1", brush=PURPLE, pen=None)
        self.m_ap = pg.ScatterPlotItem(size=10, symbol="t", brush=ORANGE, pen=None)
        self.m_atr = pg.ScatterPlotItem(size=7, symbol="o", brush=PURPLE, pen=None)
        for it in (self.m_heart, self.m_vs, self.m_vr, self.m_vp, self.m_as, self.m_ap, self.m_atr):
            self.p_mark.addItem(it)

        self.cpu_tasks = ["pace", "monitor", "telem", "prog", "diag", "upload", "loop", "IDLE"]
        ticks = [[(i, n) for i, n in enumerate(self.cpu_tasks)]]

        # Task timeline: which task the CPU runs, from the board's context-switch trace.
        self.p_tl = plots.addPlot(row=2, col=0, colspan=2, title="Which task is running (board context-switch trace, last 8 s)")
        self.p_tl.setMinimumHeight(190); self.p_tl.setMaximumHeight(190)
        self.p_tl.setXRange(-WINDOW_S, 0); self.p_tl.setMouseEnabled(False, False)
        self.p_tl.getAxis("left").setTicks(ticks); self.p_tl.setYRange(-0.6, len(self.cpu_tasks) - 0.4)
        self.tl_rows = [self.p_tl.plot(pen=pg.mkPen(self.task_color(n), width=9), connect="pairs") for n in self.cpu_tasks]

        # Zoom: a few milliseconds around the latest pace.
        self.p_zoom = plots.addPlot(row=3, col=0, title="Zoom: 3 ms around the latest pace")
        self.p_zoom.setMinimumHeight(230); self.p_zoom.setMaximumHeight(230)
        self.p_zoom.setXRange(-1.5, 1.5); self.p_zoom.setMouseEnabled(False, False)
        self.p_zoom.setLabel("bottom", "ms from the pace")
        self.p_zoom.getAxis("left").setTicks(ticks); self.p_zoom.setYRange(-0.6, len(self.cpu_tasks) - 0.4)
        self.zoom_rows = [self.p_zoom.plot(pen=pg.mkPen(self.task_color(n), width=9), connect="pairs") for n in self.cpu_tasks]
        self.zoom_line = pg.InfiniteLine(0, angle=90, pen=pg.mkPen(RED, width=1, style=QtCore.Qt.DashLine))
        self.p_zoom.addItem(self.zoom_line)

        self.p_cpu = plots.addPlot(row=3, col=1, title="CPU per task (last second)")
        plots.ci.layout.setColumnStretchFactor(0, 3)
        plots.ci.layout.setColumnStretchFactor(1, 2)
        self.p_zoom.setMaximumWidth(520); self.p_cpu.setMaximumWidth(340)
        self.p_cpu.setMinimumHeight(230); self.p_cpu.setMaximumHeight(230); self.p_cpu.setXRange(0, 100); self.p_cpu.setMouseEnabled(False, False)
        self.p_cpu.setLabel("bottom", "% of CPU")
        self.p_cpu.getAxis("left").setTicks(ticks)
        self.p_cpu.setYRange(-0.6, len(self.cpu_tasks) - 0.4)
        self.cpu_bars = pg.BarGraphItem(x0=0, y=list(range(len(self.cpu_tasks))), height=0.6,
                                        width=[0] * len(self.cpu_tasks), brush=BLUE)
        self.p_cpu.addItem(self.cpu_bars)

        # --- side panel ----------------------------------------------------
        side = QtWidgets.QVBoxLayout(); root.addLayout(side, 1)
        self.status = QtWidgets.QLabel("STARTING")
        self.status.setAlignment(QtCore.Qt.AlignCenter)
        self.status.setMinimumHeight(70)
        f = self.status.font(); f.setPointSize(22); f.setBold(True); self.status.setFont(f)
        side.addWidget(self.status)

        self.hr = QtWidgets.QLabel("-- bpm"); fh = self.hr.font(); fh.setPointSize(30); self.hr.setFont(fh)
        self.hr.setAlignment(QtCore.Qt.AlignCenter); side.addWidget(self.hr)

        grid = QtWidgets.QFormLayout(); side.addLayout(grid)
        self.vals = {}
        for key, label in [("paced", "Paced beats"), ("r_on_t", "Paced in T-wave (R-on-T)"),
                           ("pauses", "Pauses > 2 s"), ("no_capture", "Wasted paces"),
                           ("avsync", "Beats in step with the atrium"),
                           ("perr", "Pace timing error (µs, last/max)"),
                           ("slat", "Sense latency (µs, last/max)")]:
            w = QtWidgets.QLabel("-"); grid.addRow(label, w); self.vals[key] = w

        box = QtWidgets.QGroupBox("Patient (simulated heart)"); side.addWidget(box)
        bl = QtWidgets.QFormLayout(box)
        self.sc = QtWidgets.QComboBox()
        for k, v in SCENARIOS.items():
            self.sc.addItem(v.name, k)
        self.sc.setCurrentIndex(list(SCENARIOS).index(scenario))
        self.sc.currentIndexChanged.connect(lambda _: self.s.set_scenario(self.sc.currentData()))
        bl.addRow("Rhythm", self.sc)

        box2 = QtWidgets.QGroupBox("Pacemaker (STM32 board)"); side.addWidget(box2)
        pl = QtWidgets.QFormLayout(box2)
        self.mode = QtWidgets.QComboBox(); self.mode.addItems(["vvi", "ddd", "voo", "off"])
        self.mode.currentTextChanged.connect(lambda m: self.s.cmd(f"mode {m}", wait=0))
        pl.addRow("Mode", self.mode)
        self.lrl = QtWidgets.QSpinBox(); self.lrl.setRange(30, 120); self.lrl.setValue(60); self.lrl.setSuffix(" bpm")
        self.lrl.valueChanged.connect(lambda v: self.s.cmd(f"lrl {v}", wait=0))
        pl.addRow("Lower rate", self.lrl)
        self.magnet = QtWidgets.QCheckBox("Magnet (or press B1)")
        self.magnet.toggled.connect(lambda on: self.s.cmd(f"magnet {int(on)}", wait=0))
        pl.addRow(self.magnet)
        self.extra_controls(pl)

        self.log = QtWidgets.QListWidget(); self.log.setWordWrap(True); side.addWidget(self.log, 1)
        self.seen_events = 0
        self.last_info = 0.0
        self.board_reset_at = -99.0

        self.timer = QtCore.QTimer(self); self.timer.timeout.connect(self.refresh); self.timer.start(33)

    @staticmethod
    def task_color(name):
        return RED if name == "pace" else GREY if name == "IDLE" else YELLOW if name == "loop" else BLUE

    def draw_trace(self, snap):
        tr, names = snap["trace"], snap["task_names"]
        if len(tr) < 2 or not names or snap["board_now"] is None:
            return
        row_of = {tid: self.cpu_tasks.index(n) for tid, n in names.items() if n in self.cpu_tasks}
        ref = max(snap["board_now"], tr[-1][0])
        tr = tr + [(ref, -1)]             # the task running now runs until now
        rows = [[] for _ in self.cpu_tasks]
        for (t1, tid), (t2, _) in zip(tr, tr[1:]):
            if t2 < ref - WINDOW_S * 1e6 or tid not in row_of:
                continue
            rows[row_of[tid]] += [(t1 - ref) / 1e6, (t2 - ref) / 1e6]
        for item, xs in zip(self.tl_rows, rows):
            item.setData(xs, [self.tl_rows.index(item)] * len(xs))

        paces = [m[2] for m in snap["markers"] if m[1] in ("VP", "AP") and tr[0][0] < m[2] < ref - 1600]
        if not paces:
            return
        tp = paces[-1]
        zrows = [[] for _ in self.cpu_tasks]
        cut_into, pace_us = None, None
        for (t1, tid), (t2, _) in zip(tr, tr[1:]):
            if t2 < tp - 1500 or t1 > tp + 1500 or tid not in row_of:
                continue
            a, b = max(t1, tp - 1500), min(t2, tp + 1500)
            zrows[row_of[tid]] += [(a - tp) / 1000, (b - tp) / 1000]

        # The pace task's own run that contains the pace, and who ran just before it.
        for i in range(1, len(tr) - 1):
            (t1, tid), (t2, _) = tr[i], tr[i + 1]
            if names.get(tid) == "pace" and t1 <= tp <= t2:
                pace_us = t2 - t1
                prev = names.get(tr[i - 1][1])
                cut_into = prev if prev not in (None, "IDLE") else None
                break
            if names.get(tid) == "loop" and t1 <= tp <= t2:
                pace_us = -1             # paced from inside the super-loop
                break
        for i, (item, xs) in enumerate(zip(self.zoom_rows, zrows)):
            item.setData(xs, [i] * len(xs))
        if pace_us == -1:
            self.p_zoom.setTitle("Latest pace: no tasks, the loop paced when it got to it")
        elif cut_into and pace_us is not None:
            self.p_zoom.setTitle(f"Latest pace: pace task cut into '{cut_into}' for {pace_us} µs")
        elif pace_us is not None:
            self.p_zoom.setTitle(f"Latest pace: pace task ran {pace_us} µs")

    def extra_controls(self, layout):
        """Scheduler switch, background CPU load and the long 'download' job."""
        self.sched = QtWidgets.QComboBox()
        self.sched.addItem("FreeRTOS (preemptive)", "rtos")
        self.sched.addItem("Super-loop (no RTOS)", "loop")
        self.sched.currentIndexChanged.connect(
            lambda _: (self.s.cmd(f"sched {self.sched.currentData()}", wait=0), self.s.cmd("reset", wait=0)))
        layout.addRow("Scheduler", self.sched)
        self.load = QtWidgets.QSlider(QtCore.Qt.Horizontal); self.load.setRange(0, 90); self.load.setSingleStep(10)
        self.load_lbl = QtWidgets.QLabel("0 %")
        self.load.valueChanged.connect(lambda v: (self.load_lbl.setText(f"{v} %"), self.s.cmd(f"load {v}", wait=0)))
        row = QtWidgets.QHBoxLayout(); row.addWidget(self.load); row.addWidget(self.load_lbl)
        layout.addRow("Analysis load", row)
        btn = QtWidgets.QPushButton("Download ECG episode (3 s job)")
        btn.clicked.connect(lambda: self.s.cmd("upload", wait=0))
        layout.addRow(btn)
        bug = QtWidgets.QPushButton("Inject bug: analysis task hangs")
        bug.clicked.connect(lambda: self.s.cmd("hang diag", wait=0))
        layout.addRow(bug)

    def refresh(self):
        snap = self.s.snapshot()
        now = snap["now"]
        t = np.linspace(now - WINDOW_S, now, int(WINDOW_S * FS))
        self.ecg_curve.setData(t - now, ecg(t, snap["beats"]))

        paces = [b.t - now for b in snap["beats"] if b.kind in ("VP", "X") and b.t > now - WINDOW_S]
        xs = np.repeat(paces, 2); ys = np.tile([-1.0, 2.1], len(paces))
        self.spikes.setData(xs, ys)
        ap = [b.t - now for b in snap["beats"] if b.kind == "AP" and b.t > now - WINDOW_S]
        self.aspikes.setData(np.repeat(ap, 2), np.tile([-0.5, 1.2], len(ap)))

        ev = [(e[0] - now, e[1]) for e in snap["events"] if e[0] > now - WINDOW_S]
        self.danger.setData([x for x, k in ev if k in ("RT", "NOCAP")], [2.0] * sum(k in ("RT", "NOCAP") for _, k in ev))
        self.pause_pts.setData([x for x, k in ev if k == "PAUSE"], [-1.1] * sum(k == "PAUSE" for _, k in ev))

        win = lambda ts: [x - now for x in ts if x > now - WINDOW_S]
        heart_v = win([b.t for b in snap["beats"] if b.kind in ("N", "E")])
        self.m_heart.setData(heart_v, [2] * len(heart_v))
        mk = {k: win([m[0] for m in snap["markers"] if m[1] == k]) for k in ("VS", "VR", "VP", "AS", "AP")}
        heart_a = win([b.t for b in snap["beats"] if b.kind == "P"])
        self.m_atr.setData(heart_a, [2.25] * len(heart_a))
        self.m_as.setData(mk["AS"], [1.25] * len(mk["AS"]))
        self.m_ap.setData(mk["AP"], [0.25] * len(mk["AP"]))
        self.m_vs.setData(mk["VS"], [1] * len(mk["VS"]))
        self.m_vr.setData(mk["VR"], [1] * len(mk["VR"]))
        self.m_vp.setData(mk["VP"], [0] * len(mk["VP"]))

        vbeats = [b.t for b in snap["beats"] if b.kind in ("N", "E", "VP")]
        if len(vbeats) >= 3:
            rr = np.diff(vbeats[-5:]).mean()
            self.hr.setText(f"{60 / rr:.0f} bpm")

        o = snap["outcomes"]
        total = o["intrinsic"] + o["paced"]
        self.vals["paced"].setText(f"{o['paced']}  ({100 * o['paced'] / max(total, 1):.0f} %)")
        for k in ("r_on_t", "pauses", "no_capture"):
            self.vals[k].setText(str(o[k]))
            self.vals[k].setStyleSheet(f"color: {RED if o[k] else '#c8d0d8'}; font-weight: bold")
        self.vals["avsync"].setText(f"{100 * o['av_synced'] / max(total, 1):.0f} %")
        st = snap["stats"]
        self.vals["perr"].setText(st.get("perr", "-")); self.vals["slat"].setText(st.get("slat", "-"))

        self.draw_trace(snap)
        cpu = snap["cpu"]
        self.cpu_bars.setOpts(width=[cpu.get(n, 0) for n in self.cpu_tasks],
                              brushes=[self.task_color(n) for n in self.cpu_tasks])

        for t_i, line in snap["info"]:
            if t_i > self.last_info and line[0] in "WF" or (t_i > self.last_info and line.startswith(("I hello", "I upload", "I diag"))):
                text = line[2:]
                if line.startswith("I hello"):
                    text = "Board started (reset cause: " + line.split("reset=")[-1] + ")"
                    self.board_reset_at = now
                item = QtWidgets.QListWidgetItem(f"{t_i:7.1f} s  {text}")
                if line[0] in "WF" or "watchdog" in text:
                    item.setForeground(QtGui.QColor(YELLOW if line[0] == "W" else RED))
                self.log.insertItem(0, item)
        if snap["info"]:
            self.last_info = max(self.last_info, snap["info"][-1][0])

        recent = [e for e in snap["events"] if e[0] > now - 3]
        if now - self.board_reset_at < 3 and self.board_reset_at > 1:
            self.set_status("PACEMAKER REBOOTED", RED)
        elif any(e[1] == "RT" for e in recent):
            self.set_status("R-on-T  DANGER", RED)
        elif any(e[1] == "PAUSE" for e in recent) or (vbeats and now - vbeats[-1] > 2.0):
            self.set_status("PAUSE  (dizzy)", YELLOW)
        else:
            self.set_status("STABLE", GREEN)

        for e in snap["events"][self.seen_events:] if len(snap["events"]) > self.seen_events else []:
            names = {"RT": "R-on-T: paced in the T-wave", "PAUSE": "Pause", "NOCAP": "Wasted pace (refractory)"}
            self.log.insertItem(0, f"{e[0]:7.1f} s  {names[e[1]]}  ({e[2] * 1000:.0f} ms)")
        self.seen_events = len(snap["events"])

    def set_status(self, text, color):
        self.status.setText(text)
        self.status.setStyleSheet(f"background: {color}; color: #0b0f14; border-radius: 8px")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="/dev/ttyACM0")
    ap.add_argument("--scenario", default="brady", choices=SCENARIOS)
    ap.add_argument("--screenshot", help="save a PNG after N seconds and quit: file.png:N")
    ap.add_argument("--story", help="record the RTOS-vs-super-loop story as a GIF: out.gif")
    ap.add_argument("--demo", help="scripted demo: loop | rtos (80%% load + download at 4 s), bug-loop | bug-rtos (hang at 4 s), ddd")
    a = ap.parse_args()
    app = QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    pal = QtGui.QPalette()
    for role, col in [(QtGui.QPalette.Window, "#121820"), (QtGui.QPalette.WindowText, "#c8d0d8"),
                      (QtGui.QPalette.Base, "#0b0f14"), (QtGui.QPalette.AlternateBase, "#121820"),
                      (QtGui.QPalette.Text, "#c8d0d8"), (QtGui.QPalette.Button, "#1c242e"),
                      (QtGui.QPalette.ButtonText, "#c8d0d8"), (QtGui.QPalette.Highlight, "#3ddc84"),
                      (QtGui.QPalette.HighlightedText, "#0b0f14")]:
        pal.setColor(role, QtGui.QColor(col))
    app.setPalette(pal)
    sess = Session(a.port, a.scenario)
    # Put the board in the state the controls show (it may still be in another mode).
    for c in ("sched rtos", "load 0", "mode vvi", "lrl 60", "magnet 0", "reset"):
        sess.cmd(c)
    w = Monitor(sess, a.scenario)
    w.show()
    if a.demo == "ddd":
        w.mode.setCurrentText("ddd")
    elif a.demo:
        w.sched.setCurrentIndex(1 if a.demo.endswith("loop") else 0)
        w.load.setValue(50 if a.demo.startswith("bug") else 80)
        job = "hang diag" if a.demo.startswith("bug") else "upload"
        QtCore.QTimer.singleShot(4000, lambda: sess.cmd(job, wait=0))
    if a.story:
        frames = []
        steps = [
            (0.0,  None, "FreeRTOS. Patient: complete heart block. Board CPU 80 % busy with analysis."),
            (4.0,  "upload", "FreeRTOS: doctor downloads an ECG episode (3 s job). Pacing stays on time."),
            (10.0, "sched loop", "Same code as a super-loop (no RTOS), same load..."),
            (12.5, "upload", "Super-loop: the download blocks everything. No pacing until it ends."),
            (21.0, None, None),
        ]
        w.load.setValue(80)
        def at(t, c, text):
            if c is None and text is None:
                save(); return
            if c == "sched loop":
                w.sched.setCurrentIndex(1)
            elif c:
                sess.cmd(c, wait=0)
            w.caption.setText(text); w.caption.show()
        for t, c, text in steps:
            QtCore.QTimer.singleShot(int(t * 1000), lambda t=t, c=c, text=text: at(t, c, text))
        grab = QtCore.QTimer(); grab.timeout.connect(lambda: frames.append(w.grab().toImage().scaledToWidth(960, QtCore.Qt.SmoothTransformation)))
        grab.start(125)
        def save():
            grab.stop()
            from PIL import Image
            imgs = []
            for q in frames:
                q = q.convertToFormat(QtGui.QImage.Format_RGB888)
                b = q.bits(); b.setsize(q.byteCount())
                im = Image.frombuffer("RGB", (q.width(), q.height()), bytes(b), "raw", "RGB", q.bytesPerLine())
                imgs.append(im.quantize(colors=64))
            imgs[0].save(a.story, save_all=True, append_images=imgs[1:], duration=125, loop=0, optimize=True)
            sess.cmd("sched rtos"); sess.cmd("load 0")
            app.quit()
    if a.screenshot:
        path, _, secs = a.screenshot.partition(":")
        QtCore.QTimer.singleShot(int(float(secs or 10) * 1000), lambda: (w.grab().save(path), app.quit()))
    rc = app.exec_()
    sess.close()
    sys.exit(rc)


if __name__ == "__main__":
    main()
