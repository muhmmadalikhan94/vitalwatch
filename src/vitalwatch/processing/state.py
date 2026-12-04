"""Per-patient processing state.

Each patient (= each Kafka key) owns:

* two sliding windows per signal: *short* (60 s, "what is happening now")
  and *long* (5 min, "where is it heading"),
* a learned baseline per signal - an exponentially weighted mean/variance
  with a 2 hour time constant, i.e. this patient's own normal,
* bookkeeping for ordering and de-duplication.

Because all readings for a patient land on the same partition, this state
is partition-local: processors can be scaled out by adding consumers to the
group, and each one owns a disjoint set of patients.
"""

from __future__ import annotations

import math

from ..schemas import VITALS, VitalReading
from .windows import SlidingWindow

SIGNALS: tuple[str, ...] = VITALS + ("si",)  # si = shock index = HR / SBP

# smallest baseline std-dev we allow (prevents silly z-scores for very stable patients)
SD_FLOOR = {"hr": 3.0, "spo2": 1.0, "rr": 1.5, "sbp": 5.0, "dbp": 4.0, "temp": 0.15, "si": 0.05}


class Baseline:
    """Patient-specific normal, learned online.

    Warm-up uses the plain running mean/variance (Welford). After that it
    switches to a time-aware EWMA. Updates are *gated*: a value more than
    ``gate`` standard deviations away only leaks in at 1/20th of the normal
    rate, so a deteriorating patient does not quietly become the new normal.
    """

    __slots__ = ("tau", "floor", "mean", "var", "n", "last_ts")

    WARMUP = 24  # readings (2 minutes at 5 s)

    def __init__(self, floor: float, tau: float = 7200.0) -> None:
        self.tau = tau
        self.floor = floor
        self.mean = math.nan
        self.var = floor * floor
        self.n = 0
        self.last_ts: float | None = None

    @property
    def ready(self) -> bool:
        return self.n >= self.WARMUP

    @property
    def sd(self) -> float:
        return max(math.sqrt(self.var), self.floor)

    def z(self, value: float) -> float:
        if not self.ready or value is None or math.isnan(value):
            return math.nan
        return (value - self.mean) / self.sd

    def update(self, ts: float, value: float, gate: float = 3.0) -> None:
        if self.n == 0:
            self.mean = value
            self.var = self.floor * self.floor
            self.n = 1
            self.last_ts = ts
            return
        if self.n < self.WARMUP:
            self.n += 1
            delta = value - self.mean
            self.mean += delta / self.n
            # Welford-style running variance (kept >= floor^2 via .sd)
            self.var += (delta * (value - self.mean) - self.var) / self.n
            self.last_ts = ts
            return
        dt = max(ts - (self.last_ts or ts), 0.0)
        alpha = 1.0 - math.exp(-dt / self.tau) if dt > 0 else 0.0
        if abs(value - self.mean) > gate * self.sd:
            alpha /= 20.0
        delta = value - self.mean
        self.mean += alpha * delta
        self.var = (1.0 - alpha) * (self.var + alpha * delta * delta)
        self.n += 1
        self.last_ts = ts

    def snapshot(self) -> dict:
        return {"mean": self.mean, "sd": self.sd, "n": self.n}


class PatientState:
    __slots__ = (
        "patient_id", "ward", "bed", "short", "long", "baseline", "missing",
        "last_ts", "last_seq", "n", "dropped_late", "dropped_dup", "last",
    )

    def __init__(self, patient_id: str, short_span: float = 60.0, long_span: float = 300.0) -> None:
        self.patient_id = patient_id
        self.ward = ""
        self.bed = ""
        self.short = {s: SlidingWindow(short_span) for s in SIGNALS}
        self.long = {s: SlidingWindow(long_span) for s in SIGNALS}
        self.baseline = {s: Baseline(SD_FLOOR[s]) for s in SIGNALS}
        self.missing = SlidingWindow(short_span)
        self.last_ts = -math.inf
        self.last_seq = -1
        self.n = 0
        self.dropped_late = 0
        self.dropped_dup = 0
        self.last: VitalReading | None = None

    def accept(self, r: VitalReading) -> bool:
        """Ordering / idempotency guard.

        * A sequence number we've already seen means Kafka redelivered a
          message after a crash (at-least-once) -> drop it.
        * A timestamp older than what we've already processed is a late,
          out-of-order reading. Windows are append-only in event time, so
          we drop it and count it rather than corrupt the statistics.
        """
        if r.seq and r.seq <= self.last_seq:
            self.dropped_dup += 1
            return False
        if r.ts <= self.last_ts:
            self.dropped_late += 1
            return False
        return True

    @staticmethod
    def signals_of(r: VitalReading) -> dict[str, float | None]:
        vals = r.vitals()
        hr, sbp = vals["hr"], vals["sbp"]
        vals["si"] = hr / sbp if hr is not None and sbp else None
        return vals

    def observe(self, r: VitalReading, vals: dict[str, float | None]) -> None:
        ts = r.ts
        n_missing = 0
        for s in SIGNALS:
            v = vals[s]
            if v is None:
                self.short[s].evict(ts)
                self.long[s].evict(ts)
                if s != "si":
                    n_missing += 1
            else:
                self.short[s].add(ts, v)
                self.long[s].add(ts, v)
        self.missing.add(ts, n_missing / len(VITALS))
        self.last_ts = ts
        if r.seq:
            self.last_seq = r.seq
        self.n += 1
        self.ward, self.bed = r.ward, r.bed
        self.last = r

    def learn(self, r: VitalReading, vals: dict[str, float | None]) -> None:
        for s in SIGNALS:
            v = vals[s]
            if v is not None:
                self.baseline[s].update(r.ts, v)

    def baselines(self) -> dict[str, dict]:
        return {s: b.snapshot() for s, b in self.baseline.items()}
