"""Storage interface shared by the MongoDB and in-memory implementations."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from ..schemas import VITALS

EPISODE_FIELDS = ("patient_id", "ward", "bed", "category", "severity", "severity_name", "detector", "score", "reasons", "news2", "vitals")


def episode_update(alert: dict[str, Any]) -> dict[str, Any]:
    """How one alert transition changes the episode summary document."""
    upd = {k: alert.get(k) for k in EPISODE_FIELDS}
    upd["status"] = "resolved" if alert["status"] == "resolved" else "active"
    upd["last_ts"] = alert["ts"]
    upd["last_alert_id"] = alert["alert_id"]
    if alert["status"] == "resolved":
        upd["resolved_ts"] = alert["ts"]
        # a resolve message carries "back within limits", keep the original reasons
        upd.pop("reasons", None)
        upd.pop("severity", None)
        upd.pop("severity_name", None)
        upd.pop("score", None)
    return upd


def bucket_rows(rows: list[dict], bucket_s: float) -> list[dict]:
    """Average readings into fixed time buckets (used by the in-memory store)."""
    if bucket_s <= 0 or not rows:
        return rows
    out: list[dict] = []
    cur_key = None
    acc: dict[str, list[float]] = {}
    for r in rows:
        key = int(r["ts"] // bucket_s) * bucket_s
        if key != cur_key and cur_key is not None:
            out.append(_flush(cur_key, acc))
            acc = {}
        cur_key = key
        for v in VITALS:
            if r.get(v) is not None:
                acc.setdefault(v, []).append(r[v])
    if cur_key is not None:
        out.append(_flush(cur_key, acc))
    return out


def _flush(key: float, acc: dict[str, list[float]]) -> dict:
    row: dict[str, Any] = {"ts": float(key)}
    for v in VITALS:
        vals = acc.get(v)
        row[v] = round(sum(vals) / len(vals), 2) if vals else None
    return row


class Repository(ABC):
    @abstractmethod
    def init(self) -> None: ...

    @abstractmethod
    def upsert_patients(self, patients: list[dict]) -> None: ...

    @abstractmethod
    def patients(self) -> list[dict]: ...

    @abstractmethod
    def insert_vitals(self, readings: list[dict]) -> int: ...

    @abstractmethod
    def upsert_alerts(self, alerts: list[dict]) -> int: ...

    @abstractmethod
    def history(self, patient_id: str, since_ts: float, until_ts: float | None = None, bucket_s: float = 0) -> list[dict]: ...

    @abstractmethod
    def episodes(self, status: str | None = None, patient_id: str | None = None, limit: int = 100) -> list[dict]: ...

    @abstractmethod
    def alerts_for(self, patient_id: str, since_ts: float) -> list[dict]: ...

    @abstractmethod
    def acknowledge(self, episode_id: str, actor: str, note: str = "") -> dict | None: ...

    @abstractmethod
    def audit_log(self, limit: int = 100) -> list[dict]: ...

    @abstractmethod
    def counts(self) -> dict[str, int]: ...

    def close(self) -> None:
        return None
