"""Storage sink: ``vitals.raw`` + ``vitals.alerts`` + ``ward.patients`` -> NoSQL.

Runs in its own consumer group, so storage never slows down alerting: if
MongoDB is slow or down, the sink falls behind and catches up from Kafka
later, while the processor keeps raising alerts in real time.

Writes are batched (up to ``batch_size`` messages or ``max_wait`` seconds),
and offsets are committed only after the batch is stored. Alert writes are
idempotent upserts keyed by ``alert_id``, so a replay after a crash cannot
duplicate them.
"""

from __future__ import annotations

import logging
import threading
import time

from ..config import Settings
from ..schemas import InvalidMessage, VitalReading
from ..storage import Repository
from ..streaming import Bus

log = logging.getLogger("vitalwatch.sink")


def run_sink(
    bus: Bus,
    settings: Settings,
    repo: Repository,
    stop: threading.Event | None = None,
    group_id: str = "vitalwatch-sink",
    batch_size: int = 2000,
    max_wait: float = 1.0,
    from_beginning: bool = True,
) -> None:
    stop = stop or threading.Event()
    repo.init()
    topics = [settings.topic_raw, settings.topic_alerts, settings.topic_patients]
    consumer = bus.consumer(topics, group_id, from_beginning=from_beginning)
    log.info("sink up: %s -> %s", topics, type(repo).__name__)

    vitals: list[dict] = []
    alerts: list[dict] = []
    patients: list[dict] = []
    first_at = None
    stored_v = stored_a = 0
    last_log = time.monotonic()

    def flush() -> None:
        nonlocal vitals, alerts, patients, first_at, stored_v, stored_a
        if patients:
            repo.upsert_patients(patients)
        if vitals:
            stored_v += repo.insert_vitals(vitals)
        if alerts:
            stored_a += repo.upsert_alerts(alerts)
        consumer.commit()
        vitals, alerts, patients, first_at = [], [], [], None

    try:
        while not stop.is_set():
            for m in consumer.poll(max_messages=batch_size, timeout=0.25):
                if m.value is None:
                    continue  # malformed payloads are the processor's problem (DLQ)
                if m.topic == settings.topic_raw:
                    try:
                        vitals.append(VitalReading.from_dict(m.value).to_dict())
                    except (InvalidMessage, TypeError, ValueError):
                        pass  # never store what we could not validate
                elif m.topic == settings.topic_alerts:
                    alerts.append(m.value)
                elif m.topic == settings.topic_patients:
                    patients.append(m.value)
                if first_at is None:
                    first_at = time.monotonic()
            pending = len(vitals) + len(alerts) + len(patients)
            if pending and (pending >= batch_size or time.monotonic() - first_at >= max_wait):
                try:
                    flush()
                except Exception:  # keep consuming; the uncommitted batch is replayed on restart
                    log.exception("storage write failed, retrying in 2s")
                    stop.wait(2.0)
            if time.monotonic() - last_log > 30:
                log.info("stored vitals=%d alerts=%d", stored_v, stored_a)
                last_log = time.monotonic()
    finally:
        if vitals or alerts or patients:
            flush()
        consumer.close()
