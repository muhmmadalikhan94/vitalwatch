"""MongoDB repository.

Collections
-----------
``vitals``    **time-series collection** (MongoDB >= 5). ``timeField=t``,
              ``metaField=meta`` (patient, ward, bed). MongoDB buckets the
              readings of one patient internally, so a day of 5-second data
              for a patient is a few dozen compressed bucket documents
              instead of 17 280 small ones. ``expireAfterSeconds`` deletes
              raw vitals after the retention period (data minimisation).
``alerts``    every alert transition, ``_id = alert_id`` -> inserting the
              same message twice is a no-op (idempotent sink).
``episodes``  one document per alert episode with its current status, the
              cheap thing the dashboard queries for "active alerts".
``patients``  pseudonymous patient metadata (bed, age band, condition).
``audit``     who acknowledged what, when (accountability).
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

from .base import Repository, episode_update

try:  # pragma: no cover - import guard
    from pymongo import ASCENDING, DESCENDING, MongoClient, UpdateOne
    from pymongo.errors import BulkWriteError, CollectionInvalid
except ImportError:  # pragma: no cover
    MongoClient = None  # type: ignore

VITAL_FIELDS = ("hr", "spo2", "rr", "sbp", "dbp", "temp")


def _dt(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def _ts(dt: datetime) -> float:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


class MongoRepository(Repository):
    def __init__(self, uri: str, db: str, vitals_retention_days: int = 30, alerts_retention_days: int = 365) -> None:
        if MongoClient is None:
            raise RuntimeError("pymongo is not installed: pip install 'vitalwatch[mongo]'")
        self.client = MongoClient(uri, serverSelectionTimeoutMS=10_000, tz_aware=True)
        self.db = self.client[db]
        self.vitals_retention = vitals_retention_days * 86400
        self.alerts_retention = alerts_retention_days * 86400

    # ------------------------------------------------------------------ schema

    def init(self) -> None:
        db = self.db
        existing = set(db.list_collection_names())
        if "vitals" not in existing:
            try:
                db.create_collection(
                    "vitals",
                    timeseries={"timeField": "t", "metaField": "meta", "granularity": "seconds"},
                    expireAfterSeconds=self.vitals_retention,
                )
            except CollectionInvalid:
                pass
        db.vitals.create_index([("meta.patient_id", ASCENDING), ("t", ASCENDING)])

        db.alerts.create_index([("episode_id", ASCENDING)])
        db.alerts.create_index([("patient_id", ASCENDING), ("ts", DESCENDING)])
        db.alerts.create_index([("created", ASCENDING)], expireAfterSeconds=self.alerts_retention)

        db.episodes.create_index([("status", ASCENDING), ("last_ts", DESCENDING)])
        db.episodes.create_index([("patient_id", ASCENDING), ("last_ts", DESCENDING)])
        db.episodes.create_index([("created", ASCENDING)], expireAfterSeconds=self.alerts_retention)

        db.audit.create_index([("ts", DESCENDING)])

    # ---------------------------------------------------------------- patients

    def upsert_patients(self, patients: list[dict]) -> None:
        if not patients:
            return
        ops = [UpdateOne({"_id": p["patient_id"]}, {"$set": p}, upsert=True) for p in patients]
        self.db.patients.bulk_write(ops, ordered=False)

    def patients(self) -> list[dict]:
        return [{k: v for k, v in d.items() if k != "_id"} for d in self.db.patients.find().sort("bed", ASCENDING)]

    # ------------------------------------------------------------------ vitals

    def insert_vitals(self, readings: list[dict]) -> int:
        if not readings:
            return 0
        docs = []
        for r in readings:
            doc = {
                "t": _dt(r["ts"]),
                "meta": {"patient_id": r["patient_id"], "ward": r.get("ward"), "bed": r.get("bed")},
                "seq": r.get("seq"),
                "on_oxygen": r.get("on_oxygen"),
                "consciousness": r.get("consciousness"),
            }
            for v in VITAL_FIELDS:
                if r.get(v) is not None:
                    doc[v] = r[v]
            docs.append(doc)
        self.db.vitals.insert_many(docs, ordered=False)
        return len(docs)

    def history(self, patient_id: str, since_ts: float, until_ts: float | None = None, bucket_s: float = 0) -> list[dict]:
        match: dict = {"meta.patient_id": patient_id, "t": {"$gte": _dt(since_ts)}}
        if until_ts is not None:
            match["t"]["$lte"] = _dt(until_ts)
        if bucket_s and bucket_s > 0:
            pipeline = [
                {"$match": match},
                {
                    "$group": {
                        "_id": {"$dateTrunc": {"date": "$t", "unit": "second", "binSize": int(bucket_s)}},
                        **{v: {"$avg": f"${v}"} for v in VITAL_FIELDS},
                    }
                },
                {"$sort": {"_id": 1}},
            ]
            rows = self.db.vitals.aggregate(pipeline)
            return [
                {"ts": _ts(r["_id"]), **{v: (round(r[v], 2) if r.get(v) is not None else None) for v in VITAL_FIELDS}}
                for r in rows
            ]
        cur = self.db.vitals.find(match, {"_id": 0, "t": 1, **{v: 1 for v in VITAL_FIELDS}}).sort("t", ASCENDING)
        return [{"ts": _ts(d["t"]), **{v: d.get(v) for v in VITAL_FIELDS}} for d in cur]

    # ------------------------------------------------------------------ alerts

    def upsert_alerts(self, alerts: list[dict]) -> int:
        if not alerts:
            return 0
        now = datetime.now(tz=timezone.utc)
        alert_ops = []
        episode_ops = []
        for a in alerts:
            doc = {**a, "created": now}
            alert_ops.append(UpdateOne({"_id": a["alert_id"]}, {"$setOnInsert": doc}, upsert=True))
            episode_ops.append(
                UpdateOne(
                    {"_id": a["episode_id"]},
                    {
                        "$set": episode_update(a),
                        "$setOnInsert": {
                            "episode_id": a["episode_id"],
                            "raised_ts": a["ts"],
                            "onset_ts": a["onset_ts"],
                            "acknowledged": None,
                            "created": now,
                        },
                    },
                    upsert=True,
                )
            )
        try:
            self.db.alerts.bulk_write(alert_ops, ordered=False)
        except BulkWriteError:  # pragma: no cover - duplicate races are harmless
            pass
        # episode updates must apply in order (raised before resolved)
        self.db.episodes.bulk_write(episode_ops, ordered=True)
        return len(alerts)

    def episodes(self, status: str | None = None, patient_id: str | None = None, limit: int = 100) -> list[dict]:
        q: dict = {}
        if status:
            q["status"] = status
        if patient_id:
            q["patient_id"] = patient_id
        cur = self.db.episodes.find(q, {"_id": 0, "created": 0}).sort("last_ts", DESCENDING).limit(limit)
        return list(cur)

    def alerts_for(self, patient_id: str, since_ts: float) -> list[dict]:
        cur = self.db.alerts.find({"patient_id": patient_id, "ts": {"$gte": since_ts}}, {"_id": 0, "created": 0}).sort("ts", ASCENDING)
        return list(cur)

    def acknowledge(self, episode_id: str, actor: str, note: str = "") -> dict | None:
        ack = {"by": actor, "at": time.time(), "note": note}
        ep = self.db.episodes.find_one_and_update(
            {"_id": episode_id}, {"$set": {"acknowledged": ack}}, projection={"_id": 0, "created": 0}, return_document=True
        )
        if ep is None:
            return None
        self.db.audit.insert_one(
            {"ts": ack["at"], "actor": actor, "action": "acknowledge", "episode_id": episode_id,
             "patient_id": ep["patient_id"], "note": note}
        )
        return ep

    def audit_log(self, limit: int = 100) -> list[dict]:
        return list(self.db.audit.find({}, {"_id": 0}).sort("ts", DESCENDING).limit(limit))

    def counts(self) -> dict[str, int]:
        db = self.db
        return {
            "patients": db.patients.estimated_document_count(),
            "vitals": db.vitals.count_documents({}),
            "alerts": db.alerts.estimated_document_count(),
            "episodes": db.episodes.estimated_document_count(),
            "audit": db.audit.estimated_document_count(),
        }

    def close(self) -> None:
        self.client.close()
