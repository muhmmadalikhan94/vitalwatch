"""Turning findings into alerts: persistence, hysteresis, escalation, cooldown.

A detector saying "abnormal" once is not an alert. Per (patient, category)
the manager runs a small state machine::

            hits >= raise_after               severity goes up
    IDLE ─────────────────────────▶ ACTIVE ──────────────────▶ ACTIVE (escalated)
     ▲                                │
     │   misses >= clear_after        │
     └──────── (cooldown) ◀───────────┘

* ``raise_after``  - consecutive positive evaluations required (debounce)
* ``clear_after``  - consecutive negative evaluations before resolving, so an
                     alert does not flap on/off around the limit (hysteresis)
* ``cooldown``     - quiet period after resolving; a *high* severity finding
                     breaks through the cooldown so we never sit on an emergency

Each transition is published as its own message (raised / escalated /
resolved) sharing an ``episode_id``, which is how the dashboard and the
evaluation tie them together.
"""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass

from ..schemas import Alert, VitalReading
from .detectors import Finding


@dataclass(slots=True)
class Episode:
    hits: int = 0
    misses: int = 0
    active: bool = False
    severity: int = 0
    onset_ts: float = 0.0
    episode_id: str = ""
    cooldown_until: float = -math.inf
    score: float = 0.0


class AlertManager:
    def __init__(self, detector: str, raise_after: int = 2, clear_after: int = 6, cooldown: float = 300.0) -> None:
        self.detector = detector
        self.raise_after = max(1, raise_after)
        self.clear_after = max(1, clear_after)
        self.cooldown = cooldown
        self._episodes: dict[str, dict[str, Episode]] = {}
        self.raised = 0

    def active(self, patient_id: str) -> dict[str, Episode]:
        return {c: e for c, e in self._episodes.get(patient_id, {}).items() if e.active}

    def _alert(self, r: VitalReading, cat: str, ep: Episode, status: str, f: Finding | None, news2: int | None) -> Alert:
        return Alert(
            patient_id=r.patient_id,
            category=cat,
            severity=ep.severity,
            status=status,
            detector=self.detector,
            score=round(float(f.score if f else ep.score), 4),
            ts=r.ts,
            onset_ts=ep.onset_ts,
            reasons=list(f.reasons) if f else ["back within normal limits"],
            ward=r.ward,
            bed=r.bed,
            news2=news2,
            vitals=r.vitals(),
            episode_id=ep.episode_id,
            reading_ingest_ts=r.ingest_ts,
            emitted_at=time.time(),
        )

    def update(self, r: VitalReading, findings: list[Finding], news2: int | None = None) -> list[Alert]:
        pid, ts = r.patient_id, r.ts
        eps = self._episodes.get(pid)
        if eps is None:
            if not findings:
                return []
            eps = self._episodes[pid] = {}

        out: list[Alert] = []
        seen: dict[str, Finding] = {}
        for f in findings:  # one finding per category, keep the worst
            prev = seen.get(f.category)
            if prev is None or (f.severity, f.score) > (prev.severity, prev.score):
                seen[f.category] = f

        for cat, f in seen.items():
            ep = eps.get(cat)
            if ep is None:
                ep = eps[cat] = Episode()
            ep.misses = 0
            ep.hits += 1
            if ep.hits == 1 and not ep.active:
                ep.onset_ts = ts
            if not ep.active:
                if ep.hits >= self.raise_after and (ts >= ep.cooldown_until or f.severity >= 3):
                    ep.active = True
                    ep.severity = f.severity
                    ep.score = f.score
                    ep.episode_id = uuid.uuid4().hex
                    self.raised += 1
                    out.append(self._alert(r, cat, ep, "raised", f, news2))
            elif f.severity > ep.severity:
                ep.severity = f.severity
                ep.score = f.score
                out.append(self._alert(r, cat, ep, "escalated", f, news2))

        for cat in [c for c in eps if c not in seen]:
            ep = eps[cat]
            ep.hits = 0
            if not ep.active:
                if ep.cooldown_until <= ts:
                    del eps[cat]
                continue
            ep.misses += 1
            if ep.misses >= self.clear_after:
                out.append(self._alert(r, cat, ep, "resolved", None, news2))
                ep.active = False
                ep.misses = 0
                ep.cooldown_until = ts + self.cooldown
        if not eps:
            del self._episodes[pid]
        return out
