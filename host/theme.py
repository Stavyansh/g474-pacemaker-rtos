"""Shared look for the monitor: colours, fonts, number format, CPU row names."""
import pyqtgraph as pg
from PyQt5 import QtGui, QtWidgets

# Graphite ramp: the chrome stays grey so the traces carry the colour.
DEEP, BG, CARD, RAISED = "#0f0f10", "#141415", "#19191b", "#232325"
TXT, TXT2, MUTED = "#ededed", "#a1a1a6", "#85858b"
HAIR = "rgba(237,237,237,0.08)"
ECG = "#4cc38a"                      # the heart: trace, heart rate, "OK"
PACE, APACE = "#5eb1ef", "#a5d3f6"   # the pacemaker: pulses and the pacing task
ALARM, WARN = "#e5484d", "#f0b04a"   # only when something is wrong
TASK, IDLE_C, LINE = "#6e6e74", "#38383c", "#4a4a4f"
UI_FONT, MONO = "Ubuntu Sans", "Ubuntu Sans Mono"

# What the CPU does, in words. Board task names and super-loop steps map onto the same rows.
ROWS = ["Pacing", "Analysis", "ECG download", "Telemetry", "Commands", "Watchdog check", "Waiting"]
TASK_ROW = {"pace": "Pacing", "diag": "Analysis", "upload": "ECG download", "telem": "Telemetry",
            "prog": "Commands", "monitor": "Watchdog check", "IDLE": "Waiting", "loop": "Waiting"}
STEP_ROW = {240: "Waiting", 241: "Pacing", 242: "Telemetry", 243: "Analysis", 244: "ECG download", 245: "Commands"}

def font(px, family=UI_FONT, weight=QtGui.QFont.Normal):
    f = QtGui.QFont(family); f.setPixelSize(px); f.setWeight(weight)
    return f


def fmt_us(v):
    """Board times in µs -> one readable format: '10 µs', '67 ms', '1.2 s'."""
    try:
        v = int(v)
    except (TypeError, ValueError):
        return "-"
    if v < 1000:
        return f"{v} µs"
    if v < 10_000:
        return f"{v / 1000:.1f} ms"
    if v < 1_000_000:
        return f"{v / 1000:.0f} ms"
    return f"{v / 1e6:.1f} s"


def qc(hex_, alpha=1.0):
    c = QtGui.QColor(hex_); c.setAlphaF(alpha)
    return c


def row_color(row):
    return PACE if row == "Pacing" else IDLE_C if row == "Waiting" else TASK


def label(text, px=13, color=TXT2, weight=QtGui.QFont.Normal, wrap=False):
    w = QtWidgets.QLabel(text); w.setFont(font(px, weight=weight)); w.setStyleSheet(f"color: {color}")
    w.setWordWrap(wrap)
    return w


def style_axes(plot):
    for name in ("left", "bottom"):
        ax = plot.getAxis(name)
        ax.setTextPen(MUTED); ax.setPen(pg.mkPen((237, 237, 237, 28)))
        ax.setStyle(tickFont=font(12), tickTextOffset=8)
