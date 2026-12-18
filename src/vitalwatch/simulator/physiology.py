"""Patient profiles, clinical event templates and sensor artefact templates.

The numbers are loosely based on adult reference ranges and on the kinds of
deterioration seen on general / high-dependency wards. They are not meant to
be a validated physiological model - they are meant to produce streams that
are hard in the same ways real monitor data is hard:

* every patient has their own "normal" (a COPD patient lives at SpO2 89%),
* vitals wander slowly (mean-reverting noise + a daily rhythm),
* real deterioration is usually gradual (sepsis can take an hour to show),
* sensors lie: probes fall off, patients move, cuffs mis-read.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from ..privacy import age_band, pseudonymise
from ..schemas import VITALS

# --- signal model -----------------------------------------------------------

# stationary std-dev of the slow wander (Ornstein-Uhlenbeck process)
WANDER_SD = np.array([3.5, 0.7, 1.2, 5.0, 3.5, 0.12])
# mean-reversion time constant in seconds
WANDER_TAU = np.array([180.0, 240.0, 240.0, 600.0, 600.0, 1800.0])
# white measurement noise
MEAS_SD = np.array([1.0, 0.4, 0.8, 2.5, 2.0, 0.05])
# circadian amplitude (peak late afternoon)
CIRCADIAN_AMP = np.array([4.0, 0.0, 1.0, 6.0, 4.0, 0.25])

ROUNDING = {"hr": 0, "spo2": 0, "rr": 0, "sbp": 0, "dbp": 0, "temp": 1}
CLIP = {
    "hr": (25, 220),
    "spo2": (50, 100),
    "rr": (4, 60),
    "sbp": (50, 260),
    "dbp": (25, 160),
    "temp": (32.0, 42.5),
}

# --- conditions ---------------------------------------------------------------

CONDITIONS: dict[str, dict] = {
    "post-operative": {
        "events": {"hypotension": 3, "tachycardia": 2, "sepsis": 2, "pyrexia": 2, "hypoxaemia": 1},
        "oxygen": 0.2,
    },
    "pneumonia": {
        "events": {"hypoxaemia": 3, "resp_distress": 3, "sepsis": 2, "pyrexia": 2, "tachycardia": 1},
        "oxygen": 0.6,
    },
    "copd": {
        "events": {"hypoxaemia": 3, "resp_distress": 3, "tachycardia": 1},
        "oxygen": 0.7,
        "scale2": True,
    },
    "cardiac": {
        "events": {"tachycardia": 3, "bradycardia": 3, "hypotension": 2, "hypertensive": 2},
        "oxygen": 0.1,
    },
    "stroke": {
        "events": {"hypertensive": 4, "bradycardia": 1, "tachycardia": 1, "hypoxaemia": 1},
        "oxygen": 0.1,
    },
    "sepsis-watch": {
        "events": {"sepsis": 4, "pyrexia": 2, "hypotension": 2, "tachycardia": 1},
        "oxygen": 0.2,
    },
}

# --- clinical events ----------------------------------------------------------
# effect = (mode, lo, hi): "abs" drives the vital towards an absolute target,
# "rel" shifts it relative to the patient's own baseline.

EVENTS: dict[str, dict] = {
    "tachycardia": {
        "effects": {"hr": ("abs", 128, 160), "rr": ("rel", 2, 5)},
        "ramp": (60, 240), "plateau": (600, 1800), "recovery": (120, 480),
    },
    "bradycardia": {
        "effects": {"hr": ("abs", 36, 45), "sbp": ("rel", -20, -8)},
        "ramp": (60, 180), "plateau": (300, 1200), "recovery": (60, 240),
    },
    "hypoxaemia": {
        "effects": {"spo2": ("abs", 81, 88), "rr": ("rel", 5, 10), "hr": ("rel", 10, 20)},
        "ramp": (120, 480), "plateau": (600, 1800), "recovery": (300, 900),
    },
    "hypotension": {
        "effects": {"sbp": ("abs", 72, 86), "dbp": ("abs", 38, 50), "hr": ("rel", 15, 30)},
        "ramp": (180, 600), "plateau": (900, 2400), "recovery": (300, 900),
    },
    "hypertensive": {
        "effects": {"sbp": ("abs", 188, 215), "dbp": ("abs", 108, 125), "hr": ("rel", 5, 12)},
        "ramp": (300, 900), "plateau": (900, 2400), "recovery": (600, 1200),
    },
    "resp_distress": {
        "effects": {"rr": ("abs", 27, 36), "spo2": ("rel", -7, -3), "hr": ("rel", 12, 25)},
        "ramp": (180, 600), "plateau": (600, 1800), "recovery": (300, 900),
    },
    "sepsis": {
        "effects": {
            "temp": ("abs", 38.6, 39.8),
            "hr": ("rel", 28, 45),
            "rr": ("abs", 23, 30),
            "sbp": ("rel", -40, -22),
            "dbp": ("rel", -22, -12),
            "spo2": ("rel", -5, -2),
        },
        "ramp": (1200, 3600), "plateau": (1800, 5400), "recovery": (1800, 3600),
        "confusion": 0.4,
    },
    "pyrexia": {
        "effects": {"temp": ("abs", 38.5, 39.6), "hr": ("rel", 8, 18), "rr": ("rel", 1, 4)},
        "ramp": (900, 2400), "plateau": (1800, 7200), "recovery": (1800, 3600),
    },
}

# --- sensor artefacts and non-actionable physiology ----------------------------------
# rate is per patient per hour, duration in seconds.
#
# The first five are abrupt sensor faults - a signal-quality check catches
# most of them. The last two are the hard cases that make alarm fatigue a
# real problem: a slowly drifting SpO2 from poor peripheral perfusion (cold
# hands, a loose clip) looks just like a desaturation, and a patient walking
# to the bathroom or coughing really does have a fast heart rate for a few
# minutes - it is true, but nobody needs to come running.

ARTIFACTS: dict[str, dict] = {
    "spo2_probe_off": {"rate": 1.5, "duration": (5, 40), "group": "sensor"},
    "motion": {"rate": 1.5, "duration": (5, 25), "group": "sensor"},
    "nibp_cuff": {"rate": 0.6, "duration": (0, 0), "group": "sensor"},
    "lead_off": {"rate": 0.4, "duration": (10, 90), "group": "sensor"},
    "temp_probe": {"rate": 0.25, "duration": (60, 300), "group": "sensor"},
    "low_perfusion": {"rate": 0.5, "duration": (120, 480), "group": "sensor"},
    "exertion": {"rate": 0.4, "duration": (120, 420), "group": "non-actionable"},
}


def smoothstep(x: float) -> float:
    x = min(max(x, 0.0), 1.0)
    return x * x * (3.0 - 2.0 * x)


@dataclass
class PatientProfile:
    index: int
    mrn: str  # stays inside the simulated hospital, never published
    patient_id: str  # pseudonym used everywhere downstream
    bed: str
    ward: str
    age: int
    condition: str
    on_oxygen: bool
    spo2_scale: int
    baseline: np.ndarray
    event_weights: dict[str, float] = field(default_factory=dict)

    def public(self) -> dict:
        """What downstream services are allowed to know about the patient."""
        return {
            "patient_id": self.patient_id,
            "bed": self.bed,
            "ward": self.ward,
            "age_band": age_band(self.age),
            "condition": self.condition,
            "on_oxygen": self.on_oxygen,
            "spo2_scale": self.spo2_scale,
            "baseline": {v: round(float(x), 1) for v, x in zip(VITALS, self.baseline, strict=True)},
        }


def make_profile(index: int, rng: np.random.Generator, ward: str = "W1", key: bytes | None = None) -> PatientProfile:
    condition = str(rng.choice(list(CONDITIONS)))
    spec = CONDITIONS[condition]
    scale2 = bool(spec.get("scale2", False))

    hr = float(np.clip(rng.normal(78, 9), 56, 104))
    spo2 = float(rng.uniform(88.5, 92.0) if scale2 else rng.uniform(95.5, 98.5))
    rr = float(rng.uniform(12, 19))
    sbp_mu = 145 if condition == "stroke" else 124
    sbp = float(np.clip(rng.normal(sbp_mu, 11), 102, 165))
    dbp = float(np.clip(sbp * 0.62 + rng.normal(0, 4), 55, 100))
    temp = float(rng.uniform(36.4, 37.2))

    mrn = f"MRN{int(rng.integers(1_000_000, 9_999_999))}"
    return PatientProfile(
        index=index,
        mrn=mrn,
        patient_id=pseudonymise(mrn, key),
        bed=f"B{index + 1:02d}",
        ward=ward,
        age=int(rng.integers(24, 92)),
        condition=condition,
        on_oxygen=bool(rng.random() < spec["oxygen"]),
        spo2_scale=2 if scale2 else 1,
        baseline=np.array([hr, spo2, rr, sbp, dbp, temp]),
        event_weights=dict(spec["events"]),
    )
