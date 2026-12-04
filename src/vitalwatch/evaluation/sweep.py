"""Cheap threshold sweeps.

Re-running the full stream for every candidate threshold would be slow, so
we record one *frame* per reading (the reading, its NEWS2, the model scores
and the rule findings) and replay just the detector + alert state machine
for each setting. The detectors are the real ones - only patient state is
missing, which they do not need for scoring (it is used for explanations).
"""

from __future__ import annotations

from dataclasses import dataclass

from ..processing import AlertManager, Context, StreamProcessor
from ..processing.detectors import Detector, WindowRuleDetector
from ..schemas import Alert
from .metrics import DetectorMetrics, score
from .replay import ReplayResult


def frames_from(results_ctxs: list[Context]) -> list[Context]:
    slim = []
    for c in results_ctxs:
        slim.append(
            Context(  # keep memory small: no state, features or per-signal dicts
                reading=c.reading,
                state=None,
                vals=None,
                features=None,
                news2=c.news2,
                news2_parts=None,
                p_ml=c.p_ml,
                p_iforest=c.p_iforest,
                rule_findings=c.rule_findings,
                baseline_findings=c.baseline_findings,
                deviations=c.deviations,
            )
        )
    return slim


class FrameRecorder(StreamProcessor):
    """A processor that also keeps a slim copy of every context it scores."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.frames: list[Context] = []
        self.need_iforest = self.model is not None  # sweeps need every score
        self._rules = WindowRuleDetector()

    def prepare(self, r):
        ctx = super().prepare(r)
        if ctx is not None:
            self._rules.observe(ctx)  # rule findings are needed by hybrid sweeps
        return ctx

    def decide(self, ctx: Context):
        out = super().decide(ctx)
        self.frames.append(frames_from([ctx])[0])
        return out


def run_detector(frames: list[Context], detector: Detector) -> list[Alert]:
    mgr = AlertManager(detector.name, detector.raise_after, detector.clear_after, detector.cooldown)
    out: list[Alert] = []
    for c in frames:
        al = mgr.update(c.reading, detector.evaluate(c), c.news2)
        if al:
            out.extend(al)
    return out


@dataclass
class SweepPoint:
    params: dict
    metrics: DetectorMetrics


def sweep(frames: list[Context], res: ReplayResult, make, grid: list[dict]) -> list[SweepPoint]:
    points = []
    for params in grid:
        det = make(**params)
        alerts = run_detector(frames, det)
        m = score(det.name, alerts, res.sim.ground_truth, res.sim.artifact_log, res.patient_days, not_before=res.not_before)
        points.append(SweepPoint(params, m))
    return points
