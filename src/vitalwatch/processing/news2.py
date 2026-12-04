"""National Early Warning Score 2 (Royal College of Physicians, 2017).

NEWS2 is the standard track-and-trigger score used on UK wards. Each vital
sign is scored 0-3 and the sum maps to a clinical response:

    0-4  low          (a single parameter scoring 3 -> "low-medium")
    5-6  medium       urgent ward-based response
    7+   high         emergency response

SpO2 has two scales. Scale 2 is for patients with hypercapnic respiratory
failure (typically COPD) whose target saturation is 88-92%; scoring them on
scale 1 would make them permanently "abnormal".
"""

from __future__ import annotations

import math


def _ok(x: float | None) -> bool:
    return x is not None and not (isinstance(x, float) and math.isnan(x))


def score_rr(rr: float | None) -> int:
    if not _ok(rr):
        return 0
    rr = round(rr)
    if rr <= 8:
        return 3
    if rr <= 11:
        return 1
    if rr <= 20:
        return 0
    if rr <= 24:
        return 2
    return 3


def score_spo2(spo2: float | None, scale: int = 1, on_oxygen: bool = False) -> int:
    if not _ok(spo2):
        return 0
    s = round(spo2)
    if scale == 2:
        if s <= 83:
            return 3
        if s <= 85:
            return 2
        if s <= 87:
            return 1
        if s <= 92 or not on_oxygen:
            return 0
        if s <= 94:
            return 1
        if s <= 96:
            return 2
        return 3
    if s <= 91:
        return 3
    if s <= 93:
        return 2
    if s <= 95:
        return 1
    return 0


def score_air(on_oxygen: bool) -> int:
    return 2 if on_oxygen else 0


def score_sbp(sbp: float | None) -> int:
    if not _ok(sbp):
        return 0
    s = round(sbp)
    if s <= 90:
        return 3
    if s <= 100:
        return 2
    if s <= 110:
        return 1
    if s <= 219:
        return 0
    return 3


def score_hr(hr: float | None) -> int:
    if not _ok(hr):
        return 0
    h = round(hr)
    if h <= 40:
        return 3
    if h <= 50:
        return 1
    if h <= 90:
        return 0
    if h <= 110:
        return 1
    if h <= 130:
        return 2
    return 3


def score_consciousness(level: str) -> int:
    return 0 if level == "A" else 3


def score_temp(temp: float | None) -> int:
    if not _ok(temp):
        return 0
    t = round(temp, 1)
    if t <= 35.0:
        return 3
    if t <= 36.0:
        return 1
    if t <= 38.0:
        return 0
    if t <= 39.0:
        return 1
    return 2


def news2(
    hr: float | None,
    spo2: float | None,
    rr: float | None,
    sbp: float | None,
    temp: float | None,
    on_oxygen: bool = False,
    consciousness: str = "A",
    scale: int = 1,
) -> tuple[int, dict[str, int]]:
    parts = {
        "rr": score_rr(rr),
        "spo2": score_spo2(spo2, scale, on_oxygen),
        "air": score_air(on_oxygen),
        "sbp": score_sbp(sbp),
        "hr": score_hr(hr),
        "consciousness": score_consciousness(consciousness),
        "temp": score_temp(temp),
    }
    return sum(parts.values()), parts


def band(total: int, parts: dict[str, int] | None = None) -> str:
    if total >= 7:
        return "high"
    if total >= 5:
        return "medium"
    if parts and max(parts.values()) >= 3:
        return "low-medium"
    return "low"
