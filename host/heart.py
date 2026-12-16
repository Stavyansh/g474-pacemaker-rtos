"""Simulated heart (the 'patient') for hardware-in-the-loop pacemaker testing.

Pure logic with an explicit clock, so it can run in real time against the board
or be unit-tested with fake time.

Model (deliberately simple, but with the timing that matters clinically):
  * Sinus node fires the atrium (P wave) at the scenario's rate, with jitter
    and optional sinus arrest (random pauses).
  * The AV node conducts each P wave to the ventricle after the PR interval,
    unless the scenario has complete heart block.
  * If the ventricle gets nothing for too long, a slow escape rhythm takes over.
  * A pace from the pacemaker:
      - < REFRACTORY_S after the last ventricular beat: tissue can't respond
        (no capture, wasted pace);
      - inside the T-wave (VULNERABLE window): R-on-T, the classic way a
        badly timed pace can trigger ventricular fibrillation. Flagged red;
      - otherwise: captures, producing a wide paced beat.
  * Any gap between ventricular beats longer than PAUSE_S is a pause
    (in a patient: dizziness or fainting).
"""
from dataclasses import dataclass, field
import random

REFRACTORY_S = 0.20             # ventricle cannot be re-excited
VULNERABLE_S = (0.20, 0.38)     # T-wave: pacing here = R-on-T
PAUSE_S = 2.0                   # gap that counts as a pause
AV_REFRACTORY_S = 0.30          # a P wave this soon after a V beat is not conducted


@dataclass
class Scenario:
    name: str
    sinus_bpm: float
    jitter: float = 0.03            # fractional beat-to-beat variation
    conducts: bool = True           # False = complete heart block
    pr_s: float = 0.16
    escape_bpm: float = 25.0
    arrest_prob: float = 0.0        # chance per sinus beat of a pause
    arrest_s: tuple = (2.5, 4.5)


SCENARIOS = {
    "normal":  Scenario("Normal rhythm, 75 bpm", 75),
    "brady":   Scenario("Sinus bradycardia, 40 bpm", 40, escape_bpm=20),
    "arrest":  Scenario("Sinus arrest (random pauses)", 72, arrest_prob=0.15, escape_bpm=20),
    "block":   Scenario("Complete heart block", 80, conducts=False, escape_bpm=25),
    "fast":    Scenario("Exercise, 110 bpm", 110, jitter=0.02),
    "block_ex": Scenario("Heart block while exercising (atria 110)", 110, jitter=0.02, conducts=False, escape_bpm=25),
    "block_tachy": Scenario("Heart block, atrial rate 150 (tests upper rate)", 150, jitter=0.0, conducts=False, escape_bpm=25),
}


@dataclass
class Beat:
    t: float
    kind: str      # 'P' atrial, 'AP' paced atrial, 'N' conducted QRS, 'E' escape QRS, 'VP' paced, 'X' pace no capture


@dataclass
class Outcomes:
    intrinsic: int = 0
    paced: int = 0
    no_capture: int = 0
    r_on_t: int = 0
    pauses: int = 0
    longest_gap_s: float = 0.0
    av_synced: int = 0           # ventricular beats 80-300 ms after an atrial beat
    atrial_paced: int = 0
    events: list = field(default_factory=list)   # (t, 'RT' | 'PAUSE' | 'NOCAP', detail)


class Heart:
    def __init__(self, scenario: Scenario, t0: float, seed: int | None = None):
        self.rng = random.Random(seed)
        self.out = Outcomes()
        self.beats: list[Beat] = []
        self.set_scenario(scenario, t0)
        # Nothing is known about beats before t0 (the board may already be
        # pacing), so the first ventricular beat is not judged: no pause,
        # wasted-pace or R-on-T verdict until there is a real beat to measure from.
        self.last_v: float | None = None
        self.last_p: float | None = None
        self.next_escape = t0 + 60.0 / scenario.escape_bpm
        self.pending_v = None

    def set_scenario(self, sc: Scenario, now: float):
        self.sc = sc
        self.next_sinus = now + 0.05

    def _sinus_interval(self) -> float:
        iv = 60.0 / self.sc.sinus_bpm * (1 + self.rng.uniform(-self.sc.jitter, self.sc.jitter))
        if self.sc.arrest_prob and self.rng.random() < self.sc.arrest_prob:
            iv += self.rng.uniform(*self.sc.arrest_s)
        return iv

    def _since_v(self, t: float) -> float:
        return float("inf") if self.last_v is None else t - self.last_v

    def _since_p(self, t: float) -> float:
        return float("inf") if self.last_p is None else t - self.last_p

    def _ventricle_beat(self, t: float, kind: str):
        if self.last_v is not None:
            gap = t - self.last_v
            self.out.longest_gap_s = max(self.out.longest_gap_s, gap)
            if gap > PAUSE_S:
                self.out.pauses += 1
                self.out.events.append((t, "PAUSE", gap))
        if 0.08 <= self._since_p(t) <= 0.30:
            self.out.av_synced += 1
        self.last_v = t
        self.next_escape = t + 60.0 / self.sc.escape_bpm
        self.beats.append(Beat(t, kind))

    def step(self, now: float) -> list[str]:
        """Advance to `now`. Returns sensed events to send to the pacemaker ('A'/'V')."""
        sends = []
        while True:
            cands = [(self.next_sinus, "sinus"), (self.next_escape, "escape")]
            if self.pending_v is not None:
                cands.append((self.pending_v, "conducted"))
            t, what = min(cands)
            if t > now:
                return sends
            if what == "sinus":
                self.beats.append(Beat(t, "P"))
                self.last_p = t
                sends.append("A")
                if self.sc.conducts and self._since_v(t) > AV_REFRACTORY_S and self.pending_v is None:
                    self.pending_v = t + self.sc.pr_s
                self.next_sinus = t + self._sinus_interval()
            elif what == "conducted":
                self.pending_v = None
                self.out.intrinsic += 1
                self._ventricle_beat(t, "N")
                sends.append("V")
            else:
                self.out.intrinsic += 1
                self._ventricle_beat(t, "E")
                sends.append("V")

    def on_pace(self, t: float) -> str:
        """The pacemaker stimulated the ventricle at time t. Returns the outcome."""
        dt = self._since_v(t)
        if dt < REFRACTORY_S:
            self.out.no_capture += 1
            self.out.events.append((t, "NOCAP", dt))
            self.beats.append(Beat(t, "X"))
            return "no-capture"
        result = "capture"
        if VULNERABLE_S[0] <= dt < VULNERABLE_S[1]:
            self.out.r_on_t += 1
            self.out.events.append((t, "RT", dt))
            result = "R-on-T"
        self.out.paced += 1
        self.pending_v = None        # the paced beat pre-empts a conducting P wave
        self._ventricle_beat(t, "VP")
        return result

    def on_atrial_pace(self, t: float) -> str:
        """The pacemaker stimulated the atrium at time t (DDD mode)."""
        if self._since_p(t) < REFRACTORY_S:
            return "no-capture"
        self.out.atrial_paced += 1
        self.beats.append(Beat(t, "AP"))
        self.last_p = t
        self.next_sinus = t + self._sinus_interval()     # captured atrium resets the sinus node
        if self.sc.conducts and self._since_v(t) > AV_REFRACTORY_S and self.pending_v is None:
            self.pending_v = t + self.sc.pr_s
        return "capture"
