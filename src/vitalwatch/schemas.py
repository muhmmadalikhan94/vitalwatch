"""Message types that travel over the bus and into storage.

Everything here is plain data. Serialisation is explicit (``to_dict`` /
``from_dict``) so the same shapes are used by Kafka, the in-memory bus,
MongoDB and the dashboard websocket without any hidden magic.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

VITALS: tuple[str, ...] = ("hr", "spo2", "rr", "sbp", "dbp", "temp")

VITAL_LABELS = {
    "hr": "Heart rate",
    "spo2": "SpO2",
    "rr": "Resp. rate",
    "sbp": "Systolic BP",
    "dbp": "Diastolic BP",
    "temp": "Temperature",
    "si": "Shock index",
}

UNITS = {
    "hr": "bpm",
    "spo2": "%",
    "rr": "/min",
    "sbp": "mmHg",
    "dbp": "mmHg",
    "temp": "°C",
    "si": "",
}

# Hard physiological plausibility limits. A value outside these is not an
# abnormal patient, it is a broken message, and goes to the dead-letter topic.
PLAUSIBLE = {
    "hr": (0.0, 300.0),
    "spo2": (0.0, 100.0),
    "rr": (0.0, 80.0),
    "sbp": (0.0, 300.0),
    "dbp": (0.0, 250.0),
    "temp": (25.0, 45.0),
}

CONSCIOUSNESS_LEVELS = ("A", "C", "V", "P", "U")

SEVERITY_NAMES = {1: "low", 2: "medium", 3: "high"}
SEVERITY_LEVELS = {v: k for k, v in SEVERITY_NAMES.items()}


class InvalidMessage(ValueError):
    """Raised when an incoming message cannot be turned into a reading."""


def _num(value: Any, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidMessage(f"{name} must be numeric, got {type(value).__name__}")
    value = float(value)
    if math.isnan(value):
        return None
    lo, hi = PLAUSIBLE[name]
    if not lo <= value <= hi:
        raise InvalidMessage(f"{name}={value} outside plausible range [{lo}, {hi}]")
    return value


@dataclass(slots=True)
class VitalReading:
    patient_id: str
    ts: float
    hr: float | None = None
    spo2: float | None = None
    rr: float | None = None
    sbp: float | None = None
    dbp: float | None = None
    temp: float | None = None
    ward: str = "W1"
    bed: str = ""
    seq: int = 0
    on_oxygen: bool = False
    consciousness: str = "A"
    spo2_scale: int = 1
    ingest_ts: float | None = None

    def get(self, vital: str) -> float | None:
        return getattr(self, vital)

    def vitals(self) -> dict[str, float | None]:
        return {v: getattr(self, v) for v in VITALS}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VitalReading":
        if not isinstance(data, dict):
            raise InvalidMessage("reading must be a JSON object")
        pid = data.get("patient_id")
        if not pid or not isinstance(pid, str):
            raise InvalidMessage("missing patient_id")
        ts = data.get("ts")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not math.isfinite(ts):
            raise InvalidMessage("missing or invalid ts")
        consciousness = data.get("consciousness", "A") or "A"
        if consciousness not in CONSCIOUSNESS_LEVELS:
            raise InvalidMessage(f"unknown consciousness level {consciousness!r}")
        scale = int(data.get("spo2_scale", 1) or 1)
        if scale not in (1, 2):
            raise InvalidMessage("spo2_scale must be 1 or 2")
        ingest = data.get("ingest_ts")
        return cls(
            patient_id=pid,
            ts=float(ts),
            hr=_num(data.get("hr"), "hr"),
            spo2=_num(data.get("spo2"), "spo2"),
            rr=_num(data.get("rr"), "rr"),
            sbp=_num(data.get("sbp"), "sbp"),
            dbp=_num(data.get("dbp"), "dbp"),
            temp=_num(data.get("temp"), "temp"),
            ward=str(data.get("ward", "W1")),
            bed=str(data.get("bed", "")),
            seq=int(data.get("seq", 0) or 0),
            on_oxygen=bool(data.get("on_oxygen", False)),
            consciousness=consciousness,
            spo2_scale=scale,
            ingest_ts=float(ingest) if isinstance(ingest, (int, float)) else None,
        )


@dataclass(slots=True)
class Alert:
    patient_id: str
    category: str
    severity: int
    status: str  # raised | escalated | resolved
    detector: str
    score: float
    ts: float  # event time of the reading that triggered this transition
    onset_ts: float  # event time the abnormality was first seen in this episode
    reasons: list[str] = field(default_factory=list)
    ward: str = "W1"
    bed: str = ""
    news2: int | None = None
    vitals: dict[str, float | None] = field(default_factory=dict)
    alert_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    episode_id: str = ""
    reading_ingest_ts: float | None = None
    emitted_at: float | None = None

    @property
    def severity_name(self) -> str:
        return SEVERITY_NAMES.get(self.severity, "low")

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["severity_name"] = self.severity_name
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Alert":
        data = dict(data)
        data.pop("severity_name", None)
        data.pop("_id", None)
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass(slots=True)
class GroundTruthEvent:
    """A clinically meaningful event injected by the simulator."""

    patient_id: str
    kind: str
    onset: float  # physiology starts to change
    peak: float  # full effect reached
    end: float  # back to baseline
    severity: str = "moderate"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ArtifactRecord:
    """A sensor artefact injected by the simulator (should NOT alarm)."""

    patient_id: str
    kind: str
    start: float
    end: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
