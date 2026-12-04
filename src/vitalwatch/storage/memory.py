"""In-memory repository with the same behaviour as the MongoDB one (demo + tests)."""

from __future__ import annotations

import bisect
import threading
import time
from collections import defaultdict, deque

from .base import Repository, bucket_rows, episode_update


class MemoryRepository(Repository):
    def __init__(self, max_points_per_patient: int = 20_000) -> None:
        self._lock = threading.RLock()
        self._patients: dict[str, dict] = {}
        self._vitals: dict[str, deque] = defaultdict(lambda: deque(maxlen=max_points_per_patient))
        self._alerts: dict[str, dict] = {}
        self._episodes: dict[str, dict] = {}
        self._audit: list[dict] = []

    def init(self) -> None:
        return None

    def upsert_patients(self, patients: list[dict]) -> None:
        with self._lock:
            for p in patients:
                self._patients[p["patient_id"]] = {**self._patients.get(p["patient_id"], {}), **p}

    def patients(self) -> list[dict]:
        with self._lock:
            return sorted(self._patients.values(), key=lambda p: p.get("bed", ""))

    def insert_vitals(self, readings: list[dict]) -> int:
        with self._lock:
            for r in readings:
                self._vitals[r["patient_id"]].append(r)
        return len(readings)

    def upsert_alerts(self, alerts: list[dict]) -> int:
        with self._lock:
            for a in alerts:
                if a["alert_id"] in self._alerts:
                    continue  # idempotent: redelivered message
                self._alerts[a["alert_id"]] = dict(a)
                ep = self._episodes.setdefault(
                    a["episode_id"],
                    {"episode_id": a["episode_id"], "raised_ts": a["ts"], "onset_ts": a["onset_ts"], "acknowledged": None},
                )
                ep.update(episode_update(a))
        return len(alerts)

    def history(self, patient_id: str, since_ts: float, until_ts: float | None = None, bucket_s: float = 0) -> list[dict]:
        with self._lock:
            rows = list(self._vitals.get(patient_id, ()))
        keys = [r["ts"] for r in rows]
        lo = bisect.bisect_left(keys, since_ts)
        hi = bisect.bisect_right(keys, until_ts) if until_ts is not None else len(rows)
        sel = [{k: r.get(k) for k in ("ts", "hr", "spo2", "rr", "sbp", "dbp", "temp")} for r in rows[lo:hi]]
        return bucket_rows(sel, bucket_s)

    def episodes(self, status: str | None = None, patient_id: str | None = None, limit: int = 100) -> list[dict]:
        with self._lock:
            eps = [dict(e) for e in self._episodes.values()]
        if status:
            eps = [e for e in eps if e["status"] == status]
        if patient_id:
            eps = [e for e in eps if e["patient_id"] == patient_id]
        eps.sort(key=lambda e: e["last_ts"], reverse=True)
        return eps[:limit]

    def alerts_for(self, patient_id: str, since_ts: float) -> list[dict]:
        with self._lock:
            out = [dict(a) for a in self._alerts.values() if a["patient_id"] == patient_id and a["ts"] >= since_ts]
        return sorted(out, key=lambda a: a["ts"])

    def acknowledge(self, episode_id: str, actor: str, note: str = "") -> dict | None:
        with self._lock:
            ep = self._episodes.get(episode_id)
            if ep is None:
                return None
            ack = {"by": actor, "at": time.time(), "note": note}
            ep["acknowledged"] = ack
            self._audit.append({"ts": ack["at"], "actor": actor, "action": "acknowledge", "episode_id": episode_id,
                                "patient_id": ep["patient_id"], "note": note})
            return dict(ep)

    def audit_log(self, limit: int = 100) -> list[dict]:
        with self._lock:
            return list(reversed(self._audit[-limit:]))

    def counts(self) -> dict[str, int]:
        with self._lock:
            return {
                "patients": len(self._patients),
                "vitals": sum(len(v) for v in self._vitals.values()),
                "alerts": len(self._alerts),
                "episodes": len(self._episodes),
                "audit": len(self._audit),
            }
