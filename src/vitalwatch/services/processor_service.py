"""Stream processor service: ``vitals.raw`` -> ``vitals.alerts`` + ``vitals.enriched``.

Loop: poll a micro-batch, validate (bad messages go to ``vitals.dlq``),
process the batch, publish alerts and enriched readings, *then* commit the
consumer offsets (at-least-once).

The primary detector's alerts are published. The naive threshold detector
runs alongside in *shadow mode*: its alarms are never published, only
counted, so the dashboard can show how many alarms the ward was spared.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from ..config import Settings
from ..ml import RiskModel
from ..processing import StreamProcessor, build_detectors, enriched_message
from ..schemas import InvalidMessage, VitalReading
from ..streaming import Bus

log = logging.getLogger("vitalwatch.processor")

MODEL_DETECTORS = {"ml", "iforest"}


def make_processor(primary: str, model_dir: Path, shadow: tuple[str, ...] = ("threshold",)) -> StreamProcessor:
    model = RiskModel.load(model_dir)
    if model is None and primary in MODEL_DETECTORS:
        raise RuntimeError(f"detector {primary!r} needs a trained model in {model_dir}")
    if model is None and primary == "hybrid":
        log.warning("no model found: hybrid detector falls back to windowed rules only")
    names = [primary] + [s for s in shadow if s != primary]
    kw = {}
    if model is not None:
        kw = dict(
            ml_threshold=model.threshold,
            iforest_threshold=model.iforest_threshold,
            hybrid_veto=model.hybrid_veto,
            hybrid_confident=model.hybrid_confident,
        )
    return StreamProcessor(build_detectors(names, **kw), model=model)


def run_processor(
    bus: Bus,
    settings: Settings,
    primary: str = "hybrid",
    model_dir: Path | None = None,
    stop: threading.Event | None = None,
    group_id: str = "vitalwatch-processor",
    from_beginning: bool = False,
) -> StreamProcessor:
    stop = stop or threading.Event()
    proc = make_processor(primary, model_dir or settings.model_dir)
    consumer = bus.consumer([settings.topic_raw], group_id, from_beginning=from_beginning)
    prod = bus.producer()
    log.info("processor up: primary=%s detectors=%s model=%s", primary,
             [d.name for d in proc.detectors], "yes" if proc.model else "no")

    published = dlq = naive = 0
    last_log = time.monotonic()
    try:
        while not stop.is_set():
            msgs = consumer.poll(max_messages=1000, timeout=0.5)
            if not msgs:
                continue
            readings: list[VitalReading] = []
            for m in msgs:
                try:
                    if m.error or m.value is None:
                        raise InvalidMessage(m.error or "empty message")
                    readings.append(VitalReading.from_dict(m.value))
                except (InvalidMessage, TypeError, ValueError) as exc:
                    dlq += 1
                    prod.send(
                        settings.topic_dlq,
                        {
                            "error": str(exc),
                            "source_topic": m.topic,
                            "partition": m.partition,
                            "offset": m.offset,
                            "payload": m.value if m.value is not None else m.raw,
                            "at": time.time(),
                        },
                        key=m.key,
                    )
            for res in proc.process_batch(readings):
                pid = res.ctx.reading.patient_id
                for a in res.alerts.get(primary, []):
                    prod.send(settings.topic_alerts, a.to_dict(), key=pid)
                    published += 1
                shadow = res.alerts.get("threshold") if primary != "threshold" else None
                naive_alarm = bool(shadow) and any(a.status == "raised" for a in shadow)
                naive += naive_alarm
                active = sorted(proc.managers[primary].active(pid))
                prod.send(settings.topic_enriched, enriched_message(res.ctx, naive_alarm, active), key=pid)
            prod.flush(0)
            consumer.commit()

            if time.monotonic() - last_log > 30:
                log.info("stats %s alerts_published=%d shadow_naive_alarms=%d dlq=%d",
                         proc.stats.to_dict(), published, naive, dlq)
                last_log = time.monotonic()
    finally:
        prod.flush()
        consumer.close()
    return proc
