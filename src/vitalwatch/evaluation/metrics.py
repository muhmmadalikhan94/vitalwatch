"""Event-level scoring of alerts against simulator ground truth.

Definitions (event-based, the way clinicians experience alarms):

* An alert is **true** if it was raised for a patient while one of that
  patient's ground-truth events was in progress, i.e.
  ``onset <= alert.ts <= end + grace``. Several alerts during the same event
  are all true, but the event only counts as detected once.
* An alert is **false** otherwise. False alerts are attributed to a cause:
  the injected artefact (or non-actionable episode such as exertion) that
  overlapped most with the time the alert built up, else ``normal
  variation`` (the patient's ordinary wander crossing a limit).
* An event is **missed** if no alert was raised between its onset and
  ``end + grace``.
* **Detection delay** is the time from physiological onset (the moment the
  simulator starts moving the vitals) to the first true alert. Real events
  ramp up over minutes, so a delay of zero is impossible by design - what
  matters is how the detectors compare.
"""

from __future__ import annotations

import bisect
from collections import defaultdict
from dataclasses import asdict, dataclass, field

import numpy as np

from ..schemas import Alert, ArtifactRecord, GroundTruthEvent


@dataclass
class KindMetrics:
    events: int = 0
    detected: int = 0
    delays: list[float] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "events": self.events,
            "detected": self.detected,
            "recall": round(self.detected / self.events, 4) if self.events else None,
            "median_delay_s": round(float(np.median(self.delays)), 1) if self.delays else None,
        }


@dataclass
class DetectorMetrics:
    detector: str
    events: int
    detected: int
    alarms: int
    true_alarms: int
    false_alarms: int
    patient_days: float
    delays: list[float]
    false_by_cause: dict[str, int]
    per_kind: dict[str, KindMetrics]
    false_by_category: dict[str, int] = field(default_factory=dict)

    @property
    def missed(self) -> int:
        return self.events - self.detected

    @property
    def recall(self) -> float:
        return self.detected / self.events if self.events else float("nan")

    @property
    def ppv(self) -> float:
        return self.true_alarms / self.alarms if self.alarms else float("nan")

    @property
    def fa_per_patient_day(self) -> float:
        return self.false_alarms / self.patient_days if self.patient_days else float("nan")

    @property
    def alarms_per_patient_day(self) -> float:
        return self.alarms / self.patient_days if self.patient_days else float("nan")

    def delay(self, q: float) -> float:
        return float(np.percentile(self.delays, q)) if self.delays else float("nan")

    def summary(self) -> dict:
        r = lambda x, n=3: None if x != x else round(x, n)  # noqa: E731  (NaN -> None)
        return {
            "detector": self.detector,
            "events": self.events,
            "detected": self.detected,
            "missed": self.missed,
            "recall": r(self.recall),
            "alarms": self.alarms,
            "true_alarms": self.true_alarms,
            "false_alarms": self.false_alarms,
            "ppv": r(self.ppv),
            "false_alarms_per_patient_day": r(self.fa_per_patient_day, 2),
            "alarms_per_patient_day": r(self.alarms_per_patient_day, 2),
            "true_alarms_per_detected_event": r(self.true_alarms / self.detected if self.detected else float("nan"), 2),
            "delay_median_s": r(self.delay(50), 1),
            "delay_p90_s": r(self.delay(90), 1),
            "delay_mean_s": r(float(np.mean(self.delays)) if self.delays else float("nan"), 1),
            "false_by_cause": dict(self.false_by_cause),
            "false_by_category": dict(self.false_by_category),
            "per_kind": {k: v.to_dict() for k, v in sorted(self.per_kind.items())},
        }


def score(
    detector: str,
    alerts: list[Alert],
    events: list[GroundTruthEvent],
    artifacts: list[ArtifactRecord],
    patient_days: float,
    grace: float = 300.0,
    not_before: float = float("-inf"),
) -> DetectorMetrics:
    raised = [a for a in alerts if a.status == "raised" and a.ts >= not_before]

    ev_by_patient: dict[str, list[GroundTruthEvent]] = defaultdict(list)
    for e in events:
        ev_by_patient[e.patient_id].append(e)
    for lst in ev_by_patient.values():
        lst.sort(key=lambda e: e.onset)
    onsets = {p: [e.onset for e in lst] for p, lst in ev_by_patient.items()}

    art_by_patient: dict[str, list[ArtifactRecord]] = defaultdict(list)
    for a in artifacts:
        art_by_patient[a.patient_id].append(a)

    first_hit: dict[int, float] = {}
    true_alarms = 0
    false_by_cause: dict[str, int] = defaultdict(int)
    false_by_category: dict[str, int] = defaultdict(int)

    for a in raised:
        lst = ev_by_patient.get(a.patient_id, [])
        idx = bisect.bisect_right(onsets.get(a.patient_id, []), a.ts) - 1
        match = None
        while idx >= 0:
            e = lst[idx]
            if e.onset <= a.ts <= e.end + grace:
                match = e
                break
            if e.end + grace < a.ts - 86400:  # far in the past, stop looking
                break
            idx -= 1
        if match is not None:
            true_alarms += 1
            key = id(match)
            if key not in first_hit or a.ts < first_hit[key]:
                first_hit[key] = a.ts
        else:
            lo, hi = a.onset_ts - 60.0, a.ts
            cause = "normal variation"
            best = 0.0
            for art in art_by_patient.get(a.patient_id, []):
                overlap = min(art.end + 10.0, hi) - max(art.start, lo)
                if overlap >= 0 and overlap >= best:
                    cause, best = art.kind, overlap
            false_by_cause[cause] += 1
            label = a.category
            if a.category == "deterioration" and a.reasons:
                first = a.reasons[0]
                if first.startswith("NEWS2"):
                    label = "deterioration (NEWS2)"
                elif "model risk" in first:
                    label = "deterioration (model)"
                else:
                    label = "deterioration (baseline drift)"
            false_by_category[label] += 1

    per_kind: dict[str, KindMetrics] = defaultdict(KindMetrics)
    delays = []
    for e in events:
        km = per_kind[e.kind]
        km.events += 1
        hit = first_hit.get(id(e))
        if hit is not None:
            km.detected += 1
            km.delays.append(hit - e.onset)
            delays.append(hit - e.onset)

    return DetectorMetrics(
        detector=detector,
        events=len(events),
        detected=len(delays),
        alarms=len(raised),
        true_alarms=true_alarms,
        false_alarms=len(raised) - true_alarms,
        patient_days=patient_days,
        delays=delays,
        false_by_cause=dict(false_by_cause),
        per_kind=dict(per_kind),
        false_by_category=dict(false_by_category),
    )


def to_rows(metrics: list[DetectorMetrics]) -> list[dict]:
    return [m.summary() for m in metrics]


def as_dict(m: DetectorMetrics) -> dict:
    d = asdict(m)
    d["per_kind"] = {k: v.to_dict() for k, v in m.per_kind.items()}
    return d
