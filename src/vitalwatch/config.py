"""Runtime configuration, read from environment variables.

Every service reads the same settings so a single ``.env`` file (or the
``environment:`` block in docker-compose) configures the whole system.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class TopicSpec:
    name: str
    partitions: int
    config: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Settings:
    kafka_bootstrap: str = field(default_factory=lambda: _env("KAFKA_BOOTSTRAP", "localhost:9092"))
    mongo_uri: str = field(default_factory=lambda: _env("MONGO_URI", "mongodb://localhost:27017"))
    mongo_db: str = field(default_factory=lambda: _env("MONGO_DB", "vitalwatch"))
    ward: str = field(default_factory=lambda: _env("WARD", "W1"))
    model_dir: Path = field(default_factory=lambda: Path(_env("MODEL_DIR", str(ROOT / "models"))))
    reports_dir: Path = field(default_factory=lambda: Path(_env("REPORTS_DIR", str(ROOT / "reports"))))
    vitals_retention_days: int = field(default_factory=lambda: int(_env("VITALS_RETENTION_DAYS", "30")))
    alerts_retention_days: int = field(default_factory=lambda: int(_env("ALERTS_RETENTION_DAYS", "365")))

    topic_raw: str = "vitals.raw"
    topic_enriched: str = "vitals.enriched"
    topic_alerts: str = "vitals.alerts"
    topic_dlq: str = "vitals.dlq"
    topic_patients: str = "ward.patients"

    def topic_specs(self) -> list[TopicSpec]:
        day_ms = 24 * 3600 * 1000
        return [
            # keyed by patient pseudonym -> per-patient ordering, 6-way parallelism
            TopicSpec(self.topic_raw, 6, {"retention.ms": str(day_ms)}),
            TopicSpec(self.topic_enriched, 6, {"retention.ms": str(day_ms)}),
            TopicSpec(self.topic_alerts, 3, {"retention.ms": str(7 * day_ms)}),
            TopicSpec(self.topic_dlq, 1, {"retention.ms": str(7 * day_ms)}),
            # latest metadata per patient (ADT-like), log-compacted
            TopicSpec(self.topic_patients, 1, {"cleanup.policy": "compact"}),
        ]


def get_settings() -> Settings:
    return Settings()
