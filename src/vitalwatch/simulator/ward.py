"""A whole ward of simulated patients, stepped forward in (simulated) time.

The simulator is deterministic for a given seed, which is what makes the
offline evaluation reproducible: the test cohort is literally
``WardSimulator(n_patients=48, seed=300)`` and anyone can regenerate it.

Every step produces one reading per patient. Alongside the readings the
simulator keeps the *truth*: which clinical event is active (and how far it
has progressed) and whether a sensor artefact is corrupting the reading.
The truth never goes on the wire - it is only used for training labels and
for scoring alerts afterwards.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Iterator

import numpy as np

from ..schemas import VITALS, ArtifactRecord, GroundTruthEvent, VitalReading
from .physiology import (
    ARTIFACTS,
    CIRCADIAN_AMP,
    CLIP,
    EVENTS,
    MEAS_SD,
    ROUNDING,
    WANDER_SD,
    WANDER_TAU,
    PatientProfile,
    make_profile,
    smoothstep,
)

VIDX = {v: i for i, v in enumerate(VITALS)}
MIN_EVENT_GAP = 1200.0  # seconds of normality between two events


@dataclass
class ActiveEvent:
    kind: str
    onset: float
    peak: float
    plateau_end: float
    end: float
    deltas: np.ndarray
    confusion: bool = False

    def intensity(self, t: float) -> float:
        if t < self.onset or t >= self.end:
            return 0.0
        if t < self.peak:
            return smoothstep((t - self.onset) / (self.peak - self.onset))
        if t < self.plateau_end:
            return 1.0
        return 1.0 - smoothstep((t - self.plateau_end) / (self.end - self.plateau_end))


@dataclass
class ActiveArtifact:
    kind: str
    start: float
    end: float
    params: dict = field(default_factory=dict)


class WardSimulator:
    def __init__(
        self,
        n_patients: int = 24,
        seed: int = 0,
        start_ts: float | None = None,
        interval: float = 5.0,
        ward: str = "W1",
        event_rate: float = 0.15,
        artifact_scale: float = 1.0,
        horizon_s: float | None = None,
        warmup: float = 900.0,
        key: bytes | None = None,
    ) -> None:
        self.rng = np.random.default_rng(seed)
        self.n = n_patients
        self.interval = float(interval)
        self.ward = ward
        self.event_rate = event_rate
        self.t0 = float(start_ts if start_ts is not None else time.time())
        self.t = self.t0
        self.horizon = self.t0 + horizon_s if horizon_s else None

        self.profiles: list[PatientProfile] = [make_profile(i, self.rng, ward, key) for i in range(n_patients)]
        self.base = np.stack([p.baseline for p in self.profiles])
        self.risk = self.rng.uniform(0.5, 1.5, n_patients)
        self.ou = self.rng.standard_normal(self.base.shape) * WANDER_SD

        self.events: list[ActiveEvent | None] = [None] * n_patients
        self.next_event = np.array([self.t0 + warmup + self._gap(i) for i in range(n_patients)])
        self.artifacts: list[list[ActiveArtifact]] = [[] for _ in range(n_patients)]

        self._art_kinds = list(ARTIFACTS)
        self._art_p = np.array([ARTIFACTS[k]["rate"] for k in self._art_kinds]) * artifact_scale * self.interval / 3600.0

        self.ground_truth: list[GroundTruthEvent] = []
        self.artifact_log: list[ArtifactRecord] = []

        # per-step truth, refreshed by step()
        self.intensity = np.zeros(n_patients)
        self.truth_kind: list[str | None] = [None] * n_patients
        self.in_artifact = np.zeros(n_patients, dtype=bool)
        self._seq = 0

    # ------------------------------------------------------------------ events

    def _gap(self, i: int) -> float:
        rate = self.event_rate * self.risk[i]
        if rate <= 0:
            return math.inf
        return float(self.rng.exponential(3600.0 / rate))

    def _start_event(self, i: int, t: float) -> ActiveEvent | None:
        prof = self.profiles[i]
        kinds = list(prof.event_weights)
        w = np.array([prof.event_weights[k] for k in kinds], dtype=float)
        kind = str(self.rng.choice(kinds, p=w / w.sum()))
        spec = EVENTS[kind]
        ramp = float(self.rng.uniform(*spec["ramp"]))
        plateau = float(self.rng.uniform(*spec["plateau"]))
        recovery = float(self.rng.uniform(*spec["recovery"]))
        end = t + ramp + plateau + recovery
        if self.horizon is not None and end > self.horizon - 120:
            self.next_event[i] = math.inf
            return None

        deltas = np.zeros(len(VITALS))
        for vital, (mode, lo, hi) in spec["effects"].items():
            j = VIDX[vital]
            value = float(self.rng.uniform(lo, hi))
            if mode == "abs":
                if vital == "spo2" and prof.spo2_scale == 2:
                    value -= 6.0  # COPD patients desaturate from a lower baseline
                deltas[j] = value - self.base[i, j]
            else:
                deltas[j] = value
        ev = ActiveEvent(
            kind=kind,
            onset=t,
            peak=t + ramp,
            plateau_end=t + ramp + plateau,
            end=end,
            deltas=deltas,
            confusion=bool(self.rng.random() < spec.get("confusion", 0.0)),
        )
        self.events[i] = ev
        self.ground_truth.append(
            GroundTruthEvent(patient_id=prof.patient_id, kind=kind, onset=ev.onset, peak=ev.peak, end=ev.end)
        )
        return ev

    # --------------------------------------------------------------- artefacts

    def _start_artifact(self, i: int, kind: str, t: float) -> None:
        lo, hi = ARTIFACTS[kind]["duration"]
        dur = float(self.rng.uniform(lo, hi)) if hi > 0 else 0.0
        r = self.rng
        params: dict = {}
        if kind == "spo2_probe_off":
            params = {"blank": bool(r.random() < 0.5), "spo2": float(r.uniform(50, 78))}
        elif kind == "motion":
            params = {"hr": float(r.uniform(30, 70)), "spo2": float(r.uniform(4, 12))}
        elif kind == "nibp_cuff":
            sign = 1.0 if r.random() < 0.5 else -1.0
            params = {"sbp": sign * float(r.uniform(35, 60)), "dbp": sign * float(r.uniform(18, 32))}
        elif kind == "temp_probe":
            params = {"temp": float(r.uniform(33.0, 34.8))}
        elif kind == "low_perfusion":
            params = {"spo2": float(r.uniform(6, 12)), "ramp": float(r.uniform(30, 90))}
        elif kind == "exertion":
            params = {
                "hr": float(r.uniform(18, 35)),
                "rr": float(r.uniform(4, 8)),
                "sbp": float(r.uniform(8, 20)),
                "ramp": float(r.uniform(45, 90)),
            }
        art = ActiveArtifact(kind=kind, start=t, end=t + dur, params=params)
        self.artifacts[i].append(art)
        self.artifact_log.append(
            ArtifactRecord(patient_id=self.profiles[i].patient_id, kind=kind, start=t, end=t + dur)
        )

    def _apply_artifacts(self, i: int, vals: dict[str, float | None], t: float) -> bool:
        active = self.artifacts[i]
        if not active:
            return False
        jitter = self.rng.normal
        for art in active:
            p = art.params
            if art.kind == "spo2_probe_off":
                if p["blank"]:
                    vals["spo2"] = None
                    vals["hr"] = None
                else:
                    vals["spo2"] = p["spo2"] + jitter(0, 3)
            elif art.kind == "motion":
                if vals["hr"] is not None:
                    vals["hr"] = vals["hr"] + p["hr"] + jitter(0, 6)
                if vals["spo2"] is not None:
                    vals["spo2"] = vals["spo2"] - p["spo2"] + jitter(0, 1.5)
            elif art.kind == "nibp_cuff":
                vals["sbp"] = (vals["sbp"] or 0) + p["sbp"]
                vals["dbp"] = (vals["dbp"] or 0) + p["dbp"]
            elif art.kind == "lead_off":
                for v in ("hr", "spo2", "rr", "sbp", "dbp"):
                    vals[v] = None
            elif art.kind == "temp_probe":
                vals["temp"] = p["temp"] + jitter(0, 0.1)
            elif art.kind in ("low_perfusion", "exertion"):
                ramp = p["ramp"]
                k = smoothstep((t - art.start) / ramp) * smoothstep((art.end - t) / ramp)
                for v in ("hr", "spo2", "rr", "sbp"):
                    if v in p and vals[v] is not None:
                        vals[v] = vals[v] + (-p[v] if v == "spo2" else p[v]) * k
        self.artifacts[i] = [a for a in active if a.end > t]
        return True

    # -------------------------------------------------------------------- step

    def step(self) -> list[VitalReading]:
        dt = self.interval
        self.t += dt
        t = self.t
        n = self.n
        rng = self.rng

        decay = np.exp(-dt / WANDER_TAU)
        self.ou = self.ou * decay + WANDER_SD * np.sqrt(1.0 - decay**2) * rng.standard_normal(self.ou.shape)
        hour = (t % 86400.0) / 3600.0
        x = self.base + CIRCADIAN_AMP * math.sin(2.0 * math.pi * (hour - 10.0) / 24.0) + self.ou

        confused = np.zeros(n, dtype=bool)
        for i in range(n):
            ev = self.events[i]
            if ev is None and t >= self.next_event[i]:
                ev = self._start_event(i, t)
            if ev is None:
                self.intensity[i] = 0.0
                self.truth_kind[i] = None
                continue
            k = ev.intensity(t)
            x[i] += ev.deltas * k
            self.intensity[i] = k
            self.truth_kind[i] = ev.kind
            confused[i] = ev.confusion and k > 0.6
            if t >= ev.end:
                self.events[i] = None
                self.next_event[i] = t + MIN_EVENT_GAP + self._gap(i)
                self.intensity[i] = 0.0
                self.truth_kind[i] = None

        x += MEAS_SD * rng.standard_normal(x.shape)

        starts = rng.random((n, len(self._art_kinds))) < self._art_p
        for i, j in zip(*np.nonzero(starts), strict=True):
            self._start_artifact(int(i), self._art_kinds[int(j)], t)

        readings: list[VitalReading] = []
        for i, prof in enumerate(self.profiles):
            vals: dict[str, float | None] = {v: float(x[i, j]) for j, v in enumerate(VITALS)}
            self.in_artifact[i] = self._apply_artifacts(i, vals, t)
            for v, val in vals.items():
                if val is None:
                    continue
                lo, hi = CLIP[v]
                val = min(max(val, lo), hi)
                vals[v] = round(val, ROUNDING[v]) if ROUNDING[v] else float(round(val))
            if vals["sbp"] is not None and vals["dbp"] is not None and vals["dbp"] > vals["sbp"] - 15:
                vals["dbp"] = vals["sbp"] - 15
            self._seq += 1
            readings.append(
                VitalReading(
                    patient_id=prof.patient_id,
                    ts=t,
                    ward=prof.ward,
                    bed=prof.bed,
                    seq=self._seq,
                    on_oxygen=prof.on_oxygen,
                    spo2_scale=prof.spo2_scale,
                    consciousness="C" if confused[i] else "A",
                    **vals,
                )
            )
        return readings

    def run(self, duration_s: float) -> Iterator[list[VitalReading]]:
        steps = int(duration_s // self.interval)
        for _ in range(steps):
            yield self.step()

    def patients(self) -> list[dict]:
        return [p.public() for p in self.profiles]
