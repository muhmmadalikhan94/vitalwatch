"""The stream processor: reading in, (enriched reading, alerts) out.

Processing a micro-batch happens in three passes:

1. **state** - for each reading, in order: de-dup / late check, update the
   patient's windows, compute NEWS2 and the feature vector, update the
   learned baseline;
2. **score** - one vectorised model call for the whole batch (the model is
   ~50x cheaper per row in a batch than called row by row);
3. **decide** - run every detector and its alert state machine.

The same object is used by the live Kafka service and by the offline
evaluation, so what we measure is what we deploy.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import numpy as np

from ..schemas import Alert, VitalReading
from .alerting import AlertManager
from .detectors import Context, Detector
from .features import extract, windowed_news2
from .news2 import band
from .state import PatientState


@dataclass(slots=True)
class Result:
    ctx: Context
    alerts: dict[str, list[Alert]] = field(default_factory=dict)


@dataclass
class ProcessorStats:
    processed: int = 0
    dropped_late: int = 0
    dropped_dup: int = 0
    batches: int = 0
    busy_s: float = 0.0

    def to_dict(self) -> dict:
        per = (self.busy_s / self.processed * 1e6) if self.processed else 0.0
        return {
            "processed": self.processed,
            "dropped_late": self.dropped_late,
            "dropped_dup": self.dropped_dup,
            "batches": self.batches,
            "mean_us_per_reading": round(per, 1),
        }


class StreamProcessor:
    def __init__(self, detectors: list[Detector], model=None, short_span: float = 60.0, long_span: float = 300.0) -> None:
        self.detectors = detectors
        self.model = model
        self.short_span = short_span
        self.long_span = long_span
        self.states: dict[str, PatientState] = {}
        self.managers = {
            d.name: AlertManager(d.name, d.raise_after, d.clear_after, d.cooldown) for d in detectors
        }
        self.stats = ProcessorStats()
        # the isolation forest is ~5x more expensive than the GBM - only score it if someone listens
        self.need_iforest = any(d.name == "iforest" for d in detectors)

    def state(self, patient_id: str) -> PatientState:
        st = self.states.get(patient_id)
        if st is None:
            st = self.states[patient_id] = PatientState(patient_id, self.short_span, self.long_span)
        return st

    # ------------------------------------------------------------------ passes

    def prepare(self, r: VitalReading) -> Context | None:
        st = self.state(r.patient_id)
        if not st.accept(r):
            if r.seq and r.seq <= st.last_seq:
                self.stats.dropped_dup += 1
            else:
                self.stats.dropped_late += 1
            return None
        vals = PatientState.signals_of(r)
        st.observe(r, vals)
        total, parts = windowed_news2(st, r)
        x = extract(st, r, vals, total)
        st.learn(r, vals)
        ctx = Context(reading=r, state=st, vals=vals, features=x, news2=total, news2_parts=parts)
        for d in self.detectors:  # snapshot what detectors need *now*, before later readings in the batch
            d.observe(ctx)
        return ctx

    def score(self, ctxs: list[Context]) -> None:
        if self.model is None or not ctxs:
            return
        X = np.stack([c.features for c in ctxs])
        p = self.model.predict(X)
        for c, pi in zip(ctxs, p, strict=True):
            c.p_ml = float(pi)
        if self.need_iforest:
            for c, ai in zip(ctxs, self.model.anomaly(X), strict=True):
                c.p_iforest = float(ai)

    def decide(self, ctx: Context) -> dict[str, list[Alert]]:
        out = {}
        for d in self.detectors:
            findings = d.evaluate(ctx)
            out[d.name] = self.managers[d.name].update(ctx.reading, findings, ctx.news2)
        return out

    # --------------------------------------------------------------- interface

    def process_batch(self, readings: list[VitalReading]) -> list[Result]:
        t0 = time.perf_counter()
        ctxs = [c for c in (self.prepare(r) for r in readings) if c is not None]
        self.score(ctxs)
        results = [Result(c, self.decide(c)) for c in ctxs]
        self.stats.processed += len(ctxs)
        self.stats.batches += 1
        self.stats.busy_s += time.perf_counter() - t0
        return results

    def process(self, r: VitalReading) -> Result | None:
        res = self.process_batch([r])
        return res[0] if res else None


def enriched_message(ctx: Context, naive_alarm: bool = False, active: list[str] | None = None) -> dict:
    """What the dashboard needs per reading: raw vitals + derived scores."""
    r = ctx.reading
    return {
        "patient_id": r.patient_id,
        "ward": r.ward,
        "bed": r.bed,
        "ts": r.ts,
        "ingest_ts": r.ingest_ts,
        "processed_at": time.time(),
        **r.vitals(),
        "on_oxygen": r.on_oxygen,
        "consciousness": r.consciousness,
        "spo2_scale": r.spo2_scale,
        "news2": ctx.news2,
        "news2_band": band(ctx.news2, ctx.news2_parts),
        "risk": None if math.isnan(ctx.p_ml) else round(ctx.p_ml, 4),
        "naive_alarm": naive_alarm,
        "active": active or [],
    }
