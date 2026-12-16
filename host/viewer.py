"""Live pacemaker monitor: simulated heart <-> STM32 pacemaker.

Written for someone who has never seen a pacemaker: a plain verdict at the
top, a checklist that says why, the ECG with what this patient needs, and a
live diagram of how a heartbeat travels through the board (FreeRTOS tasks or
super-loop steps, from the board's own trace).

  host/.venv/bin/python host/viewer.py [--port /dev/ttyACM0] [--scenario block]
"""
import argparse
import bisect, math, os, sys
import numpy as np
import pyqtgraph as pg
from PyQt5 import QtCore, QtWidgets, QtGui
from session import Session
from heart import SCENARIOS
from ecg import ecg

WINDOW_S = 8.0
FS = 250
LATE_LIMIT_US = 1000          # a pulse more than 1 ms late counts as late
NOTICE_LIMIT_US = 1000        # a heartbeat noticed more than 1 ms late counts as slow

from theme import *  # noqa: F401,F403  (palette, fonts, ROWS, fmt_us, ...)
from visuals import (HeartView, ResponseTimes, ReplayWindow, TESTS, make_clip, lane_pieces, danger_spans, pairs,
                     PriorityView, task_states)

PATIENT = {
    "normal": "Healthy heart beating 75 times a minute.",
    "brady": "Slow heart: it beats only 40 times a minute.",
    "arrest": "The heart's own timer sometimes stops for a few seconds.",
    "block": "Complete heart block: the top chambers beat, but the signal never reaches the pumping "
             "chambers. On their own they manage only 25 beats a minute.",
    "fast": "Healthy heart during exercise, 110 beats a minute.",
    "block_ex": "Heart block during exercise: the top chambers speed up to 110, the pumping chambers can't follow.",
    "block_tachy": "Heart block with the top chambers racing at 150 a minute.",
}

MODES = [
    ("vvi", "VVI: fill in missed beats", "One wire, to the pumping chamber. Sends a pulse whenever a beat is late."),
    ("ddd", "DDD: follow the top chambers", "Two wires. Copies the top chambers' rhythm down to the pumping chambers."),
    ("voo", "VOO: fixed rate, ignores heart", "Test mode: pulses on a fixed clock even if the heart beats. "
                                              "Can hit the heart at a dangerous moment."),
    ("off", "Off", "The pacemaker does nothing."),
]


def tele_max(st, key):
    """'last/max' from a telemetry line; 0 if the field is missing or cut short (e.g. right after a reboot)."""
    try:
        return int(st.get(key, "0/0").split("/")[1])
    except (IndexError, ValueError):
        return 0


STATUS = {"ok": ("Operational", ECG), "warn": ("Degraded", WARN), "bad": ("Not operational", ALARM),
          "off": ("Off", WARN), "wait": ("Checking", MUTED)}
FUTURE_S = 1.2                 # the ECG shows this much of the pacemaker's plan ahead of 'now'
LANE_DANGER, LANE_TIMER = -1.95, -2.6


def expectation(scn, mode, lrl, magnet):
    """What a working pacemaker should do for this patient, in one sentence."""
    if mode == "off":
        return "Pacemaker is off: nothing protects this heart."
    if magnet or mode == "voo":
        return "Fixed-rate test: pulses on a clock even when the heart beats. Expect wasted or badly timed pulses."
    if scn in ("normal", "fast"):
        return "Expected: no blue pulses. The heart is fine, so the pacemaker should stay quiet."
    if scn == "brady":
        return (f"Expected: a pulse whenever the heart is slower than {lrl} a minute." if mode == "vvi" else
                "Expected: pulses to the top chambers only; the heart's own wiring carries each beat down.")
    if scn == "arrest":
        return "Expected: pulses only during the gaps, nothing while the heart beats on its own."
    if mode == "ddd":
        return {"block": "Expected: a pulse 0.18 s after every top-chamber beat, so the rate follows them (80 a minute).",
                "block_ex": "Expected: pulses follow the top chambers up to 110 a minute.",
                "block_tachy": "Expected: follows the top chambers up to the 120 a minute safety limit, then skips some."}[scn]
    return f"Expected: a pulse every {60 / lrl:.1f} s, keeping the heart at {lrl} beats a minute."


def card(title=None):
    f = QtWidgets.QFrame(); f.setObjectName("card")
    lay = QtWidgets.QVBoxLayout(f); lay.setContentsMargins(16, 12, 16, 16); lay.setSpacing(8)
    if title:
        lay.addWidget(label(title, 15, TXT, QtGui.QFont.Medium))
    return f, lay


def trace_segments(snap, loop, since_us=None):
    """Board trace -> [(t1_us, t2_us, row)] and the time it is known up to.

    FreeRTOS: the trace is sent by the telemetry task, so its own switch-in is always the
    last entry and what ran after it is unknown: the data ends there. Super-loop: the loop
    marks a step and stays in it, so the last step really runs until 'now'."""
    tr, names = snap["trace"], snap["task_names"]
    if not tr or snap["board_now"] is None:
        return None, []
    ref = max(snap["board_now"], tr[-1][0]) if loop else tr[-1][0]
    if since_us is not None:
        tr = tr[max(bisect.bisect_left(tr, since_us, key=lambda e: e[0]) - 1, 0):]
    segs = []
    for (t1, a), (t2, _) in zip(tr, tr[1:] + ([(ref, -1)] if loop else [])):
        r = STEP_ROW.get(a) or TASK_ROW.get(names.get(a))
        if r:
            segs.append((t1, t2, r))
    return ref, segs


def shares(segs, ref, window_us=1_000_000):
    out = {r: 0.0 for r in ROWS}
    for t1, t2, r in segs:
        a, b = max(t1, ref - window_us), min(t2, ref)
        if b > a:
            out[r] += b - a
    return {r: 100 * v / window_us for r, v in out.items()}


# --------------------------------------------------------------------- diagram

class BoardDiagram(QtWidgets.QWidget):
    """How a heartbeat travels through the board. Drawn on a 600x440 canvas, scaled to fit."""
    VW, VH = 600, 440
    ANIM_S = 0.8                         # dots are slowed down so the eye can follow them

    HEART = (16, 24, 120, 64)
    INT = (196, 24, 150, 64)
    RIGHT = (406, 24, 178, 64)           # pacing task (RTOS) or inbox (super-loop)
    TIMER_R = (406, 128, 178, 56)
    TIMER_L = (196, 108, 150, 52)
    PATHS = {
        "rtos_beat": [(136, 56), (406, 56)],
        "rtos_pulse": [(495, 128), (495, 72), (430, 72), (430, 108), (76, 108), (76, 88)],
        "loop_beat": [(136, 56), (406, 56)],
        "loop_take": [(495, 88), (495, 200), (375, 200)],
        "loop_pulse": [(225, 200), (76, 200), (76, 88)],
    }
    LOOP_STEPS = ["Pacing", "Telemetry", "Analysis", "ECG download", "Commands"]
    LOOP_TITLES = ["1  Check inbox, pulse", "2  Telemetry", "3  Analysis", "4  ECG download", "5  Commands"]

    def __init__(self):
        super().__init__()
        self.st = {}
        self.tokens = []                 # (t0, path, colour)
        self.flash = None                # (t0, text)
        self.setMinimumSize(520, 380)

    def set_state(self, **st):
        self.st = st
        self.tokens = [t for t in self.tokens if st["now"] - t[0] < self.ANIM_S]
        self.update()

    def add_token(self, now, path, colour, flash_text=None, flash_delay=0.0):
        self.tokens.append((now, path, colour))
        if flash_text:
            self.flash = (now + flash_delay, flash_text)

    # drawing helpers
    def box(self, p, r, title, sub=None, hl=None, sub_color=None, hl_alpha=0.2):
        rect = QtCore.QRectF(*r)
        p.setPen(QtGui.QPen(qc(TXT, 0.12), 1)); p.setBrush(qc(RAISED)); p.drawRoundedRect(rect, 8, 8)
        if hl:
            p.setPen(QtGui.QPen(qc(hl), 1.5)); p.setBrush(qc(hl, hl_alpha)); p.drawRoundedRect(rect, 8, 8)
        p.setPen(qc(TXT)); p.setFont(font(14, weight=QtGui.QFont.Medium))
        p.drawText(rect.adjusted(10, 7, -8, 0), QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop, title)
        if sub:
            p.setPen(qc(sub_color or TXT2)); p.setFont(font(12))
            p.drawText(rect.adjusted(10, 27, -8, -4), QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop | QtCore.Qt.TextWordWrap, sub)

    def arrow(self, p, pts, colour=MUTED, text=None, at=None, width=1.5):
        pts = [QtCore.QPointF(*q) for q in pts]
        p.setPen(QtGui.QPen(qc(colour), width)); p.setBrush(QtCore.Qt.NoBrush)
        for a, b in zip(pts, pts[1:]):
            p.drawLine(a, b)
        a, b = pts[-2], pts[-1]
        ang = math.atan2(b.y() - a.y(), b.x() - a.x())
        head = [b, b - QtCore.QPointF(math.cos(ang - 0.45) * 9, math.sin(ang - 0.45) * 9),
                b - QtCore.QPointF(math.cos(ang + 0.45) * 9, math.sin(ang + 0.45) * 9)]
        p.setBrush(qc(colour)); p.setPen(QtCore.Qt.NoPen); p.drawPolygon(QtGui.QPolygonF(head))
        if text:
            p.setPen(qc(MUTED)); p.setFont(font(12))
            p.drawText(QtCore.QPointF(*at), text)

    def point_on(self, path, f):
        pts = self.PATHS[path]
        segs = [math.dist(a, b) for a, b in zip(pts, pts[1:])]
        d = f * sum(segs)
        for (a, b), L in zip(zip(pts, pts[1:]), segs):
            if d <= L:
                k = d / L if L else 0
                return QtCore.QPointF(a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k)
            d -= L
        return QtCore.QPointF(*pts[-1])

    def draw_tokens(self, p):
        now = self.st["now"]
        for t0, path, colour in self.tokens:
            pt = self.point_on(path, min(1.0, max(0.0, (now - t0) / self.ANIM_S)))
            p.setPen(QtCore.Qt.NoPen); p.setBrush(qc(colour, 0.25)); p.drawEllipse(pt, 11, 11)
            p.setBrush(qc(colour)); p.drawEllipse(pt, 6, 6)

    def flash_level(self):
        if not self.flash:
            return 0.0, ""
        dt = self.st["now"] - self.flash[0]
        return (max(0.0, 1 - dt / 1.2) if dt >= 0 else 0.0), self.flash[1]

    def paintEvent(self, _):
        if not self.st:
            return
        p = QtGui.QPainter(self); p.setRenderHint(QtGui.QPainter.Antialiasing)
        sc = min(self.width() / self.VW, self.height() / self.VH)
        p.translate((self.width() - self.VW * sc) / 2, (self.height() - self.VH * sc) / 2); p.scale(sc, sc)
        self.box(p, self.HEART, "Heart", "simulated on the laptop")
        self.box(p, self.INT, "Interrupt", "notes the exact time of each beat")
        (self.paint_loop if self.st["sched"] == "loop" else self.paint_rtos)(p)
        self.draw_tokens(p)
        p.end()

    def timer_text(self):
        due = self.st.get("due_in")
        if due is None:
            return ("times pulses from the top chambers" if self.st.get("mode") == "ddd" else "not counting"), None
        if due >= -0.005:
            return f"pulse in {max(due, 0):.2f} s if no beat", None
        return f"pulse overdue by {-due:.2f} s", ALARM

    def paint_rtos(self, p):
        lvl, text = self.flash_level()
        self.box(p, self.RIGHT, "Pacing task", text if lvl > 0 else "highest priority: runs the moment it's needed",
                 hl=PACE if lvl > 0 else None, hl_alpha=0.25 * lvl)
        sub, col = self.timer_text()
        self.box(p, self.TIMER_R, "Timer", sub, sub_color=col)
        self.arrow(p, [(136, 56), (196, 56)], text="beat", at=(150, 46))
        self.arrow(p, [(346, 56), (406, 56)], text="wake up", at=(352, 46))
        self.arrow(p, [(495, 128), (495, 88)], text="time's up", at=(500, 114))
        self.arrow(p, [(430, 88), (430, 108), (76, 108), (76, 88)], colour=PACE, text="pulse to the heart", at=(196, 124))

        frame = QtCore.QRectF(16, 196, 568, 206)
        p.setPen(QtGui.QPen(qc(TXT, 0.10), 1, QtCore.Qt.DashLine)); p.setBrush(QtCore.Qt.NoBrush)
        p.drawRoundedRect(frame, 10, 10)
        p.setPen(qc(TXT2)); p.setFont(font(13))
        p.drawText(QtCore.QPointF(28, 218), "Other jobs, lower priority. They run only while the pacing task waits,")
        p.drawText(QtCore.QPointF(28, 234), "and are paused the instant it needs the CPU.")
        share, current = self.st["shares"], self.st["current"]
        for i, r in enumerate(["Analysis", "ECG download", "Telemetry", "Commands", "Watchdog check", "Waiting"]):
            x, y = 28 + (i % 3) * 186, 248 + (i // 3) * 76
            on = r == current
            self.box(p, (x, y, 172, 66), r, f"{share.get(r, 0):.0f} % of CPU" + ("  ·  busy now" if on else ""),
                     hl=TXT2 if on else None, hl_alpha=0.10)
            p.setPen(QtCore.Qt.NoPen); p.setBrush(qc(TXT, 0.08)); p.drawRect(QtCore.QRectF(x + 10, y + 54, 152, 3))
            p.setBrush(qc(TXT2)); p.drawRect(QtCore.QRectF(x + 10, y + 54, 152 * min(share.get(r, 0), 100) / 100, 3))
        p.setPen(qc(MUTED)); p.setFont(font(12))
        p.drawText(QtCore.QPointF(16, 428), "Dots are slowed down: on the board a beat reaches the pacing task in about 0.01 ms.")

    def paint_loop(self, p):
        inbox_n, inbox_age = self.st["inbox"]
        late = inbox_n and inbox_age > 0.1
        self.box(p, self.RIGHT, "Inbox", "empty" if not inbox_n else
                 f"{inbox_n} beat{'s' if inbox_n > 1 else ''} waiting, {inbox_age:.1f} s",
                 hl=WARN if late else None, sub_color=WARN if late else None)
        sub, col = self.timer_text()
        self.box(p, self.TIMER_L, "Timer", sub, sub_color=col, hl=ALARM if col else None, hl_alpha=0.12)
        self.arrow(p, [(136, 56), (196, 56)], text="beat", at=(150, 46))
        self.arrow(p, [(346, 56), (406, 56)], text="store", at=(356, 46))
        self.arrow(p, [(495, 88), (495, 200), (375, 200)], text="picked up at step 1", at=(386, 150))
        self.arrow(p, [(271, 160), (271, 176)])
        self.arrow(p, [(225, 200), (76, 200), (76, 88)], colour=PACE, text="pulse", at=(90, 192))

        cx, cy, rx, ry = 300, 300, 215, 100
        centres = [(cx + rx * math.cos(math.radians(a)), cy + ry * math.sin(math.radians(a)))
                   for a in (-90, -18, 54, 126, 198)]
        for i in range(5):
            a, b = centres[i], centres[(i + 1) % 5]
            d = math.dist(a, b); ux, uy = (b[0] - a[0]) / d, (b[1] - a[1]) / d
            self.arrow(p, [(a[0] + ux * 62, a[1] + uy * 30), (b[0] - ux * 62, b[1] - uy * 30)], colour=LINE)
        current, run_s, share = self.st["current"], self.st["current_s"], self.st["shares"]
        for i, (row, title) in enumerate(zip(self.LOOP_STEPS, self.LOOP_TITLES)):
            x, y = centres[i]
            on = row == current
            stuck = on and run_s > 0.2
            self.box(p, (x - 75, y - 24, 150, 48), title,
                     (f"running {run_s:.1f} s" if stuck else "running") if on else f"{share.get(row, 0):.0f} % of CPU",
                     hl=(WARN if stuck else PACE if row == "Pacing" else TXT2) if on else None,
                     sub_color=WARN if stuck else None, hl_alpha=0.18)
        p.setFont(font(13))
        r = QtCore.QRectF(cx - 120, cy - 34, 240, 80)
        if current in self.LOOP_STEPS and run_s > 0.2:
            p.setPen(qc(WARN))
            msg = f"Stuck in {current} for {run_s:.1f} s.\nNothing else can run, not even pacing."
        else:
            p.setPen(qc(TXT2))
            msg = "One step at a time, in order.\nA slow step makes all the others wait."
        p.drawText(r, QtCore.Qt.AlignCenter | QtCore.Qt.TextWordWrap, msg)
        p.setPen(qc(MUTED)); p.setFont(font(12))
        p.drawText(QtCore.QPointF(16, 428), "The loop picks up beats and sends pulses only when it reaches step 1.")


# ----------------------------------------------------------------- checklist

class Check(QtWidgets.QWidget):
    def __init__(self, title, why):
        super().__init__()
        lay = QtWidgets.QGridLayout(self); lay.setContentsMargins(0, 4, 0, 4)
        lay.setHorizontalSpacing(12); lay.setVerticalSpacing(2)
        self.icon = QtWidgets.QLabel(); self.icon.setFixedSize(22, 22); self.icon.setAlignment(QtCore.Qt.AlignCenter)
        self.icon.setFont(font(13, weight=QtGui.QFont.DemiBold))
        self.title = label(title, 14, TXT); self.detail = label("", 12, TXT2, wrap=True)
        lay.addWidget(self.icon, 0, 0, 2, 1, QtCore.Qt.AlignTop); lay.addWidget(self.title, 0, 1); lay.addWidget(self.detail, 1, 1)
        lay.setColumnStretch(1, 1)
        self.setToolTip(why)
        self.set("na", "")

    def set(self, state, detail):
        """state: ok | bad | warn | na"""
        sym, col = {"ok": ("✓", ECG), "bad": ("✕", ALARM), "warn": ("!", WARN), "na": ("–", MUTED)}[state]
        self.icon.setText(sym)
        self.icon.setStyleSheet(f"color: {col}; border: 1px solid {col}; border-radius: 11px")
        self.detail.setText(detail)


# -------------------------------------------------------------------- window

class Monitor(QtWidgets.QMainWindow):
    def __init__(self, sess: Session, scenario: str):
        super().__init__()
        self.s = sess
        self.setWindowTitle("Pacemaker on an STM32: live monitor")
        pg.setConfigOptions(antialias=True, background=CARD, foreground=MUTED)
        self.scn = scenario
        self.seen_info = 0.0; self.seen_events = 0
        self.last_marker_t = 0.0; self.last_sent_t = 0.0
        self.magnet_on = False

        central = QtWidgets.QWidget(); self.setCentralWidget(central)
        outer = QtWidgets.QVBoxLayout(central); outer.setContentsMargins(16, 16, 16, 16); outer.setSpacing(12)

        # verdict banner
        self.banner = QtWidgets.QFrame(); self.banner.setObjectName("banner")
        bl = QtWidgets.QHBoxLayout(self.banner); bl.setContentsMargins(20, 12, 16, 12); bl.setSpacing(16)
        txt = QtWidgets.QVBoxLayout(); txt.setSpacing(2)
        self.v_title = label("Connecting to the board", 20, TXT, QtGui.QFont.Medium)
        self.v_title.setTextFormat(QtCore.Qt.RichText)
        self.v_detail = label("", 14, TXT2, wrap=True)
        txt.addWidget(self.v_title); txt.addWidget(self.v_detail)
        bl.addLayout(txt, 1)
        self.since = label("", 12, MUTED)
        bl.addWidget(self.since, 0, QtCore.Qt.AlignVCenter)
        again = QtWidgets.QPushButton("Start over"); again.setToolTip("Clear all counters and judge from now on")
        again.clicked.connect(lambda: self.restart("Counters cleared"))
        helpb = QtWidgets.QPushButton("How to read this"); helpb.clicked.connect(self.show_help)
        for b in (again, helpb):
            b.setFocusPolicy(QtCore.Qt.NoFocus); bl.addWidget(b)
        outer.addWidget(self.banner)

        self.caption = label("", 16, TXT, QtGui.QFont.Medium, wrap=True)
        self.caption.setStyleSheet(f"color: {TXT}; background: {RAISED}; padding: 10px 16px; border-radius: 10px")
        self.caption.hide(); outer.addWidget(self.caption)

        body = QtWidgets.QHBoxLayout(); body.setSpacing(12); outer.addLayout(body, 1)
        left = QtWidgets.QVBoxLayout(); left.setSpacing(12); body.addLayout(left, 1)

        # ---- patient card ---------------------------------------------
        pc, pl0 = card()
        prow = QtWidgets.QHBoxLayout(); prow.setSpacing(16); pl0.addLayout(prow, 1)
        self.heart = HeartView(); self.heart.setFixedWidth(300)
        self.heart.setToolTip("Green: the heart started this beat itself. Blue: a pacemaker pulse started it.\n"
                              "The heart's own signal starts at the natural pacemaker and passes a relay to "
                              "the pumping chambers. In heart block the relay is broken.")
        prow.addWidget(self.heart)
        pl = QtWidgets.QVBoxLayout(); pl.setSpacing(8); prow.addLayout(pl, 1)
        head = QtWidgets.QHBoxLayout(); head.setSpacing(16)
        ht = QtWidgets.QVBoxLayout(); ht.setSpacing(4)
        ht.addWidget(label("The patient's heart (simulated on the laptop)", 15, TXT, QtGui.QFont.Medium))
        self.need = label("", 13, TXT2, wrap=True); ht.addWidget(self.need)
        self.expect = label("", 13, TXT, wrap=True); ht.addWidget(self.expect)
        head.addLayout(ht, 1)
        hr = QtWidgets.QVBoxLayout(); hr.setSpacing(0)
        hrrow = QtWidgets.QHBoxLayout(); hrrow.setSpacing(6)
        self.hr = QtWidgets.QLabel("--"); self.hr.setFont(font(44, MONO, QtGui.QFont.Medium))
        self.hr.setStyleSheet(f"color: {ECG}")
        hrrow.addStretch(1); hrrow.addWidget(self.hr); hrrow.addWidget(label("beats/min", 13), 0, QtCore.Qt.AlignBottom)
        hr.addLayout(hrrow); self.hr_note = label("", 12, MUTED); hr.addWidget(self.hr_note, 0, QtCore.Qt.AlignRight)
        head.addLayout(hr)
        pl.addLayout(head)
        self.p_ecg = pg.PlotWidget(); self.p_ecg.setMinimumHeight(190)
        self.p_ecg.setYRange(-3.0, 2.3, padding=0); self.p_ecg.setXRange(-WINDOW_S, FUTURE_S, padding=0.01)
        self.p_ecg.hideAxis("left"); self.p_ecg.showGrid(x=True, y=False, alpha=0.08)
        self.p_ecg.setLabel("bottom", "seconds  (0 = now; to the right, what the pacemaker plans next)", color=MUTED); self.p_ecg.setMouseEnabled(False, False)
        self.p_ecg.hideButtons(); self.style_axes(self.p_ecg)
        self.ecg_curve = self.p_ecg.plot(pen=pg.mkPen(ECG, width=2))
        self.spikes = self.p_ecg.plot(pen=pg.mkPen(PACE, width=2), connect="pairs")
        self.aspikes = self.p_ecg.plot(pen=pg.mkPen(APACE, width=2), connect="pairs")
        self.noticed = pg.ScatterPlotItem(size=9, symbol="t1", brush=TXT, pen=None)
        self.danger = pg.ScatterPlotItem(size=16, symbol="x", pen=pg.mkPen(ALARM, width=3))
        self.pause_pts = pg.ScatterPlotItem(size=12, symbol="s", brush=WARN, pen=None)
        for it in (self.noticed, self.danger, self.pause_pts):
            self.p_ecg.addItem(it)
        # timing lanes under the ECG, like the marker channel on a real pacemaker programmer
        self.p_ecg.addItem(pg.InfiniteLine(0, angle=90, pen=pg.mkPen(TXT2, width=1, style=QtCore.Qt.DotLine)))
        self.lane_danger = self.p_ecg.plot(pen=pg.mkPen(qc(ALARM, 0.6), width=5), connect="pairs")
        self.lane_paced = self.p_ecg.plot(pen=pg.mkPen(PACE, width=2), connect="pairs")
        self.lane_reset = self.p_ecg.plot(pen=pg.mkPen(TXT2, width=2), connect="pairs")
        self.lane_deaf = self.p_ecg.plot(pen=pg.mkPen(MUTED, width=6), connect="pairs")
        self.lane_open = self.p_ecg.plot(pen=pg.mkPen(PACE, width=2, style=QtCore.Qt.DashLine), connect="pairs")
        self.lane_ends = pg.ScatterPlotItem(size=11, symbol="|", pen=pg.mkPen(TXT2, width=2))
        self.p_ecg.addItem(self.lane_ends)
        self.lane_due = pg.TextItem("", color=PACE, anchor=(1, 1)); self.lane_due.setFont(font(11))
        self.lane_lbl = []
        for y, txt in ((LANE_DANGER, "moments a pulse would be dangerous (heart recovering)"),
                       (LANE_TIMER, "")):
            t = pg.TextItem(txt, color=MUTED, anchor=(0, 1)); t.setFont(font(11)); t.setPos(-WINDOW_S + 0.02, y + 0.1)
            self.p_ecg.addItem(t); self.lane_lbl.append(t)
        self.p_ecg.addItem(self.lane_due)
        pl.addWidget(self.p_ecg, 1)
        legend = QtWidgets.QHBoxLayout(); legend.setSpacing(20)
        for sym, col, text in [("━", ECG, "heartbeat"), ("┃", PACE, "pacemaker pulse"),
                               ("▲", TXT, "board noticed a natural beat"), ("■", WARN, "no beat for over 2 s"),
                               ("✕", ALARM, "pulse at a dangerous moment")]:
            legend.addWidget(QtWidgets.QLabel(f'<span style="color:{col}">{sym}</span>&nbsp; '
                                              f'<span style="color:{TXT2}">{text}</span>'))
        legend.addStretch(1); pl.addLayout(legend)
        self.heart_shown = None
        left.addWidget(pc, 4)

        # ---- board card ------------------------------------------------
        bc, blay = card()
        bhead = QtWidgets.QHBoxLayout(); bhead.setSpacing(16); blay.addLayout(bhead)
        bht = QtWidgets.QVBoxLayout(); bht.setSpacing(4); bhead.addLayout(bht, 1)
        self.board_title = label("", 15, TXT, QtGui.QFont.Medium); bht.addWidget(self.board_title)
        self.board_sub = label("", 13, TXT2, wrap=True); bht.addWidget(self.board_sub)
        vseg = QtWidgets.QHBoxLayout(); vseg.setSpacing(0); bhead.addLayout(vseg)
        self.view_btns = []
        for i, (text, tip) in enumerate([("What the CPU did", "Which job ran when, from the board's own trace"),
                                         ("Priorities && queues", "Each task's priority and state, the interrupts "
                                                                 "that wake them, and the command queue"),
                                         ("Response times", "How fast the board reacts to beats and deadlines")]):
            b = QtWidgets.QPushButton(text); b.setCheckable(True); b.setToolTip(tip)
            b.setObjectName("segL" if i == 0 else "segR" if i == 2 else "segM"); b.setFocusPolicy(QtCore.Qt.NoFocus)
            b.clicked.connect(lambda _, i=i: self.set_view(i))
            vseg.addWidget(b); self.view_btns.append(b)
        self.view_btns[0].setChecked(True)
        brow = QtWidgets.QHBoxLayout(); brow.setSpacing(16); blay.addLayout(brow, 1)
        self.diagram = BoardDiagram(); brow.addWidget(self.diagram, 5)
        self.views = QtWidgets.QStackedWidget(); brow.addWidget(self.views, 6)
        cw = QtWidgets.QWidget(); charts = QtWidgets.QVBoxLayout(cw); charts.setContentsMargins(0, 0, 0, 0)
        charts.setSpacing(6); self.views.addWidget(cw)
        ticks = [[(len(ROWS) - 1 - i, r) for i, r in enumerate(ROWS)]]
        self.tl_title = label("What the CPU did, second by second", 13, TXT2)
        self.p_tl = pg.PlotWidget(); self.p_tl.hideButtons()
        self.p_tl.setXRange(-WINDOW_S, 0); self.p_tl.setMouseEnabled(False, False)
        self.p_tl.getAxis("left").setTicks(ticks); self.p_tl.setYRange(-0.6, len(ROWS) - 0.4)
        self.p_tl.setLabel("bottom", "seconds ago", color=MUTED); self.style_axes(self.p_tl)
        self.tl_wait = [self.p_tl.plot(pen=pg.mkPen(qc(TXT2, 0.35), width=2), connect="pairs") for r in ROWS]
        self.tl_ready = [self.p_tl.plot(pen=pg.mkPen(qc(WARN, 0.75), width=8), connect="pairs") for r in ROWS]
        self.tl_rows = [self.p_tl.plot(pen=pg.mkPen(row_color(r), width=8), connect="pairs") for r in ROWS]
        charts.addWidget(self.tl_title); charts.addWidget(self.p_tl, 1)
        self.zoom_title = label("Close-up of the last pulse", 13, TXT2, wrap=True)
        self.p_zoom = pg.PlotWidget(); self.p_zoom.hideButtons()
        self.p_zoom.setXRange(-1.5, 1.5); self.p_zoom.setMouseEnabled(False, False)
        self.p_zoom.getAxis("left").setTicks(ticks); self.p_zoom.setYRange(-0.6, len(ROWS) - 0.4)
        self.p_zoom.setLabel("bottom", "milliseconds around the last pulse", color=MUTED); self.style_axes(self.p_zoom)
        self.zoom_wait = [self.p_zoom.plot(pen=pg.mkPen(qc(TXT2, 0.35), width=2), connect="pairs") for r in ROWS]
        self.zoom_ready = [self.p_zoom.plot(pen=pg.mkPen(qc(WARN, 0.75), width=8), connect="pairs") for r in ROWS]
        self.zoom_rows = [self.p_zoom.plot(pen=pg.mkPen(row_color(r), width=8), connect="pairs") for r in ROWS]
        self.p_zoom.addItem(pg.InfiniteLine(0, angle=90, pen=pg.mkPen(PACE, width=1, style=QtCore.Qt.DashLine)))
        charts.addWidget(self.zoom_title); charts.addWidget(self.p_zoom, 1)
        pw_ = QtWidgets.QWidget(); play = QtWidgets.QVBoxLayout(pw_); play.setContentsMargins(0, 0, 0, 0)
        play.addWidget(label("Live from the board's scheduler trace. Arrows light up when an interrupt wakes a task.",
                             13, TXT2, wrap=True))
        self.prio = PriorityView(); play.addWidget(self.prio, 1)
        self.views.addWidget(pw_)
        self.qfull_seen = 0
        rw_ = QtWidgets.QWidget(); rlay = QtWidgets.QVBoxLayout(rw_); rlay.setContentsMargins(0, 0, 0, 0)
        rlay.setSpacing(6); self.views.addWidget(rw_)
        rlay.addWidget(label("How long each step took, for the last natural beat and the last pulse", 13, TXT2))
        self.resp = ResponseTimes(); rlay.addWidget(self.resp, 4)
        rlay.addWidget(label("How late every pulse was, last 60 s. Top strip: grey = FreeRTOS, amber = super-loop",
                             13, TXT2, wrap=True))
        self.p_late = pg.PlotWidget(); self.p_late.hideButtons(); self.p_late.setMouseEnabled(False, False)
        self.p_late.setXRange(-60, 0, padding=0.01); self.p_late.setYRange(-0.3, 7.0, padding=0)
        self.p_late.getAxis("left").setTicks([[(i, ResponseTimes.TICKS[i]) for i in (0, 3, 6)],
                                              [(i, "") for i in (1, 2, 4, 5)]])
        self.p_late.setLabel("bottom", "seconds ago", color=MUTED); self.style_axes(self.p_late)
        self.p_late.addItem(pg.InfiniteLine(3, angle=0, pen=pg.mkPen(qc(ALARM, 0.6), width=1, style=QtCore.Qt.DashLine)))
        self.late_ok = pg.ScatterPlotItem(size=7, brush=PACE, pen=None)
        self.late_bad = pg.ScatterPlotItem(size=8, brush=ALARM, pen=None)
        self.strip_rtos = self.p_late.plot(pen=pg.mkPen(TXT2, width=5), connect="pairs")
        self.strip_loop = self.p_late.plot(pen=pg.mkPen(WARN, width=5), connect="pairs")
        for it in (self.late_ok, self.late_bad):
            self.p_late.addItem(it)
        rlay.addWidget(self.p_late, 5)
        left.addWidget(bc, 7)

        # ---- right column ---------------------------------------------
        right = QtWidgets.QVBoxLayout(); right.setSpacing(12); right.setContentsMargins(0, 0, 0, 0)
        rw = QtWidgets.QWidget(); rw.setLayout(right); rw.setFixedWidth(400)
        body.addWidget(rw)
        cc, cl = card()
        self.status = label("Checking", 18, TXT, QtGui.QFont.Medium); self.status.setTextFormat(QtCore.Qt.RichText)
        self.status.setToolTip("Operational: every check passes. Degraded: still pacing, but late or wasteful.\n"
                               "Not operational: the heart went unprotected. Off: the pacemaker is switched off.")
        cl.addWidget(self.status)
        cl.setSpacing(2)
        self.checks = {
            "pause": Check("The heart never stopped", "Over 2 s without a beat makes a real patient dizzy or faint."),
            "late": Check("Pulses were on time", f"A pulse more than {LATE_LIMIT_US // 1000} ms late counts as late. "
                                                 "Late pulses mean slow or missing beats."),
            "notice": Check("Natural beats were noticed quickly", "If the board notices a natural beat late, it may "
                                                                    "pulse on top of it."),
            "danger": Check("No pulse at a dangerous moment", "A pulse in the heart's recovery phase (T-wave) can "
                                                               "start a deadly rhythm."),
            "wasted": Check("No wasted pulses", "A pulse right after a natural beat does nothing and wastes battery."),
            "alive": Check("Pacemaker software kept running", "A frozen pacemaker gets rebooted by its watchdog, "
                                                               "with no pulses meanwhile."),
        }
        for c in self.checks.values():
            cl.addWidget(c)
        right.addWidget(cc)

        ctl, form_l = card("Try it")
        form = QtWidgets.QFormLayout(); form.setHorizontalSpacing(12); form.setVerticalSpacing(8)
        form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        form_l.addLayout(form)
        self.sc = QtWidgets.QComboBox()
        for k, v in SCENARIOS.items():
            self.sc.addItem(v.name, k)
        self.sc.setCurrentIndex(list(SCENARIOS).index(scenario))
        self.sc.currentIndexChanged.connect(self.on_scenario)
        form.addRow(self.flabel("Patient"), self.sc)
        self.mode = QtWidgets.QComboBox()
        for code, name, tip in MODES:
            self.mode.addItem(name, code); self.mode.setItemData(self.mode.count() - 1, tip, QtCore.Qt.ToolTipRole)
        self.mode.currentIndexChanged.connect(self.on_mode)
        form.addRow(self.flabel("Pacemaker"), self.mode)
        for c in (self.sc, self.mode):
            c.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            c.setMinimumContentsLength(10)
        self.lrl = QtWidgets.QSpinBox(); self.lrl.setRange(30, 120); self.lrl.setValue(60); self.lrl.setSuffix(" beats/min")
        self.lrl.setToolTip("The pacemaker never lets the heart go slower than this")
        self.lrl.valueChanged.connect(lambda v: (self.s.cmd(f"lrl {v}", wait=0), self.restart(f"Minimum rate set to {v}")))
        form.addRow(self.flabel("Minimum rate"), self.lrl)
        seg = QtWidgets.QHBoxLayout(); seg.setSpacing(0)
        self.sched_btns = []
        for i, (text, tip) in enumerate([("FreeRTOS", "Tasks with priorities: urgent work interrupts slow work"),
                                         ("Super-loop", "No RTOS: one job at a time, in a fixed order")]):
            b = QtWidgets.QPushButton(text); b.setCheckable(True); b.setToolTip(tip)
            b.setObjectName("segL" if i == 0 else "segR")
            b.clicked.connect(lambda _, i=i: self.set_sched(i))
            seg.addWidget(b); self.sched_btns.append(b)
        self.sched_btns[0].setChecked(True); self.sched_code = "rtos"
        form.addRow(self.flabel("Software"), seg)
        lrow = QtWidgets.QHBoxLayout()
        self.load = QtWidgets.QSlider(QtCore.Qt.Horizontal); self.load.setRange(0, 90); self.load.setSingleStep(10)
        self.load.setToolTip("How busy the board is with rhythm analysis in the background")
        self.load_lbl = label("0 %", 13, TXT); self.load_lbl.setFixedWidth(40)
        self.load_lbl.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        self.load.valueChanged.connect(self.on_load)
        lrow.addWidget(self.load); lrow.addWidget(self.load_lbl)
        form.addRow(self.flabel("Busy with work"), lrow)
        btns = QtWidgets.QHBoxLayout(); btns.setSpacing(8)
        b1 = QtWidgets.QPushButton("Doctor downloads ECG"); b1.setToolTip("A 3 s job, like a doctor reading the device")
        b1.clicked.connect(lambda: self.s.cmd("upload", wait=0))
        b2 = QtWidgets.QPushButton("Freeze the analysis"); b2.setToolTip("Simulates a software bug: the analysis code gets stuck forever")
        b2.clicked.connect(lambda: self.s.cmd("hang diag", wait=0))
        btns.addWidget(b1); btns.addWidget(b2); form_l.addLayout(btns)
        self.cmp_btn = QtWidgets.QPushButton("Compare FreeRTOS and super-loop side by side…")
        self.cmp_btn.setToolTip("Runs the same test twice on the board, once each way (about 25 s), then replays both")
        menu = QtWidgets.QMenu(self.cmp_btn)
        for code, text in (("upload", "Doctor downloads ECG (heart block patient)"),
                           ("freeze", "Software bug freezes the analysis"),
                           ("sensing", "Healthy heart during a download")):
            menu.addAction(text, lambda c=code: self.run_compare(c))
        self.cmp_btn.setMenu(menu)
        form_l.addWidget(self.cmp_btn)
        self.magnet = QtWidgets.QCheckBox("Magnet test: fixed 85 beats/min (or blue button)")
        self.magnet.toggled.connect(lambda on: (self.s.cmd(f"magnet {int(on)}", wait=0),
                                                self.restart("Magnet test " + ("on" if on else "off"))))
        form_l.addWidget(self.magnet)
        right.addWidget(ctl)

        ec, el = card("What happened")
        self.log = QtWidgets.QListWidget(); self.log.setWordWrap(True); self.log.setFont(font(12))
        el.addWidget(self.log, 1)
        right.addWidget(ec, 1)

        self.sched_hist = [(sess.now(), "rtos")]
        self.comparing = False; self.replay = None; self.on_replay = None
        self.timer = QtCore.QTimer(self); self.timer.timeout.connect(self.refresh); self.timer.start(33)

    # ---------------------------------------------------------- helpers
    @staticmethod
    def flabel(text):
        w = label(text, 13); w.setFixedWidth(100)
        return w

    @staticmethod
    def style_axes(plot):
        for name in ("left", "bottom"):
            ax = plot.getAxis(name)
            ax.setTextPen(MUTED); ax.setPen(pg.mkPen((237, 237, 237, 28)))
            ax.setStyle(tickFont=font(12), tickTextOffset=8)

    def note(self, text, colour=None):
        item = QtWidgets.QListWidgetItem(f"{self.s.now():6.1f} s   {text}")
        if colour:
            item.setForeground(QtGui.QColor(colour))
        self.log.insertItem(0, item)
        while self.log.count() > 200:
            self.log.takeItem(self.log.count() - 1)

    def restart(self, why):
        self.s.reset_counts()
        self.seen_events = 0
        self.note(why)

    def set_sched(self, i):
        for j, b in enumerate(self.sched_btns):
            b.setChecked(j == i)
        code = ["rtos", "loop"][i]
        if code != self.sched_code:
            self.sched_code = code
            self.sched_hist.append((self.s.now(), code))
            self.s.cmd(f"sched {code}", wait=0)
            self.restart("Switched to " + ("FreeRTOS" if code == "rtos" else "super-loop (no RTOS)"))

    def set_view(self, i):
        for j, b in enumerate(self.view_btns):
            b.setChecked(j == i)
        self.views.setCurrentIndex(i)

    # ---------------------------------------------------------- side-by-side comparison
    def run_compare(self, test="upload"):
        """Run one of the TESTS under FreeRTOS, then as a super-loop, and replay both side by side."""
        if self.comparing:
            return
        self.cmp_test = test; spec = TESTS[test]
        self.comparing = True; self.cmp_btn.setEnabled(False)
        self.saved = (self.sched_code, self.load.value(), self.sc.currentIndex(), self.mode.currentIndex(),
                      self.lrl.value(), self.magnet.isChecked())
        self.sc.setCurrentIndex(list(SCENARIOS).index(spec["scenario"])); self.mode.setCurrentIndex(0)
        self.lrl.setValue(60); self.magnet.setChecked(False); self.load.setValue(spec["load"])
        self.clips = []
        self.cmp_phase(0)

    def cmp_phase(self, i):
        name = ["FreeRTOS", "super-loop"][i]
        self.set_sched(i)
        self.caption.setText(f"Recording the comparison, part {i + 1} of 2: {name}. Please wait about 12 s.")
        self.caption.show()
        QtCore.QTimer.singleShot(3000, lambda: self.cmp_start(i))

    def cmp_start(self, i):
        spec = TESTS[self.cmp_test]
        self.cmp_t0 = self.s.now(); self.cmp_cpu = {}
        self.cmp_collect(i)
        self.cmp_tick = QtCore.QTimer(self); self.cmp_tick.timeout.connect(lambda: self.cmp_collect(i))
        self.cmp_tick.start(400)
        self.s.cmd(spec["job"], wait=0)
        QtCore.QTimer.singleShot(int(spec["secs"] * 1000), lambda: self.cmp_grab(i))

    def cmp_collect(self, i):
        """Keep the CPU trace as it arrives: a watchdog reboot wipes the board's clock and the trace."""
        snap = self.s.snapshot()
        if snap["board_now"] is None:
            return
        _, segs = trace_segments(snap, i == 1, since_us=snap["board_now"] - 4e6)
        b0 = snap["board_now"] - (snap["now"] - self.cmp_t0) * 1e6
        for a, b, r in segs:
            key = (round((a - b0) / 1e6, 4), r)
            self.cmp_cpu[key] = max(self.cmp_cpu.get(key, -1e9), (b - b0) / 1e6)

    def cmp_grab(self, i):
        self.cmp_tick.stop(); self.cmp_collect(i)
        snap = self.s.snapshot()
        cpu = sorted((a, b, r) for (a, r), b in self.cmp_cpu.items() if b > -2.5)
        self.clips.append((["FreeRTOS", "Super-loop (no RTOS)"][i],
                           make_clip(snap, cpu, self.cmp_t0, self.cmp_test, SCENARIOS[self.scn].conducts)))
        if i == 0:
            self.cmp_phase(1); return
        sched, load, sc, mode, lrl, magnet = self.saved
        self.set_sched(0 if sched == "rtos" else 1); self.load.setValue(load); self.sc.setCurrentIndex(sc)
        self.mode.setCurrentIndex(mode); self.lrl.setValue(lrl); self.magnet.setChecked(magnet)
        self.caption.hide(); self.comparing = False; self.cmp_btn.setEnabled(True)
        self.replay = ReplayWindow(self.clips, self.cmp_test, self)
        g = self.geometry(); self.replay.resize(min(1700, g.width() - 40), min(920, g.height() - 40))
        self.replay.show()
        if self.on_replay:
            self.on_replay(self.replay)

    def on_scenario(self, _):
        self.scn = self.sc.currentData()
        self.s.set_scenario(self.scn)
        self.restart("Patient: " + self.sc.currentText())

    def on_mode(self, _):
        self.s.cmd(f"mode {self.mode.currentData()}", wait=0)
        self.restart("Pacemaker mode: " + self.mode.currentText())

    def on_load(self, v):
        self.load_lbl.setText(f"{v} %")
        self.s.cmd(f"load {v}", wait=0)
        self.s.reset_counts(); self.seen_events = 0

    def reapply(self):
        """After a reboot the board is back in its defaults; send the settings this screen shows."""
        for c in (f"sched {self.sched_code}", f"load {self.load.value()}", f"mode {self.mode.currentData()}",
                  f"lrl {self.lrl.value()}", f"magnet {int(self.magnet.isChecked())}"):
            self.s.cmd(c, wait=0)
        self.note("Settings sent to the board again after its reboot")

    def show_help(self):
        QtWidgets.QMessageBox.information(self, "How to read this", HELP_TEXT)

    # ---------------------------------------------------------- refresh
    def refresh(self):
        snap = self.s.snapshot()
        now, o, st = snap["now"], snap["outcomes"], snap["stats"]
        mode, lrl, magnet = self.mode.currentData(), self.lrl.value(), self.magnet.isChecked()
        since = snap["counts_since"]

        # ECG
        t = np.linspace(now - WINDOW_S, now, int(WINDOW_S * FS))
        self.ecg_curve.setData(t - now, ecg(t, snap["beats"]))
        paces = [b.t - now for b in snap["beats"] if b.kind in ("VP", "X") and b.t > now - WINDOW_S]
        self.spikes.setData(np.repeat(paces, 2), np.tile([-1.0, 2.1], len(paces)))
        ap = [b.t - now for b in snap["beats"] if b.kind == "AP" and b.t > now - WINDOW_S]
        self.aspikes.setData(np.repeat(ap, 2), np.tile([-0.5, 1.2], len(ap)))
        seen = [m[0] - now for m in snap["markers"] if m[1] in ("VS", "AS") and m[0] > now - WINDOW_S]
        self.noticed.setData(seen, [-1.3] * len(seen))
        ev = [(e[0] - now, e[1]) for e in snap["events"] if e[0] > now - WINDOW_S]
        bad = [x for x, k in ev if k in ("RT", "NOCAP")]
        self.danger.setData(bad, [2.0] * len(bad))
        pz = [x for x, k in ev if k == "PAUSE"]
        self.pause_pts.setData(pz, [-1.1] * len(pz))

        # heart drawing
        self.heart.set_state(snap["beats"], now, conducts=SCENARIOS[self.scn].conducts,
                             leads="av" if mode == "ddd" else "v", off=mode == "off")
        self.update_lanes(snap, now, mode, lrl, magnet)

        # heart rate
        vbeats = [b.t for b in snap["beats"] if b.kind in ("N", "E", "VP")]
        gap = now - vbeats[-1] if vbeats else 0
        if gap > 1.6:
            if gap > 2.5:
                self.hr.setText("0")
            self.hr.setStyleSheet(f"color: {WARN}")
            self.hr_note.setText(f"no beat for {gap:.1f} s")
        elif len(vbeats) >= 3:
            rate = 60 / float(np.median(np.diff(vbeats[-6:])))
            self.hr.setText(f"{rate:.0f}")
            low = mode != "off" and rate < lrl - 5
            self.hr.setStyleSheet(f"color: {WARN if low else ECG}")
            self.hr_note.setText(f"pacemaker minimum: {lrl}" if mode != "off" else "pacemaker off")
        self.need.setText(PATIENT[self.scn])
        self.expect.setText(expectation(self.scn, mode, lrl, magnet))

        # board view
        loop = self.sched_code == "loop"
        ref, segs = trace_segments(snap, loop, since_us=(snap["board_now"] or 0) - (WINDOW_S + 2) * 1e6)
        if loop:
            self.board_title.setText("Inside the board: super-loop, no RTOS")
            self.board_sub.setText("One loop does every job in a fixed order. While a long job runs, beats wait in the "
                                   "inbox and no pulse can go out.")
        else:
            self.board_title.setText("Inside the board: FreeRTOS")
            self.board_sub.setText("Each job is a task with a priority. Pacing has the highest, so it interrupts whatever "
                                   "is running the moment a beat arrives or a pulse is due.")
        self.update_board(snap, ref, segs, mode, lrl, magnet, loop)
        if self.views.currentIndex() == 2:
            self.update_response(snap, now, mode)

        # checks + verdict
        self.update_checks(snap, o, st, mode, since, loop, segs, ref)
        self.since.setText(f"judging the last {now - since:.0f} s")

        # event log
        for t_i, line in snap["info"]:
            if t_i <= self.seen_info:
                continue
            self.seen_info = t_i
            if line.startswith("I hello") and t_i > 1.0:
                QtCore.QTimer.singleShot(300, self.reapply)
            if line.startswith("I magnet") and line.endswith("0") and not self.magnet_on:
                continue                   # the boot message, not a change
            self.magnet_on = line.endswith("1") if line.startswith("I magnet") else self.magnet_on
            msg, col = self.translate(line)
            if msg:
                item = QtWidgets.QListWidgetItem(f"{t_i:6.1f} s   {msg}")
                if col:
                    item.setForeground(QtGui.QColor(col))
                self.log.insertItem(0, item)
        evs = snap["events"]
        if len(evs) < self.seen_events:
            self.seen_events = 0
        for e in evs[self.seen_events:]:
            text = {"RT": "Pulse hit the heart's recovery phase (dangerous)",
                    "PAUSE": f"Heart stopped for {e[2]:.1f} s",
                    "NOCAP": "Wasted pulse, right after a natural beat"}[e[1]]
            item = QtWidgets.QListWidgetItem(f"{e[0]:6.1f} s   {text}")
            item.setForeground(QtGui.QColor(WARN if e[1] == "PAUSE" else ALARM))
            self.log.insertItem(0, item)
        self.seen_events = len(evs)

    def host_markers(self, snap, now):
        """Board markers placed on the laptop's clock, using the board's own timestamps (not arrival
        times, which in the super-loop can be seconds late)."""
        bn = snap["board_now"]
        if bn is None:
            return []
        return [(now - (bn - m[2]) / 1e6, m[1], m[3]) for m in snap["markers"] if m[0] > snap["boot_t"]]

    def update_lanes(self, snap, now, mode, lrl, magnet):
        lo = now - WINDOW_S - 1
        beats = [b for b in snap["beats"] if b.t > lo - 1]
        x, y = pairs([(a - now, b - now) for a, b in danger_spans(beats) if a < now], LANE_DANGER)
        self.lane_danger.setData(x, y)
        mk = [(t, k) for t, k, _ in self.host_markers(snap, now) if t > lo]
        lp = lane_pieces(mk, mode, magnet, lrl)
        rel = lambda spans: [(a - now, b - now) for a, b, *_ in spans]
        self.lane_paced.setData(*pairs(rel(lp["paced"]) + rel([s for s in lp["avd"] if s[2] == "VP"]), LANE_TIMER))
        self.lane_reset.setData(*pairs(rel(lp["reset"]) + rel([s for s in lp["avd"] if s[2] == "VS"]), LANE_TIMER))
        self.lane_deaf.setData(*pairs(rel([(a, min(b, now)) for a, b in lp["deaf"]]), LANE_TIMER))
        ends = [b - now for _, b in lp["reset"]]
        self.lane_ends.setData(ends, [LANE_TIMER] * len(ends))
        if lp["open"]:
            a, b = lp["open"]
            self.lane_open.setData([a - now, b - now], [LANE_TIMER] * 2)
            due = b - now
            self.lane_due.setText("next pulse due" if due > 0 else "pulse overdue")
            self.lane_due.setColor(PACE if due > -0.05 else ALARM)
            self.lane_due.setPos(min(max(due, 0.05), FUTURE_S), LANE_TIMER + 0.1)
        else:
            self.lane_open.setData([], []); self.lane_due.setText("")
        self.lane_lbl[1].setText(
            "pacemaker is off" if mode == "off" else
            "pacemaker: after each top-chamber beat it waits 0.18 s, then pulses" if mode == "ddd" and not magnet else
            "pacemaker countdown to the next pulse (grey part = not listening)" if mode == "voo" or magnet else
            "pacemaker countdown: restarts when the heart beats, sends a pulse when it runs out "
            "(grey part = not listening)")

    def update_response(self, snap, now, mode):
        mk = self.host_markers(snap, now)
        sense = next((m for m in reversed(snap["markers"]) if m[1] in ("VS", "AS") and m[0] > snap["boot_t"]), None)
        pace = next((m for m in reversed(mk) if m[1] == "VP"), None)
        link = None
        if sense:
            ch = "V" if sense[1] == "VS" else "A"
            sent = [t for t, c in snap["sent"] if c == ch and t <= sense[0]]
            if sent and sense[0] - sent[-1] < 3.0:
                link = max(((sense[0] - sent[-1]) * 1e6 - sense[3]) / 2, 50)
        if link is None and self.s.link_rtt:
            link = self.s.link_rtt * 1e6 / 2
        self.resp.set_rows([
            ("Heartbeat reaches the board", "USB cable, test setup only", link, "link", "not measured yet"),
            ("Board reacts to the beat", "interrupt to pacing logic", sense[3] if sense else None, "board",
             "no natural beat noticed yet"),
            ("Pulse leaves on time", "due time to pulse sent", pace[2] if pace else None, "board", "no pulse yet"),
            ("Pulse reaches the heart", "USB cable, test setup only", link, "link", "not measured yet"),
        ])
        ok = [(t - now, np.log10(max(e, 1))) for t, k, e in mk if k == "VP" and t > now - 60]
        self.late_ok.setData([x for x, y in ok if y < 3], [y for x, y in ok if y < 3])
        self.late_bad.setData([x for x, y in ok if y >= 3], [min(y, 6.6) for x, y in ok if y >= 3])
        spans = {"rtos": [], "loop": []}
        hist = self.sched_hist + [(now, None)]
        for (t1, code), (t2, _) in zip(hist, hist[1:]):
            spans[code].append((max(t1, now - 60) - now, t2 - now))
        self.strip_rtos.setData(*pairs(spans["rtos"], 6.85)); self.strip_loop.setData(*pairs(spans["loop"], 6.85))

    @staticmethod
    def translate(line):
        if line.startswith("I hello"):
            cause = line.split("reset=")[-1]
            return (("Board rebooted by its watchdog: the software had frozen", ALARM) if cause == "watchdog" else
                    (f"Board started ({cause})", None))
        if line.startswith("I upload start"):
            return "Doctor started an ECG download (3 s job)", None
        if line.startswith("I upload done"):
            parts = line.split()
            ms = parts[3] if len(parts) > 3 else ""
            return (f"ECG download finished in {int(ms) / 1000:.1f} s" if ms.isdigit() else "ECG download finished"), None
        if line.startswith("I diag hung"):
            return "Software bug injected: the analysis code is stuck", WARN
        if line.startswith("I magnet"):
            return ("Magnet test on (blue button)" if line.endswith("1") else "Magnet test off"), None
        if line.startswith("W restarted"):
            ms = line.split("after ")[1].split(" ms")[0]
            return f"Watchdog restarted the stuck analysis after {int(ms) / 1000:.1f} s. Pacing never stopped", ECG
        if line.startswith("W ") and "stuck" in line:
            return "Watchdog: a critical job is stuck, the board will reboot", ALARM
        if line.startswith("F "):
            return "Board crashed: " + line[2:], ALARM
        return None, None

    def update_board(self, snap, ref, segs, mode, lrl, magnet, loop):
        now = snap["now"]
        share = shares(segs, ref) if segs else {}
        if loop:
            current = segs[-1][2] if segs else None
            current_s = (ref - segs[-1][0]) / 1e6 if segs else 0.0
        else:   # busiest job over the last 150 ms of trace
            recent = shares(segs, ref, 150_000) if segs else {}
            busy = {r: v for r, v in recent.items() if r not in ("Waiting", "Pacing", "Telemetry")}
            current = max(busy, key=busy.get) if busy and max(busy.values()) > 5 else None
            current_s = 0.0

        # pulse countdown from the last ventricular event, on the board's clock
        due_in = None
        if (mode in ("vvi", "voo") or magnet) and snap["board_now"]:
            vm = [m for m in snap["markers"] if m[0] > snap["boot_t"] and
                  (m[1] == "VP" or (m[1] == "VS" and mode == "vvi" and not magnet))]
            if vm:
                due_in = vm[-1][2] / 1e6 + 60 / (85 if magnet else lrl) - snap["board_now"] / 1e6

        # inbox: beats sent to the board that it has not acknowledged yet
        chambers = ("A", "V") if mode == "ddd" else ("V",)
        acks = [m[0] for m in snap["markers"] if m[1] in ("VS", "VR", "AS", "AR")]
        last_ack = max(acks[-1] if acks else 0.0, snap["counts_since"])
        waiting = [t for t, ch in snap["sent"] if ch in chambers and t > last_ack + 0.003]
        inbox = (len(waiting), now - waiting[0] if waiting else 0.0) if mode in ("vvi", "ddd") else (0, 0.0)

        # animate new heartbeats and pulses
        for t, ch in snap["sent"]:
            if t > self.last_sent_t:
                self.last_sent_t = t
                if ch in chambers and mode in ("vvi", "ddd"):
                    if loop:
                        self.diagram.add_token(now, "loop_beat", ECG)
                    else:
                        self.diagram.add_token(now, "rtos_beat", ECG, "Beat noticed: next pulse postponed",
                                               BoardDiagram.ANIM_S)
        for m in snap["markers"]:
            if m[0] > self.last_marker_t:
                self.last_marker_t = m[0]
                if m[1] in ("VP", "AP"):
                    col = PACE if m[1] == "VP" else APACE
                    if loop:
                        self.diagram.add_token(now, "loop_pulse", col)
                    else:
                        self.diagram.add_token(now, "rtos_pulse", col, "Time's up: pulse sent", BoardDiagram.ANIM_S * 0.2)
                elif loop and m[1] in ("VS", "AS"):
                    self.diagram.add_token(now, "loop_take", ECG)
        self.diagram.set_state(now=now, sched="loop" if loop else "rtos", mode=mode, shares=share,
                               current=current, current_s=current_s, due_in=due_in, inbox=inbox)

        # timeline
        if not segs:
            return
        rows = {r: [] for r in ROWS}
        for t1, t2, r in segs:
            if t2 >= ref - WINDOW_S * 1e6:
                rows[r] += [(t1 - ref) / 1e6, (t2 - ref) / 1e6]
        for i, r in enumerate(ROWS):
            self.tl_rows[i].setData(rows[r], [len(ROWS) - 1 - i] * len(rows[r]))
        self.tl_title.setText("What the CPU did, second by second: each bar is a loop step" if loop else
                              "Each task's state: solid = running, amber = ready (wants the CPU, a higher "
                              "priority task has it), thin line = waiting for an event or its next turn")
        st_segs = [] if loop else self.state_rows(snap, ref - WINDOW_S * 1e6, ref)
        self.fill_states(self.tl_ready, self.tl_wait, st_segs, ref, 1e6)
        self.update_priorities(snap, ref, loop)

        pulses = [m for m in snap["markers"] if m[0] > snap["boot_t"] and m[1] in ("VP", "AP")
                  and segs[0][0] < m[2] < ref - 1600]
        if not pulses:
            self.zoom_title.setText("Close-up of the last pulse: no pulse yet")
            return
        tp, err = pulses[-1][2], pulses[-1][3]
        z = {r: [] for r in ROWS}
        for t1, t2, r in segs:
            if t2 >= tp - 1500 and t1 <= tp + 1500:
                z[r] += [(max(t1, tp - 1500) - tp) / 1000, (min(t2, tp + 1500) - tp) / 1000]
        for i, r in enumerate(ROWS):
            self.zoom_rows[i].setData(z[r], [len(ROWS) - 1 - i] * len(z[r]))
        zs = [(max(a, tp - 1500), min(b, tp + 1500), r, st) for a, b, r, st in st_segs
              if b >= tp - 1500 and a <= tp + 1500]
        self.fill_states(self.zoom_ready, self.zoom_wait, zs, tp, 1000)
        if loop:
            self.zoom_title.setText(f"Close-up of the last pulse: the loop reached the pulse step {fmt_us(err)} late"
                                    if err > LATE_LIMIT_US else
                                    "Close-up of the last pulse: the loop happened to be free, so it was on time")
            return
        for k, (t1, t2, r) in enumerate(segs):
            if r == "Pacing" and t1 - 50 <= tp <= t2 + 50:
                prev = segs[k - 1][2] if k else None
                what = (f"interrupted {prev} for {t2 - t1} µs" if prev not in (None, "Waiting", "Pacing")
                        else f"ran for {t2 - t1} µs")
                self.zoom_title.setText(f"Close-up of the last pulse: the pacing task {what}, sent the pulse "
                                        f"{fmt_us(err)} late, then handed the CPU back")
                break

    def state_rows(self, snap, t0, t1):
        """Ready/waiting segments per timeline row: [(t1, t2, row, state)]."""
        names = snap["task_names"]
        segs, _ = task_states(snap, t0, t1)
        out = []
        for a, b, tid, st, why in segs:
            r = TASK_ROW.get(names.get(tid))
            if r and st != "run" and names.get(tid) not in ("IDLE", "loop") and why != "suspend":
                out.append((a, b, r, st))
        return out

    def fill_states(self, ready_items, wait_items, segs, ref, scale):
        for i, r in enumerate(ROWS):
            y = len(ROWS) - 1 - i
            for items, st in ((ready_items, "ready"), (wait_items, "wait")):
                xs = [x for a, b, rr, s in segs if rr == r and s == st for x in ((a - ref) / scale, (b - ref) / scale)]
                items[i].setData(xs, [y] * len(xs))

    def update_priorities(self, snap, ref, loop):
        if self.views.currentIndex() != 1 or ref is None:
            return
        names, ts = snap["task_names"], snap["task_state"]
        _, cur = task_states(snap, ref - 2e6, ref, loop)
        order = ["pace", "loop"]
        tasks = []
        for tid in sorted((t for t in ts if t in names), key=lambda t: (names[t] not in order,
                                                                       order.index(names[t]) if names[t] in order else 0)):
            st = cur.get(tid, ("wait", None))
            if names[tid] == "loop" and not loop:
                st = ("wait", "suspend")             # parked while FreeRTOS schedules the tasks
            tasks.append((tid, names[tid], ts[tid][0], *st))
        ev = snap["rtos"]
        i0 = bisect.bisect_left(ev, ref - 6e6, key=lambda e: e[0])
        gives, running, queue, qfull_new = [], None, self.prio.queue, False
        for tb, k, tid, arg in ev[i0:]:
            if k == "S" and tid < 240:
                running = tid
            elif k == "G":
                gives.append((tb, tid, arg if arg else f"task:{running}"))
            elif k in "QF" and arg == 1:
                queue = tid
                if k == "F" and tb > self.qfull_seen:
                    self.qfull_seen = tb; qfull_new = True
        self.prio.set_data(tasks, gives, queue, qfull_new, self.s.now())

    def update_checks(self, snap, o, st, mode, since, loop, segs, ref):
        c = self.checks
        perr_max, slat_max = tele_max(st, "perr"), tele_max(st, "slat")
        info = [(t, l) for t, l in snap["all_info"] if t >= since]
        reboots = [l for t, l in info if l.startswith("I hello") and t > 1.0]
        restarts = [l for t, l in info if l.startswith("W restarted")]
        sensed = any(m[1] in ("VS", "AS") and m[0] >= since for m in snap["markers"])

        if o["pauses"]:
            n = o["pauses"]
            c["pause"].set("bad", f"No beat for {o['longest_gap']:.1f} s ({n} time{'s' if n > 1 else ''}). "
                                  "A real patient could faint.")
        else:
            c["pause"].set("ok", f"Longest gap between beats: {o['longest_gap']:.1f} s (limit 2 s)"
                           if o["longest_gap"] else "No gaps over 2 s")
        if not o["paced"] and not o["atrial_paced"]:
            c["late"].set("na", "No pulses needed yet")
        elif perr_max > LATE_LIMIT_US:
            c["late"].set("bad", f"A pulse went out {fmt_us(perr_max)} late (limit 1 ms)")
        else:
            c["late"].set("ok", f"Worst pulse was {fmt_us(perr_max)} late (limit 1 ms)")
        if not sensed:
            c["notice"].set("na", "The heart hasn't beaten on its own yet")
        elif slat_max > NOTICE_LIMIT_US:
            c["notice"].set("bad", f"A beat waited {fmt_us(slat_max)} before the board looked at it")
        else:
            c["notice"].set("ok", f"Every beat noticed within {fmt_us(slat_max)}")
        c["danger"].set("bad" if o["r_on_t"] else "ok",
                        f"{o['r_on_t']} pulse(s) hit the recovery phase. This can trigger a deadly rhythm"
                        if o["r_on_t"] else "No pulse landed in the heart's recovery phase")
        c["wasted"].set("warn" if o["no_capture"] else "ok",
                        f"{o['no_capture']} pulse(s) came right after a natural beat and did nothing"
                        if o["no_capture"] else "Every pulse made the heart beat")
        if reboots:
            c["alive"].set("bad", "The software froze; the watchdog rebooted the board. No pulses meanwhile")
        elif restarts:
            c["alive"].set("ok", "A stuck job was restarted after about 1 s. Pacing never stopped")
        else:
            c["alive"].set("ok", "No freezes, no reboots")

        # verdict: the worst failing check, with the reason when the software explains it
        stuck = ""
        if loop and segs:
            longest = max(((t2 - t1, r) for t1, t2, r in segs if r not in ("Waiting", "Pacing") and t2 > ref - 10e6),
                          default=(0, None))
            if longest[0] > 200_000:
                stuck = f" The super-loop was stuck in {longest[1]} for {longest[0] / 1e6:.1f} s, so it couldn't pace."
        span = snap["now"] - since
        if span < 2:
            self.verdict("wait", "watching the first beats", "Give it a few seconds to judge.")
        elif reboots:
            self.verdict("bad", "the pacemaker froze and rebooted",
                         "A software bug stopped everything. The watchdog restarted the chip, "
                         "but the heart got no pulses meanwhile.")
        elif o["r_on_t"]:
            self.verdict("bad", "a pulse hit the heart at a dangerous moment",
                         "It landed in the recovery phase of a natural beat, which can start a deadly rhythm." + stuck)
        elif o["pauses"]:
            self.verdict("bad", f"the heart went {o['longest_gap']:.1f} s without a beat",
                         "The pacemaker did not fill in the missing beats in time." + stuck)
        elif mode == "off":
            self.verdict("off", "the pacemaker is switched off", "Nothing protects the heart. Choose a mode under Try it.")
        elif perr_max > LATE_LIMIT_US or slat_max > NOTICE_LIMIT_US:
            self.verdict("warn", "pulses are going out late",
                         f"Worst pulse was {fmt_us(perr_max)} late. No harm yet, but a longer job would cause a pause." + stuck)
        elif o["no_capture"]:
            self.verdict("warn", "some pulses are wasted",
                         "Pulses came right after natural beats. Expected in the fixed-rate test.")
        elif o["paced"] or o["atrial_paced"]:
            extra = " A stuck job was restarted without disturbing pacing." if restarts else ""
            self.verdict("ok", "the pacemaker is doing its job",
                         f"Every missing beat was filled in on time (worst {fmt_us(perr_max)} late). "
                         f"Nothing dangerous in the last {span:.0f} s." + extra)
        else:
            self.verdict("ok", "the heart is fine on its own, and the pacemaker is correctly staying quiet",
                         "No pulses were needed. The board noticed every beat.")

    def verdict(self, state, title, detail):
        """Overall status: Operational, Degraded, Not operational, Off or Checking. The banner says why."""
        word, col = STATUS[state]
        self.status.setText(f'<span style="color:{col}">●</span>&nbsp;&nbsp;{word}')
        title = f"{word}: {title}"
        state = "warn" if state == "off" else state
        dot = {"ok": ECG, "warn": WARN, "bad": "#ffffff", "wait": MUTED}[state]
        bg = ALARM if state == "bad" else CARD
        border = {"ok": HAIR, "warn": WARN, "bad": ALARM, "wait": HAIR}[state]
        self.banner.setStyleSheet(f"QFrame#banner {{ background: {bg}; border: 1px solid {border}; border-radius: 12px; }}")
        light = "#ffe9e9" if state == "bad" else None
        self.v_title.setText(f'<span style="color:{dot}">●</span>&nbsp;&nbsp;{title}')
        self.v_title.setStyleSheet(f"color: {'#ffffff' if state == 'bad' else TXT}")
        self.v_detail.setText(detail)
        self.v_detail.setStyleSheet(f"color: {light or TXT2}")
        self.since.setStyleSheet(f"color: {light or MUTED}")


HELP_TEXT = """What a pacemaker does
A heart beats because of an electrical signal. When that signal is missing or too slow, a pacemaker sends a small pulse so the heart beats anyway. Its rule: if a beat is late, pulse on time. Never pulse right after the heart beat, and never during the heart's recovery phase.

What you are looking at
• Top bar: the status and the reason, in one sentence.
• Status card: Operational (every check passes), Degraded (still pacing, but late or wasteful), Not operational (the heart went unprotected) or Off. Below it, six checks: green tick = fine, red cross = problem. Hover a check for why it matters.
• The patient's heart: a simulated ECG. Green is the heart, blue lines are pacemaker pulses. The text above it says what this patient needs.
• Inside the board: how a heartbeat travels through the STM32, and what its CPU did, measured on the board.

The experiment
Set Busy with work to 80 % and press Doctor downloads ECG.
• FreeRTOS: the pacing task interrupts the download for about 0.04 ms, sends the pulse and lets the download carry on. Everything stays green.
• Super-loop: the loop is stuck in the download for 3 s. Beats wait in the inbox, the pulse is overdue, the heart pauses, and the verdict turns red.

Freeze the analysis shows the safety net: FreeRTOS restarts the stuck task while pacing continues; the super-loop freezes until the watchdog reboots the chip."""


STYLE = f"""
QMainWindow {{ background: {BG}; }}
QFrame#card {{ background: {CARD}; border: 1px solid {HAIR}; border-radius: 12px; }}
QComboBox, QSpinBox {{ background: {RAISED}; color: {TXT}; border: 1px solid {HAIR};
    border-radius: 8px; padding: 0 8px; min-height: 32px; }}
QSpinBox {{ padding-right: 24px; }}
QComboBox:hover, QSpinBox:hover {{ border-color: rgba(237,237,237,0.18); }}
QComboBox:focus, QSpinBox:focus {{ border-color: {ECG}; }}
QComboBox QAbstractItemView {{ background: {RAISED}; color: {TXT}; border: 1px solid {HAIR};
    selection-background-color: #2e2e31; outline: 0; }}
QPushButton {{ background: {RAISED}; color: {TXT}; border: 1px solid {HAIR}; border-radius: 8px;
    padding: 0 12px; min-height: 34px; }}
QPushButton:hover {{ background: #2a2a2d; }}
QPushButton:pressed {{ background: #1e1e20; }}
QPushButton:focus {{ border-color: {ECG}; }}
QPushButton#segL {{ border-top-right-radius: 0; border-bottom-right-radius: 0; }}
QPushButton#segR {{ border-top-left-radius: 0; border-bottom-left-radius: 0; border-left: none; }}
QPushButton#segM {{ border-radius: 0; border-left: none; }}
QPushButton:checked {{ background: {TXT}; color: {BG}; border-color: {TXT}; }}
QCheckBox {{ color: {TXT2}; spacing: 8px; min-height: 28px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid rgba(237,237,237,0.28);
    border-radius: 4px; background: {RAISED}; }}
QCheckBox::indicator:checked {{ background: {ECG}; border-color: {ECG}; }}
QSlider::groove:horizontal {{ height: 4px; background: {RAISED}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {TXT2}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {TXT}; width: 14px; margin: -5px 0; border-radius: 7px; }}
QListWidget {{ background: {DEEP}; color: {TXT2}; border: 1px solid {HAIR}; border-radius: 8px; padding: 6px; }}
QListWidget::item {{ padding: 2px 0; }}
QToolTip {{ background: {RAISED}; color: {TXT}; border: 1px solid {HAIR}; padding: 6px; }}
"""


def save_gif(frames, path, ms):
    from PIL import Image
    imgs = []
    for q in frames:
        q = q.convertToFormat(QtGui.QImage.Format_RGB888)
        b = q.bits(); b.setsize(q.byteCount())
        im = Image.frombuffer("RGB", (q.width(), q.height()), bytes(b), "raw", "RGB", q.bytesPerLine())
        imgs.append(im.quantize(colors=128, dither=Image.Dither.NONE))   # no dither: text stays sharp
    imgs[0].save(path, save_all=True, append_images=imgs[1:], duration=ms, loop=0, optimize=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="/dev/ttyACM0")
    ap.add_argument("--scenario", default="block", choices=SCENARIOS)
    ap.add_argument("--screenshot", help="save a PNG after N seconds and quit: file.png:N")
    ap.add_argument("--story", help="record the RTOS-vs-super-loop story as a GIF: out.gif")
    ap.add_argument("--view", type=int, default=0, help="board panel: 0 CPU timeline, 1 priorities, 2 response times")
    ap.add_argument("--compare", help="run the side-by-side comparison, save the replay: out.png or out.gif")
    ap.add_argument("--test", default="upload", choices=["upload", "freeze", "sensing"], help="which comparison")
    ap.add_argument("--demo", help="scripted demo: loop | rtos (80%% load + download at 4 s), "
                                   "bug-loop | bug-rtos (freeze at 4 s), ddd")
    a = ap.parse_args()
    app = QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    pal = QtGui.QPalette()
    for role, col in [(QtGui.QPalette.Window, BG), (QtGui.QPalette.WindowText, TXT),
                      (QtGui.QPalette.Base, CARD), (QtGui.QPalette.AlternateBase, RAISED),
                      (QtGui.QPalette.Text, TXT), (QtGui.QPalette.Button, RAISED),
                      (QtGui.QPalette.ButtonText, TXT), (QtGui.QPalette.Highlight, "#2e3a33"),
                      (QtGui.QPalette.HighlightedText, TXT), (QtGui.QPalette.ToolTipBase, RAISED),
                      (QtGui.QPalette.ToolTipText, TXT)]:
        pal.setColor(role, QtGui.QColor(col))
    app.setPalette(pal)
    app.setFont(font(13))
    app.setStyleSheet(STYLE)
    sess = Session(a.port, a.scenario)
    # Put the board in the state the controls show (it may still be in another mode).
    for c in ("sched rtos", "load 0", "mode vvi", "lrl 60", "magnet 0", "reset"):
        sess.cmd(c)
    sess.link_rtt = sess.ping()
    w = Monitor(sess, a.scenario)
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        w.resize(1880, 1000)
    else:                                  # fit the screen, title bar included
        g = app.primaryScreen().availableGeometry()
        w.resize(min(1880, g.width() - 24), min(1000, g.height() - 48))
    w.show()
    w.set_view(a.view)
    if a.demo == "ddd":
        w.mode.setCurrentIndex(1)
    elif a.demo:
        w.set_sched(1 if a.demo.endswith("loop") else 0)
        w.load.setValue(50 if a.demo.startswith("bug") else 80)
        job = "hang diag" if a.demo.startswith("bug") else "upload"
        QtCore.QTimer.singleShot(4000, lambda: sess.cmd(job, wait=0))
    if a.story:
        frames = []
        steps = [
            (0.0,  None, "FreeRTOS. Patient: complete heart block. The board is 80 % busy with analysis."),
            (4.0,  "upload", "FreeRTOS: the doctor downloads an ECG (3 s job). Pacing interrupts it and stays on time."),
            (10.0, "sched loop", "Same code as a super-loop (no RTOS), same load..."),
            (12.5, "upload", "Super-loop: the download blocks everything. No pulse until it ends."),
            (21.0, None, None),
        ]
        w.load.setValue(80)

        def at(c, text):
            if c is None and text is None:
                save(); return
            if c == "sched loop":
                w.set_sched(1)
            elif c:
                sess.cmd(c, wait=0)
            w.caption.setText(text); w.caption.show()
        for t, c, text in steps:
            QtCore.QTimer.singleShot(int(t * 1000), lambda c=c, text=text: at(c, text))
        grab = QtCore.QTimer()
        grab.timeout.connect(lambda: frames.append(w.grab().toImage().scaledToWidth(960, QtCore.Qt.SmoothTransformation)))
        grab.start(125)

        def save():
            grab.stop()
            save_gif(frames, a.story, 125)
            sess.cmd("sched rtos"); sess.cmd("load 0")
            app.quit()
    if a.compare:
        def recorder(rw):
            frames = []
            grab = QtCore.QTimer(rw)
            grab.timeout.connect(lambda: frames.append(rw.grab().toImage()))

            def finish():
                grab.stop()
                if a.compare.endswith(".gif"):
                    save_gif([f.scaledToWidth(1100, QtCore.Qt.SmoothTransformation) for f in frames], a.compare, 125)
                else:
                    rw.grab().save(a.compare)
                app.quit()
            if a.compare.endswith(".gif"):
                grab.start(125)
            QtCore.QTimer.singleShot(int((rw.T1 - rw.T0 + 1.5) * 1000), finish)
        w.on_replay = recorder
        QtCore.QTimer.singleShot(1500, lambda: w.run_compare(a.test))
    if a.screenshot:
        path, _, secs = a.screenshot.partition(":")
        QtCore.QTimer.singleShot(int(float(secs or 10) * 1000), lambda: (w.grab().save(path), app.quit()))
    rc = app.exec_()
    sess.close()
    sys.exit(rc)


if __name__ == "__main__":
    main()
