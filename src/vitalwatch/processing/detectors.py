"""Anomaly detectors.

Every detector looks at the current :class:`Context` (the reading, the
patient's windows/baseline, the feature vector and model scores) and returns
zero or more :class:`Finding` objects - "this patient currently looks
hypoxaemic, severity 2, because ...". *When* a finding turns into an alert
(persistence, hysteresis, cooldown) is decided by
:class:`~vitalwatch.processing.alerting.AlertManager`, which is the same for
every detector so that the comparison between them is fair.

Two-phase protocol
------------------
``observe(ctx)``  runs immediately after *this* reading updated the patient
                  state, and caches whatever it needs from the state on the
                  context (rule findings, baseline findings, explanations).
``evaluate(ctx)`` runs after the micro-batch has been scored by the model and
                  must only use the cached snapshot plus model scores.

Without this split, a detector evaluated after a whole micro-batch would see
the patient's *later* readings from the same batch - look-ahead that would
flatter the offline evaluation and, live, change behaviour whenever Kafka
delivers a backlog. The split also lets threshold sweeps replay detectors
from cached contexts without any patient state.

Detectors, from naive to ours:

``threshold``  single-reading limit check, like a default bedside monitor
``rules``      windowed + persistence rules with a signal-quality gate, and windowed NEWS2
``baseline``   deviation from the patient's own learned normal (stateful)
``iforest``    unsupervised Isolation Forest on the feature vector
``ml``         supervised gradient-boosted trees on the feature vector
``hybrid``     rules, vetoed or confirmed by the model, plus ML-only
               early warnings and a NEWS2 >= 7 safety net that can't be vetoed
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from ..schemas import VitalReading
from .features import describe, top_deviations
from .quality import trusted
from .state import PatientState


@dataclass(slots=True)
class Finding:
    category: str
    severity: int  # 1 low, 2 medium, 3 high
    score: float
    reasons: list[str] = field(default_factory=list)

    def copy(self) -> "Finding":
        return Finding(self.category, self.severity, self.score, list(self.reasons))


@dataclass(slots=True)
class Context:
    reading: VitalReading
    state: PatientState | None
    vals: dict | None
    features: np.ndarray | None
    news2: int
    news2_parts: dict | None
    p_ml: float = math.nan
    p_iforest: float = math.nan
    # snapshots cached by observe() - valid for this reading only
    rule_findings: list | None = None
    baseline_findings: list | None = None
    deviations: list | None = None


# category, signal, direction, alarm limit, severe limit
LIMITS: list[tuple[str, str, str, float, float]] = [
    ("tachycardia", "hr", ">", 130, 150),
    ("bradycardia", "hr", "<", 45, 38),
    ("hypoxaemia", "spo2", "<", 90, 85),
    ("tachypnoea", "rr", ">", 25, 30),
    ("bradypnoea", "rr", "<", 8, 6),
    ("hypotension", "sbp", "<", 90, 80),
    ("hypertension", "sbp", ">", 185, 200),
    ("fever", "temp", ">", 38.4, 39.2),
    ("hypothermia", "temp", "<", 35.0, 34.0),
]

# COPD patients (SpO2 scale 2) live at 88-92 %, so their limits are lower
SCALE2_SPO2 = (85, 80)


def _limits_for(r: VitalReading, sig: str, alarm: float, severe: float) -> tuple[float, float]:
    if sig == "spo2" and r.spo2_scale == 2:
        return SCALE2_SPO2
    return alarm, severe


def _beyond(value: float, direction: str, limit: float) -> bool:
    return value > limit if direction == ">" else value < limit


def _explain(ctx: Context) -> list[str]:
    if ctx.deviations is None:
        ctx.deviations = top_deviations(ctx.state)
    return list(ctx.deviations)


class Detector:
    name = "base"
    raise_after = 2  # consecutive positive evaluations before an alert is raised
    clear_after = 24  # consecutive negative evaluations (2 min at 5 s) before it resolves
    cooldown = 600.0  # seconds after resolving before the same category can re-alert

    def observe(self, ctx: Context) -> None:
        """Cache what evaluate() needs from patient state. Default: nothing."""

    def evaluate(self, ctx: Context) -> list[Finding]:
        raise NotImplementedError

    def describe(self) -> dict:
        return {
            "name": self.name,
            "raise_after": self.raise_after,
            "clear_after": self.clear_after,
            "cooldown_s": self.cooldown,
        }


class ThresholdDetector(Detector):
    """What a bedside monitor does out of the box: any single reading out of range alarms."""

    name = "threshold"
    raise_after = 1
    clear_after = 1
    cooldown = 0.0

    def evaluate(self, ctx: Context) -> list[Finding]:
        r = ctx.reading
        vals = ctx.vals if ctx.vals is not None else r.vitals()
        out = []
        for cat, sig, d, alarm, severe in LIMITS:
            v = vals.get(sig)
            if v is None:
                continue
            alarm, severe = _limits_for(r, sig, alarm, severe)
            if _beyond(v, d, alarm):
                sev = 3 if _beyond(v, d, severe) else 2
                out.append(Finding(cat, sev, 1.0, [f"{describe(sig, v)} (limit {d}{alarm:g})"]))
        return out


class WindowRuleDetector(Detector):
    """Persistence rules on sliding windows + NEWS2 on window medians.

    A limit breach only counts if the 60 s window *median* is beyond the
    limit, at least ``persistence`` of the samples in the window agree, and
    the signal passes the quality check (no physiologically impossible
    jumps in the window). Temperature changes slowly and its probe is easily
    dislodged, so it uses the 5 min window.
    """

    name = "rules"
    raise_after = 2
    clear_after = 24
    cooldown = 600.0

    def __init__(self, persistence: float = 0.7, min_samples: int = 6) -> None:
        self.persistence = persistence
        self.min_samples = min_samples

    def observe(self, ctx: Context) -> None:
        if ctx.rule_findings is None:
            ctx.rule_findings = self._findings(ctx)

    def evaluate(self, ctx: Context) -> list[Finding]:
        if ctx.rule_findings is None:
            self.observe(ctx)
        return [f.copy() for f in ctx.rule_findings]

    def _findings(self, ctx: Context) -> list[Finding]:
        r, st = ctx.reading, ctx.state
        out = []
        for cat, sig, d, alarm, severe in LIMITS:
            long = sig == "temp"
            w = st.long[sig] if long else st.short[sig]
            if len(w) < self.min_samples or not trusted(st, sig, long):
                continue
            alarm, severe = _limits_for(r, sig, alarm, severe)
            m = w.median
            if not _beyond(m, d, alarm):
                continue
            frac = w.fraction(lambda v, d=d, alarm=alarm: _beyond(v, d, alarm))
            if frac < self.persistence:
                continue
            sev = 3 if _beyond(m, d, severe) else 2
            span = int(w.span)
            out.append(Finding(cat, sev, frac, [f"{describe(sig, m)} sustained over {span} s ({frac:.0%} of samples beyond {alarm:g})"]))
        if ctx.news2 >= 5:
            sev = 3 if ctx.news2 >= 7 else 2
            parts = ", ".join(f"{k} {v}" for k, v in (ctx.news2_parts or {}).items() if v)
            out.append(Finding("deterioration", sev, ctx.news2 / 10.0, [f"NEWS2 {ctx.news2} ({parts})"]))
        return out


class BaselineDetector(Detector):
    """Stateful, patient-specific: flags sustained drift from this patient's own normal.

    Catches changes that are still inside population limits (HR 62 -> 105 in an
    athlete-like patient) - the early, quiet part of sepsis.
    """

    name = "baseline"
    raise_after = 3
    clear_after = 24
    cooldown = 600.0

    # signal -> which direction is clinically worrying (+1 up, -1 down, 0 both)
    WATCH = {"hr": 0, "spo2": -1, "rr": 1, "sbp": 0, "temp": 1, "si": 1}

    def __init__(self, z_short: float = 3.5, z_long: float = 3.0) -> None:
        self.z_short = z_short
        self.z_long = z_long

    def observe(self, ctx: Context) -> None:
        if ctx.baseline_findings is None:
            ctx.baseline_findings = self._findings(ctx)

    def evaluate(self, ctx: Context) -> list[Finding]:
        if ctx.baseline_findings is None:
            self.observe(ctx)
        return [f.copy() for f in ctx.baseline_findings]

    def _findings(self, ctx: Context) -> list[Finding]:
        st = ctx.state
        hits = []
        for sig, direction in self.WATCH.items():
            b = st.baseline[sig]
            sw, lw = st.short[sig], st.long[sig]
            if not b.ready or len(sw) < 6 or len(lw) < 24:
                continue
            if not (trusted(st, sig) and trusted(st, sig, long=True)):
                continue
            zs = (sw.median - b.mean) / b.sd
            zl = (lw.median - b.mean) / b.sd
            if direction:
                zs, zl = zs * direction, zl * direction
            else:
                zs, zl = abs(zs), abs(zl)
            if zs >= self.z_short and zl >= self.z_long:
                hits.append((zl, sig))
        if not hits:
            return []
        n = len(hits)
        sev = 3 if n >= 3 else (2 if n == 2 else 1)
        return [Finding("deterioration", sev, min(1.0, max(z for z, _ in hits) / 10.0),
                        top_deviations(st, k=3, min_z=self.z_long))]


class ModelDetector(Detector):
    """Supervised model: P(clinically significant event in progress | features)."""

    name = "ml"
    raise_after = 2
    clear_after = 24
    cooldown = 600.0

    def __init__(self, threshold: float = 0.5) -> None:
        self.threshold = threshold

    def observe(self, ctx: Context) -> None:
        _explain(ctx)

    def evaluate(self, ctx: Context) -> list[Finding]:
        p = ctx.p_ml
        if math.isnan(p) or p < self.threshold:
            return []
        sev = 3 if p >= 0.97 else 2
        return [Finding("deterioration", sev, p, [f"model risk {p:.2f}"] + (ctx.deviations or []))]


class IsolationForestDetector(Detector):
    """Unsupervised: 'this feature vector looks unlike normal ward data'."""

    name = "iforest"
    raise_after = 2
    clear_after = 24
    cooldown = 600.0

    def __init__(self, threshold: float = 0.6) -> None:
        self.threshold = threshold

    def observe(self, ctx: Context) -> None:
        _explain(ctx)

    def evaluate(self, ctx: Context) -> list[Finding]:
        s = ctx.p_iforest
        if math.isnan(s) or s < self.threshold:
            return []
        return [Finding("anomaly", 2, s, [f"anomaly score {s:.2f}"] + (ctx.deviations or []))]


class HybridDetector(Detector):
    """Clinical rules for *what* is wrong, the model for *whether* to believe it.

    * a windowed rule finding is kept only if the model agrees at least a
      little (``p >= veto``) - this is what kills artefact-driven alarms;
    * the model alone may raise a ``deterioration`` alert when it is very
      confident (``p >= confident``) - early warning before limits are crossed;
    * NEWS2 >= 7 always alerts. The model is never allowed to silence an
      emergency-level score.
    """

    name = "hybrid"
    raise_after = 2
    clear_after = 24
    cooldown = 600.0

    def __init__(self, veto: float = 0.2, confident: float = 0.85) -> None:
        self.rules = WindowRuleDetector()
        self.veto = veto
        self.confident = confident

    def observe(self, ctx: Context) -> None:
        self.rules.observe(ctx)
        _explain(ctx)

    def evaluate(self, ctx: Context) -> list[Finding]:
        p = ctx.p_ml
        have_model = not math.isnan(p)
        out: list[Finding] = []
        for f in self.rules.evaluate(ctx):
            emergency = f.category == "deterioration" and ctx.news2 >= 7
            if not have_model or emergency or p >= self.veto:
                if have_model:
                    f.reasons.append(f"model risk {p:.2f}")
                out.append(f)
        if have_model and p >= self.confident and not out:
            sev = 3 if p >= 0.99 else 2
            out.append(Finding("deterioration", sev, p, [f"early warning: model risk {p:.2f}"] + (ctx.deviations or [])))
        return out

    def describe(self) -> dict:
        d = super().describe()
        d.update({"veto": self.veto, "confident": self.confident})
        return d


def build_detectors(names: list[str], ml_threshold: float = 0.5, iforest_threshold: float = 0.6,
                    hybrid_veto: float = 0.2, hybrid_confident: float = 0.85) -> list[Detector]:
    factory = {
        "threshold": lambda: ThresholdDetector(),
        "rules": lambda: WindowRuleDetector(),
        "baseline": lambda: BaselineDetector(),
        "iforest": lambda: IsolationForestDetector(iforest_threshold),
        "ml": lambda: ModelDetector(ml_threshold),
        "hybrid": lambda: HybridDetector(hybrid_veto, hybrid_confident),
    }
    unknown = set(names) - set(factory)
    if unknown:
        raise ValueError(f"unknown detectors: {sorted(unknown)}")
    return [factory[n]() for n in names]


ALL_DETECTORS = ["threshold", "rules", "baseline", "iforest", "ml", "hybrid"]
