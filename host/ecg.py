"""Synthetic ECG from the heart model's beat list (for display only).

Each beat adds Gaussian bumps: P wave for atrial beats; narrow QRS + upright T
for conducted beats; wide QRS + inverted T for escape and paced beats (they
start in the ventricle, so the wave spreads slowly). Pace spikes are drawn
separately by the viewer.
"""
import numpy as np

# (amplitude mV, centre s, width s) relative to the beat time
TEMPLATES = {
    "P":  [(0.15, 0.00, 0.025)],
    "AP": [(0.18, 0.01, 0.030)],
    "N":  [(-0.10, -0.020, 0.008), (1.20, 0.0, 0.010), (-0.25, 0.025, 0.010), (0.30, 0.28, 0.050)],
    "E":  [(-0.20, 0.00, 0.020), (0.90, 0.04, 0.025), (-0.30, 0.32, 0.060)],
    "VP": [(-0.90, 0.03, 0.025), (0.60, 0.08, 0.030), (-0.35, 0.32, 0.060)],
    "X":  [],
}


def ecg(t: np.ndarray, beats) -> np.ndarray:
    y = np.zeros_like(t)
    lo, hi = t[0] - 0.6, t[-1] + 0.2
    for b in beats:
        if not (lo <= b.t <= hi):
            continue
        for a, c, w in TEMPLATES.get(b.kind, ()):
            y += a * np.exp(-0.5 * ((t - b.t - c) / w) ** 2)
    return y
