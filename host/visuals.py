"""Extra views for the monitor.

HeartView      a drawing of the heart whose chambers squeeze on each beat, with the
               natural wiring, the pacemaker and its leads
ResponseTimes  how long each step of a beat's and a pulse's trip took (log scale)
make_clip /    the same experiment recorded under FreeRTOS and as a super-loop,
ReplayWindow   played back side by side
"""
import math
import time

import numpy as np
import pyqtgraph as pg
from PyQt5 import QtCore, QtGui, QtWidgets

from ecg import ecg
from heart import Beat, VULNERABLE_S
from theme import *  # noqa: F401,F403

VRP_S = 0.25          # pacer.c default: the board ignores the ventricle this long after a V event
AVD_S = 0.18          # pacer.c default: DDD wait from a top-chamber beat to the pulse
V_KINDS = ("N", "E", "VP", "X")
A_KINDS = ("P", "AP")


def qcol(c, alpha=255):
    q = QtGui.QColor(c); q.setAlpha(alpha)
    return q


def mix(a, b, k):
    ca, cb = QtGui.QColor(a), QtGui.QColor(b)
    return QtGui.QColor(*(int(x + (y - x) * k) for x, y in zip(ca.getRgb()[:3], cb.getRgb()[:3])))


def last_of(beats, kinds, now):
    for b in reversed(beats):
        if b.t <= now and b.kind in kinds:
            return b
    return None


# ------------------------------------------------------------------ ECG lanes

def lane_pieces(markers, mode, magnet, lrl):
    """Board markers [(host_t, kind)] -> what the pacemaker's timing lane shows.

    VVI/VOO: a countdown starts at every pulse (and, in VVI, every noticed beat). It ends in a
    pulse when it runs out, or restarts early when the heart beats first. DDD: the short wait
    from a top-chamber beat to the pulse. The first VRP of each countdown is 'not listening'."""
    out = dict(paced=[], reset=[], deaf=[], open=None, avd=[])
    if mode == "off":
        return out
    if mode == "ddd" and not magnet:
        a_ev = [m for m in markers if m[1] in ("AS", "AP")]
        v_ev = [m for m in markers if m[1] in ("VS", "VP")]
        for t, _ in a_ev:
            nxt = next((m for m in v_ev if 0 < m[0] - t < 0.4), None)
            if nxt:
                out["avd"].append((t, nxt[0], nxt[1]))
        out["deaf"] = [(t, t + VRP_S) for t, _ in v_ev]
        return out
    resets = [m for m in markers if m[1] == "VP" or (m[1] == "VS" and mode == "vvi" and not magnet)]
    for (t1, _), (t2, k2) in zip(resets, resets[1:]):
        out["paced" if k2 == "VP" else "reset"].append((t1, t2))
    out["deaf"] = [(t, t + VRP_S) for t, _ in resets]
    if resets:
        t = resets[-1][0]
        out["open"] = (t, t + (60 / 85 if magnet else 60 / lrl))
    return out


def danger_spans(beats):
    """The T-wave after each ventricular beat: a pulse landing here can trigger a deadly rhythm."""
    return [(b.t + VULNERABLE_S[0], b.t + VULNERABLE_S[1]) for b in beats if b.kind in ("N", "E", "VP")]


def pairs(spans, y):
    xs = [x for s in spans for x in s[:2]]
    return np.array(xs, float), np.full(len(xs), y, float)


# ------------------------------------------------------------------ heart

class HeartView(QtWidgets.QWidget):
    """The patient's heart. Colour shows who started the last beat: green the heart, blue the pacemaker."""
    W, H = 300, 392
    DEVICE = QtCore.QRectF(8, 14, 56, 38)
    RA = QtCore.QRectF(80, 58, 96, 78)
    LA = QtCore.QRectF(186, 58, 96, 78)
    SA, AV, BUNDLE_END = QtCore.QPointF(100, 78), QtCore.QPointF(182, 142), QtCore.QPointF(188, 312)
    BREAK = QtCore.QPointF(183, 154)
    V_TIP, A_TIP = QtCore.QPointF(148, 300), QtCore.QPointF(112, 106)

    def __init__(self, caption=True):
        super().__init__()
        self.beats, self.now = [], 0.0
        self.conducts, self.leads, self.off = True, "v", False
        self.show_caption = caption
        self.setMinimumSize(190, 220)

    def set_state(self, beats, now, conducts=True, leads="v", off=False):
        self.beats, self.now, self.conducts, self.leads, self.off = beats, now, conducts, leads, off
        self.update()

    def ventricles(self):
        p = QtGui.QPainterPath()
        p.moveTo(82, 146); p.lineTo(280, 146)
        p.cubicTo(292, 226, 246, 300, 188, 340)
        p.cubicTo(126, 306, 72, 232, 82, 146)
        return p

    @staticmethod
    def pulse(ev, now, fade=0.28):
        """(colour weight, squeeze 0..1) for the chamber whose last event is ev."""
        if ev is None or ev.kind == "X":
            return 0.0, 0.0
        dt = now - ev.t
        if dt < 0:
            return 0.0, 0.0
        return math.exp(-dt / fade), (math.sin(math.pi * dt / 0.35) if dt < 0.35 else 0.0)

    def paintEvent(self, _):
        p = QtGui.QPainter(self); p.setRenderHint(QtGui.QPainter.Antialiasing)
        H = self.H if self.show_caption else self.H - 40
        s = min(self.width() / self.W, self.height() / H)
        p.translate((self.width() - self.W * s) / 2, (self.height() - H * s) / 2); p.scale(s, s)
        now = self.now
        a_ev = last_of(self.beats, A_KINDS, now)
        v_ev = last_of(self.beats, V_KINDS, now)
        outline = QtGui.QPen(qcol(TXT2, 90), 1.5)

        def tint(ev):
            return PACE if ev is not None and ev.kind in ("VP", "AP") else ECG

        # chambers
        ia, sa = self.pulse(a_ev, now)
        for r in (self.RA, self.LA):
            k = 1 - 0.06 * sa
            rr = QtCore.QRectF(0, 0, r.width() * k, r.height() * k); rr.moveCenter(r.center())
            p.setPen(outline); p.setBrush(mix(RAISED, tint(a_ev), 0.6 * ia))
            p.drawRoundedRect(rr, 30, 30)
        iv, sv = self.pulse(v_ev, now)
        p.save()
        c = QtCore.QPointF(182, 230); k = 1 - 0.05 * sv
        p.translate(c); p.scale(k, k); p.translate(-c)
        p.setPen(outline); p.setBrush(mix(RAISED, tint(v_ev), 0.6 * iv))
        p.drawPath(self.ventricles())
        p.setPen(QtGui.QPen(qcol(TXT2, 70), 1.5)); p.drawLine(QtCore.QPointF(182, 148), QtCore.QPointF(188, 326))
        p.restore()

        # the heart's own wiring: natural pacemaker -> relay -> pumping chambers
        wire = QtGui.QPen(qcol(ECG, 110), 2)
        p.setPen(wire); p.drawLine(self.SA, self.AV)
        if self.conducts:
            p.drawLine(self.AV, self.BUNDLE_END)
        else:
            p.drawLine(QtCore.QPointF(184, 166), self.BUNDLE_END)
            p.setPen(QtGui.QPen(qcol(WARN), 2.2))
            b = self.BREAK
            p.drawLine(b + QtCore.QPointF(-5, -5), b + QtCore.QPointF(5, 5))
            p.drawLine(b + QtCore.QPointF(-5, 5), b + QtCore.QPointF(5, -5))
        for pt, on in ((self.SA, a_ev is not None and a_ev.kind == "P" and now - a_ev.t < 0.15), (self.AV, False)):
            p.setPen(QtCore.Qt.NoPen); p.setBrush(qcol(ECG, 255 if on else 150))
            p.drawEllipse(pt, 5, 5)

        # a signal travelling along the wiring
        p.setPen(QtCore.Qt.NoPen)
        if a_ev is not None and a_ev.kind == "P":
            dt = now - a_ev.t
            if 0 <= dt < 0.12:
                p.setBrush(qcol(ECG)); p.drawEllipse(self.SA + (self.AV - self.SA) * (dt / 0.12), 4, 4)
            elif not self.conducts and 0.12 <= dt < 0.45:
                p.setPen(QtGui.QPen(qcol(WARN, int(255 * (1 - (dt - 0.12) / 0.33))), 2)); p.setBrush(QtCore.Qt.NoBrush)
                p.drawEllipse(self.BREAK, 9, 9); p.setPen(QtCore.Qt.NoPen)
        if v_ev is not None and v_ev.kind == "N":
            dt = now - v_ev.t
            if 0 <= dt < 0.1:
                p.setBrush(qcol(ECG)); p.drawEllipse(self.AV + (self.BUNDLE_END - self.AV) * (dt / 0.1), 4, 4)

        # pacemaker and leads
        lead_col = MUTED if self.off else PACE
        flash = v_ev is not None and v_ev.kind in ("VP", "X") and now - v_ev.t < 0.15 or \
            a_ev is not None and a_ev.kind == "AP" and now - a_ev.t < 0.15
        p.setPen(QtGui.QPen(qcol(lead_col, 255 if flash else 150), 1.5)); p.setBrush(qcol(RAISED))
        p.drawRoundedRect(self.DEVICE, 8, 8)
        p.setPen(QtCore.Qt.NoPen); p.setBrush(qcol(lead_col, 255 if flash else 90))
        p.drawEllipse(self.DEVICE.center(), 4, 4)
        lead = QtGui.QPainterPath(QtCore.QPointF(64, 30))
        lead.cubicTo(100, 14, 130, 30, 130, 62); lead.lineTo(134, 140)
        lead.cubicTo(138, 200, 140, 260, self.V_TIP.x(), self.V_TIP.y())
        p.setPen(QtGui.QPen(qcol(lead_col, 170), 2)); p.setBrush(QtCore.Qt.NoBrush); p.drawPath(lead)
        tips = [(self.V_TIP, v_ev, ("VP", "X"))]
        if self.leads == "av":
            al = QtGui.QPainterPath(QtCore.QPointF(64, 38))
            al.cubicTo(92, 34, 110, 56, self.A_TIP.x(), self.A_TIP.y())
            p.drawPath(al)
            tips.append((self.A_TIP, a_ev, ("AP",)))
        for tip, ev, kinds in tips:
            p.setPen(QtCore.Qt.NoPen); p.setBrush(qcol(lead_col)); p.drawEllipse(tip, 4, 4)
            if ev is not None and ev.kind in kinds and 0 <= now - ev.t < 0.35:
                dt = now - ev.t
                p.setPen(QtGui.QPen(qcol(PACE, int(255 * (1 - dt / 0.35))), 2.5)); p.setBrush(QtCore.Qt.NoBrush)
                p.drawEllipse(tip, 5 + 70 * dt, 5 + 70 * dt)

        # labels
        p.setFont(font(12)); p.setPen(qcol(TXT2))
        p.drawText(QtCore.QRectF(0, 54, 72, 18), QtCore.Qt.AlignCenter, "pacemaker")
        p.drawText(QtCore.QRectF(176, 34, 116, 18), QtCore.Qt.AlignCenter, "top chambers")
        p.drawText(QtCore.QRectF(192, 206, 90, 36), QtCore.Qt.AlignCenter, "pumping\nchambers")
        p.setFont(font(11)); p.setPen(qcol(MUTED))
        p.drawText(QtCore.QRectF(0, 76, 76, 32), QtCore.Qt.AlignRight, "natural\npacemaker")
        if self.conducts:
            p.drawText(QtCore.QRectF(194, 150, 90, 16), QtCore.Qt.AlignLeft, "relay")
        else:
            p.setPen(qcol(WARN)); p.drawText(QtCore.QRectF(194, 146, 100, 16), QtCore.Qt.AlignLeft, "relay blocked")

        if not self.show_caption:
            return
        gap = now - v_ev.t if v_ev is not None else None
        if v_ev is None:
            text, col = "Waiting for the first beat", MUTED
        elif gap > 2.0:
            text, col = f"No heartbeat for {gap:.1f} s", ALARM
        elif gap > 1.5 and not self.off:
            text, col = f"No heartbeat for {gap:.1f} s", WARN
        elif v_ev.kind == "VP":
            text, col = "Last beat: started by a pacemaker pulse", PACE
        elif v_ev.kind == "X":
            text, col = "Pulse did nothing: the heart was recovering", ALARM
        elif v_ev.kind == "N":
            text, col = "Last beat: the heart's own signal", ECG
        else:
            text, col = "Last beat: the heart's slow backup rhythm", ECG
        p.setFont(font(14)); p.setPen(qcol(col))
        p.drawText(QtCore.QRectF(-20, 350, self.W + 40, 36), QtCore.Qt.AlignCenter | QtCore.Qt.TextWordWrap, text)


# ------------------------------------------------------------------ response times

class ResponseTimes(QtWidgets.QWidget):
    """Horizontal bars on a log scale, 1 µs to 10 s, with the 1 ms limit marked."""
    TICKS = ["1 µs", "10 µs", "100 µs", "1 ms", "10 ms", "100 ms", "1 s", "10 s"]

    def __init__(self):
        super().__init__()
        self.rows = []
        self.setMinimumHeight(170)

    def set_rows(self, rows):
        """rows: [(title, subtitle, value_us or None, 'board' | 'link', empty_text)]"""
        self.rows = rows
        self.update()

    def paintEvent(self, _):
        p = QtGui.QPainter(self); p.setRenderHint(QtGui.QPainter.Antialiasing)
        w, h = self.width(), self.height()
        lx, rx = 230, w - 80
        top, bottom = 22, h - 26
        span = rx - lx

        def X(us):
            return lx + span * min(max(math.log10(max(us, 1.0)), 0), 7) / 7

        p.setFont(font(11))
        for i, t in enumerate(self.TICKS):
            x = lx + span * i / 7
            p.setPen(QtGui.QPen(qcol(TXT, 18), 1)); p.drawLine(QtCore.QPointF(x, top), QtCore.QPointF(x, bottom))
            p.setPen(qcol(MUTED)); p.drawText(QtCore.QRectF(x - 30, bottom + 4, 60, 16), QtCore.Qt.AlignCenter, t)
        x1 = X(1000)
        p.setPen(QtGui.QPen(qcol(ALARM, 160), 1.2, QtCore.Qt.DashLine))
        p.drawLine(QtCore.QPointF(x1, top - 4), QtCore.QPointF(x1, bottom))
        p.setPen(qcol(ALARM)); p.drawText(QtCore.QRectF(x1 - 50, 0, 100, 16), QtCore.Qt.AlignCenter, "1 ms limit")
        if not self.rows:
            return
        rh = (bottom - top) / len(self.rows)
        for i, (title, sub, v, kind, empty) in enumerate(self.rows):
            y = top + rh * i + rh / 2
            p.setFont(font(13)); p.setPen(qcol(TXT if kind == "board" else TXT2))
            p.drawText(QtCore.QRectF(0, y - 18, lx - 12, 18), QtCore.Qt.AlignRight | QtCore.Qt.AlignBottom, title)
            p.setFont(font(11)); p.setPen(qcol(MUTED))
            p.drawText(QtCore.QRectF(0, y, lx - 12, 16), QtCore.Qt.AlignRight | QtCore.Qt.AlignTop, sub)
            if v is None:
                p.drawText(QtCore.QRectF(lx + 6, y - 9, span, 18), QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, empty)
                continue
            col = (ECG if v < 1000 else ALARM) if kind == "board" else MUTED
            p.setPen(QtCore.Qt.NoPen); p.setBrush(qcol(col, 230 if kind == "board" else 140))
            p.drawRoundedRect(QtCore.QRectF(lx, y - 6, max(X(v) - lx, 3), 12), 3, 3)
            p.setFont(font(13, MONO)); p.setPen(qcol(col if kind == "board" else TXT2))
            p.drawText(QtCore.QRectF(X(v) + 8, y - 10, 120, 20), QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter,
                       ("≈ " if kind == "link" else "") + fmt_us(v))


# ------------------------------------------------------------------ side-by-side replay

# The side-by-side tests. Each runs once under FreeRTOS and once as a super-loop.
TESTS = {
    "upload": dict(
        scenario="block", load=80, job="upload", secs=8.5, band="ECG download running",
        title="Same patient, same pacing code, same download job. Only the software structure differs.",
        sub="Patient with complete heart block, pacemaker minimum 60 beats/min, board 80 % busy with analysis. "
            "The doctor's ECG download (3 s of work) starts at 0 s. Recorded live on the STM32."),
    "freeze": dict(
        scenario="block", load=50, job="hang diag", secs=9.5, band="analysis code frozen",
        title="A software bug freezes the analysis code. Does pacing survive?",
        sub="Patient with complete heart block, pacemaker minimum 60 beats/min, board 50 % busy. At 0 s the "
            "analysis code gets stuck forever (a simulated bug). Recorded live on the STM32."),
    "sensing": dict(
        scenario="normal", load=80, job="upload", secs=8.5, band="ECG download running",
        title="A healthy heart: does the pacemaker still hear it during a download?",
        sub="Normal rhythm, 75 beats/min, so no pulses are needed: the pacemaker should only listen. Board 80 % "
            "busy, ECG download (3 s of work) at 0 s. Recorded live on the STM32."),
}


def make_clip(snap, cpu, t0, test, conducts, before=2.0):
    """One recorded run. cpu: [(t1_s, t2_s, row)] already relative to t0. Times are seconds from t0."""
    now = snap["now"]
    beats = [Beat(b.t - t0, b.kind) for b in snap["beats"] if t0 - before - 1 <= b.t <= now]
    win = [m for m in snap["markers"] if m[0] >= t0 - before]
    errs = [m[3] for m in win if m[1] == "VP"]
    lats = [m[3] for m in win if m[1] == "VS"]
    vt = [b.t for b in beats if b.kind in ("N", "E", "VP") and b.t >= -before - 1]
    gaps = np.diff(vt) if len(vt) > 1 else np.array([0.0])
    info = [(t - t0, l) for t, l in snap["info"] if t >= t0]
    reboot = next((t for t, l in info if l.startswith("I hello")), None)
    restart = next((t for t, l in info if l.startswith("W restarted")), None)
    bad = [e for e in snap["events"] if e[0] >= t0 - before and e[1] in ("RT", "NOCAP")]
    # beats the board never reported: sent V beats vs. V markers (noticed or ignored-in-refractory)
    sent = [t for t, ch in snap["sent"] if ch == "V" and t0 - before <= t <= now - 1.0]
    heard = [m for m in snap["markers"] if m[1] in ("VS", "VR") and t0 - before <= m[0] <= now]
    if test == "freeze":
        band = (0.0, reboot if reboot is not None else restart if restart is not None else 1.0)
    else:
        dl = [(a, b) for a, b, r in cpu if r == "ECG download" and b > -0.5]
        band = (min(a for a, _ in dl), max(b for _, b in dl)) if dl else (0.0, 3.0)
    return dict(beats=beats, cpu=cpu, worst_us=max(errs) if errs else 0, longest_gap=float(gaps.max()),
                worst_sense_us=max(lats) if lats else 0, paces=len(errs), bad=len(bad), reboot=reboot,
                missed=max(len(sent) - len(heard), 0), beats_sent=len(sent),
                restart=restart, band=band, test=test, conducts=conducts, end=(now - t0))


def verdict(c):
    """(ok, headline, explanation) for one recorded run, in plain words."""
    t, (d0, d1) = c["test"], c["band"]
    if t == "freeze":
        if c["reboot"] is not None:
            return (False, f"✕  The whole board froze. Heart went {c['longest_gap']:.1f} s without a beat.",
                    f"Nothing could run, so the watchdog rebooted the chip after {c['reboot']:.1f} s. "
                    "No pulses until it was back.")
        ok = c["longest_gap"] <= 2.0 and c["worst_us"] < 1000
        return (ok, f"✓  Pacing never stopped (worst pulse {fmt_us(c['worst_us'])} late)." if ok else
                f"✕  Heart went {c['longest_gap']:.1f} s without a beat.",
                f"Only the analysis task froze. The watchdog noticed and restarted just that task after "
                f"{(c['restart'] or 0):.1f} s, while the pacing task kept running.")
    if t == "sensing":
        ok = c["worst_sense_us"] < 1000 and c["bad"] == 0 and c["paces"] == 0 and c["missed"] == 0
        miss = (f"missed {c['missed']} of {c['beats_sent']} beats and " if c["missed"] else "")
        head = (f"✓  All {c['beats_sent']} beats noticed, each within {fmt_us(c['worst_sense_us'])}. No pulses "
                "needed, none sent." if ok else
                f"✕  The board {miss}noticed a beat {fmt_us(c['worst_sense_us'])} late." +
                (f" {c['paces']} unneeded pulse(s)." if c["paces"] else ""))
        return (ok, head, "The pacing task woke for each beat, in the middle of the download." if ok else
                f"For {d1 - d0:.1f} s the board was busy with the download and could not hear the heart. "
                "This heart was fine on its own; a weak one would have had no backup.")
    ok = c["longest_gap"] <= 2.0 and c["worst_us"] < 1000
    head = (f"✓  Every pulse on time (worst {fmt_us(c['worst_us'])} late). The heart never stopped." if ok else
            f"✕  Heart went {c['longest_gap']:.1f} s without a beat. Worst pulse {fmt_us(c['worst_us'])} late.")
    return ok, head, f"The download took {d1 - d0:.1f} s: " + (
        "it shared the CPU with the analysis, and the pacing task cut in whenever a pulse was due." if ok else
        "nothing else ran meanwhile, not even pacing.")


class ReplayWindow(QtWidgets.QDialog):
    T0 = -2.0

    def __init__(self, clips, test="upload", parent=None):
        super().__init__(parent)
        spec = TESTS[test]; self.spec = spec
        self.setWindowTitle("FreeRTOS vs super-loop: the same test, side by side")
        self.clips = clips
        self.T1 = min(c["end"] for _, c in clips) - 0.1
        lay = QtWidgets.QVBoxLayout(self); lay.setContentsMargins(20, 16, 20, 20); lay.setSpacing(12)
        head = QtWidgets.QHBoxLayout()
        ht = QtWidgets.QVBoxLayout(); ht.setSpacing(2)
        ht.addWidget(label(spec["title"], 18, TXT, QtGui.QFont.Medium))
        ht.addWidget(label(spec["sub"], 13, TXT2, wrap=True))
        head.addLayout(ht, 1)
        self.again = QtWidgets.QPushButton("Play again"); self.again.clicked.connect(self.play)
        self.again.setFocusPolicy(QtCore.Qt.NoFocus)
        head.addWidget(self.again, 0, QtCore.Qt.AlignVCenter)
        lay.addLayout(head)
        cols = QtWidgets.QHBoxLayout(); cols.setSpacing(12); lay.addLayout(cols, 1)
        self.panes = [self.pane(name, clip) for name, clip in clips]
        for f, _ in self.panes:
            cols.addWidget(f, 1)
        self.timer = QtCore.QTimer(self); self.timer.timeout.connect(self.tick)
        self.play()

    def pane(self, name, clip):
        f = QtWidgets.QFrame(); f.setObjectName("card")
        v = QtWidgets.QVBoxLayout(f); v.setContentsMargins(16, 12, 16, 16); v.setSpacing(8)
        v.addWidget(label(name, 16, TXT, QtGui.QFont.Medium))
        ok, head, why = verdict(clip)
        v.addWidget(label(head, 14, ECG if ok else ALARM, wrap=True))
        v.addWidget(label(why, 13, TXT2, wrap=True))
        row = QtWidgets.QHBoxLayout(); row.setSpacing(16)
        heart = HeartView(caption=False); heart.setFixedSize(270, 280)
        row.addWidget(heart)
        cnt = QtWidgets.QVBoxLayout(); cnt.setSpacing(0)
        cnt.addStretch(1)
        cnt.addWidget(label("Time since the last heartbeat", 13, TXT2))
        big = QtWidgets.QLabel("0.0 s"); big.setFont(font(44, MONO, QtGui.QFont.Medium))
        cnt.addWidget(big)
        cnt.addWidget(label("Over 2 s and a real patient gets dizzy or faints.", 12, MUTED, wrap=True))
        cnt.addStretch(1)
        row.addLayout(cnt, 1)
        v.addLayout(row)

        def plot(title, xlab):
            v.addWidget(label(title, 13, TXT2))
            pw = pg.PlotWidget(); pw.hideButtons(); pw.setMouseEnabled(False, False)
            pw.setXRange(self.T0, self.T1, padding=0); pw.setLabel("bottom", xlab, color=MUTED); style_axes(pw)
            d0, d1 = clip["band"]
            band = pg.LinearRegionItem((d0, d1), movable=False, brush=qcol(TXT, 14), pen=pg.mkPen(None))
            pw.addItem(band)
            v.addWidget(pw, 1)
            return pw

        pe = plot("Heart (ECG)", "seconds from the start of the download")
        pe.hideAxis("left"); pe.setYRange(-1.5, 2.3)
        t = pg.TextItem(self.spec["band"], color=MUTED, anchor=(0, 0)); t.setFont(font(11))
        t.setPos(clip["band"][0] + 0.05, 2.3); pe.addItem(t)
        curve = pe.plot(pen=pg.mkPen(ECG, width=2))
        spikes = pe.plot(pen=pg.mkPen(PACE, width=2), connect="pairs")
        pc = plot("What the CPU did", "seconds from the start of the download")
        pc.getAxis("left").setTicks([[(len(ROWS) - 1 - i, r) for i, r in enumerate(ROWS)]])
        pc.setYRange(-0.6, len(ROWS) - 0.4)
        rows = [pc.plot(pen=pg.mkPen(row_color(r), width=7), connect="pairs") for r in ROWS]
        cursors = [pg.InfiniteLine(0, angle=90, pen=pg.mkPen(TXT2, width=1)) for _ in range(2)]
        pe.addItem(cursors[0]); pc.addItem(cursors[1])
        return f, dict(clip=clip, heart=heart, big=big, curve=curve, spikes=spikes, rows=rows, cursors=cursors)

    def play(self):
        self.start = time.monotonic()
        self.again.setEnabled(False)
        self.timer.start(33)

    def tick(self):
        cur = self.T0 + (time.monotonic() - self.start)
        if cur >= self.T1:
            cur = self.T1
            self.timer.stop(); self.again.setEnabled(True)
        self.draw(cur)

    def draw(self, cur):
        for _, d in self.panes:
            c = d["clip"]
            t = np.linspace(self.T0, cur, max(2, int((cur - self.T0) * 250)))
            d["curve"].setData(t, ecg(t, c["beats"]))
            pz = [b.t for b in c["beats"] if b.kind in ("VP", "X") and self.T0 <= b.t <= cur]
            d["spikes"].setData(np.repeat(pz, 2), np.tile([-1.0, 2.1], len(pz)))
            for r, item in zip(ROWS, d["rows"]):
                y = len(ROWS) - 1 - ROWS.index(r)
                xs = [x for a, b, rr in c["cpu"] if rr == r and a < cur and b > self.T0
                      for x in (max(a, self.T0), min(b, cur))]
                item.setData(xs, [y] * len(xs))
            for ln in d["cursors"]:
                ln.setValue(cur)
            d["heart"].set_state(c["beats"], cur, conducts=c["conducts"], leads="v")
            vb = last_of(c["beats"], ("N", "E", "VP"), cur)
            gap = cur - vb.t if vb else 0.0
            d["big"].setText(f"{gap:.1f} s")
            d["big"].setStyleSheet(f"color: {ECG if gap < 1.5 else WARN if gap < 2.0 else ALARM}")
