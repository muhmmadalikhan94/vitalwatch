"""Feature extraction - one vector per reading, computed from patient state.

The *same* function produces the features for live scoring and for the
training set (the training script replays simulated streams through the
real processor). That rules out training/serving skew, a classic source of
"works in the notebook, fails in production" bugs.

Demographics (age, sex, ethnicity) are deliberately *not* features - see
the ethics section of the report.
"""

from __future__ import annotations

import math

import numpy as np

from ..schemas import UNITS, VITAL_LABELS
from .news2 import news2
from .quality import robust, trusted
from .state import SIGNALS, PatientState

STATS = ("last", "s_mean", "s_std", "s_min", "s_max", "l_mean", "l_std", "l_slope", "dev", "l_dev", "jump", "s_med")
FEATURE_NAMES: list[str] = [f"{s}_{k}" for s in SIGNALS for k in STATS] + [
    "news2",
    "missing_frac",
    "on_oxygen",
    "spo2_scale2",
    "confused",
]
N_FEATURES = len(FEATURE_NAMES)
_NAN = math.nan


def windowed_news2(state: PatientState, r) -> tuple[int, dict[str, int]]:
    """NEWS2 on robust window medians rather than on a single (possibly bogus) reading.

    Signals that fail the quality check are treated as unknown (scored 0)
    instead of being scored on artefact values.
    """
    return news2(
        hr=robust(state, "hr"),
        spo2=robust(state, "spo2"),
        rr=robust(state, "rr"),
        sbp=robust(state, "sbp"),
        temp=robust(state, "temp", long=True),
        on_oxygen=r.on_oxygen,
        consciousness=r.consciousness,
        scale=r.spo2_scale,
    )


def extract(state: PatientState, r, vals: dict[str, float | None], news2_total: int) -> np.ndarray:
    out = np.empty(N_FEATURES, dtype=np.float64)
    i = 0
    for s in SIGNALS:
        sw = state.short[s]
        lw = state.long[s]
        b = state.baseline[s]
        v = vals[s]
        if len(sw):
            s_mean = sw.mean
            out[i:i + 5] = (v if v is not None else _NAN, s_mean, sw.std, sw.min, sw.max)
        else:
            s_mean = _NAN
            out[i:i + 5] = (v if v is not None else _NAN, _NAN, _NAN, _NAN, _NAN)
        if len(lw):
            l_mean = lw.mean
            out[i + 5:i + 8] = (l_mean, lw.std, lw.slope)
        else:
            l_mean = _NAN
            out[i + 5:i + 8] = (_NAN, _NAN, _NAN)
        if b.ready:
            sd = b.sd
            out[i + 8] = (s_mean - b.mean) / sd
            out[i + 9] = (l_mean - b.mean) / sd
        else:
            out[i + 8] = out[i + 9] = _NAN
        out[i + 10] = sw.max_jump
        out[i + 11] = sw.median if len(sw) else _NAN
        i += len(STATS)
    out[i] = news2_total
    out[i + 1] = state.missing.mean if len(state.missing) else 0.0
    out[i + 2] = 1.0 if r.on_oxygen else 0.0
    out[i + 3] = 1.0 if r.spo2_scale == 2 else 0.0
    out[i + 4] = 0.0 if r.consciousness == "A" else 1.0
    return out


_FMT = {"hr": "{:.0f}", "spo2": "{:.0f}", "rr": "{:.0f}", "sbp": "{:.0f}", "dbp": "{:.0f}", "temp": "{:.1f}", "si": "{:.2f}"}


def describe(signal: str, value: float) -> str:
    unit = UNITS.get(signal, "")
    return f"{VITAL_LABELS.get(signal, signal)} {_FMT[signal].format(value)}{(' ' + unit) if unit else ''}"


def top_deviations(state: PatientState, k: int = 3, min_z: float = 2.0) -> list[str]:
    """Human-readable explanation: which signals are furthest from this patient's normal."""
    if state is None:  # offline threshold sweeps replay without state
        return []
    scored = []
    for s in SIGNALS:
        if s == "dbp":
            continue
        b = state.baseline[s]
        w = state.short[s]
        if not b.ready or not len(w) or not trusted(state, s):
            continue
        now = w.median
        z = (now - b.mean) / b.sd
        if abs(z) >= min_z:
            scored.append((abs(z), s, now, b.mean, z))
    scored.sort(reverse=True)
    reasons = []
    for _, s, now, base, z in scored[:k]:
        reasons.append(f"{describe(s, now)} vs usual {_FMT[s].format(base)} ({z:+.1f}σ)")
    return reasons
