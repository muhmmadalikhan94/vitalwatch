"""Signal quality index (SQI).

Bodies are slow; sensors are not. A temperature that moves 2 °C between two
readings five seconds apart, or an SpO2 that falls 30 points in one sample,
is a probe that fell off - not a patient. Clinical monitors call this a
signal-quality index. Ours is deliberately simple: if the largest
sample-to-sample jump inside a window is beyond what physiology can do in
one sampling interval, the signal is untrusted for as long as that jump
stays in the window.

The limits sit well above the fastest change any simulated *clinical*
event produces (e.g. a 60 s onset of tachycardia moves HR ~11 bpm/sample).
"""

from __future__ import annotations

import math

from .state import PatientState

JUMP_LIMIT = {"hr": 25.0, "spo2": 6.0, "rr": 8.0, "sbp": 30.0, "dbp": 25.0, "temp": 0.6, "si": 0.35}


def trusted(state: PatientState, signal: str, long: bool = False) -> bool:
    w = state.long[signal] if long else state.short[signal]
    return w.max_jump <= JUMP_LIMIT[signal]


def robust(state: PatientState, signal: str, long: bool = False) -> float | None:
    """Median of the window if the signal is trustworthy, else None (unknown)."""
    w = state.long[signal] if long else state.short[signal]
    if not len(w) or w.max_jump > JUMP_LIMIT[signal]:
        return None
    m = w.median
    return None if math.isnan(m) else m
