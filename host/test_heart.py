"""Offline tests for the heart model (no board needed): python3 -m pytest host/ or python3 host/test_heart.py"""
from heart import Heart, Scenario, SCENARIOS


def run(heart, t_end, dt=0.001, pace_at=()):
    sends, t, pace_at = [], 0.0, sorted(pace_at)
    while t < t_end:
        t += dt
        sends += [(t, s) for s in heart.step(t)]
        while pace_at and pace_at[0] <= t:
            heart.on_pace(pace_at.pop(0))
    return sends


def test_normal_rate():
    h = Heart(SCENARIOS["normal"], 0.0, seed=1)
    v = [t for t, s in run(h, 60.0) if s == "V"]
    assert 72 <= len(v) <= 78, len(v)
    assert h.out.pauses == 0


def test_block_escape_only():
    h = Heart(SCENARIOS["block"], 0.0, seed=1)
    sends = run(h, 60.0)
    v = [t for t, s in sends if s == "V"]
    a = [t for t, s in sends if s == "A"]
    assert 23 <= len(v) <= 26 and len(a) > 75     # atria 80, ventricles 25
    assert all(b.kind in ("P", "E") for b in h.beats)


def test_pace_outcomes():
    sc = Scenario("flat", sinus_bpm=10, jitter=0, escape_bpm=10)   # nearly silent heart
    h = Heart(sc, 0.0, seed=1)
    run(h, 1.0)
    assert h.on_pace(1.0) == "capture"
    assert h.on_pace(1.1) == "no-capture"      # 100 ms: refractory
    assert h.on_pace(1.3) == "R-on-T"          # 300 ms: T-wave
    assert h.on_pace(2.5) == "capture"
    assert h.out.r_on_t == 1 and h.out.no_capture == 1 and h.out.paced == 3


def test_pause_detected():
    sc = Scenario("slow", sinus_bpm=20, jitter=0, escape_bpm=15)   # 3 s gaps
    h = Heart(sc, 0.0, seed=1)
    run(h, 10.0)
    assert h.out.pauses >= 2 and h.out.longest_gap_s > 2.9


def test_atrial_pace_conducts():
    sc = Scenario("slow", sinus_bpm=20, jitter=0, escape_bpm=10)
    h = Heart(sc, 0.0, seed=1)
    run(h, 0.5)                      # first sinus beat at 0.05 s, conducted at 0.21 s
    assert h.on_atrial_pace(1.2) == "capture"
    sends = run(h, 1.5)              # helper restarts at t=0, so step past 1.36 s
    assert any(b.kind == "N" and abs(b.t - 1.36) < 0.002 for b in h.beats)
    assert h.out.av_synced >= 2


def test_first_beat_not_judged():
    """The board may already be pacing when the heart starts: a pace right
    after start, or a slow first beat, must not count as wasted or a pause."""
    h = Heart(SCENARIOS["block"], 0.0, seed=1)
    assert h.on_pace(0.05) == "capture"
    assert h.out.no_capture == 0 and h.out.r_on_t == 0
    h2 = Heart(SCENARIOS["block"], 0.0, seed=1)
    run(h2, 2.3)                     # first escape beat at 2.4 s: nothing to measure from
    h2.step(2.5)
    assert h2.out.pauses == 0
    run(h2, 5.0)                     # second escape 2.4 s after the first: a real pause
    assert h2.out.pauses == 1


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)
