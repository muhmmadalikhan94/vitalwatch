"""Replay recorded vitals from a CSV file into ``vitals.raw``.

This is how public datasets get into the pipeline: export a recording
(e.g. from VitalDB or a PhysioNet waveform database's numerics) to CSV with
one row per reading and stream it exactly as a live gateway would - same
pseudonymisation, same topic, same timestamps, optionally sped up.

Expected columns (names configurable with ``--map src=dst``)::

    patient,time,hr,spo2,rr,sbp,dbp,temp

``patient`` is the source identifier (it is pseudonymised before publishing),
``time`` is either epoch seconds or an ISO-8601 timestamp. Blank cells mean
"not measured". Rows are replayed in time order across all patients.
"""

from __future__ import annotations

import csv
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

from ..config import Settings
from ..privacy import pseudonymise
from ..schemas import VITALS, InvalidMessage, VitalReading
from ..streaming import Bus

log = logging.getLogger("vitalwatch.replay")

DEFAULT_COLUMNS = {"patient": "patient", "time": "time", **{v: v for v in VITALS}}


def _parse_time(value: str) -> float:
    try:
        return float(value)
    except ValueError:
        value = value.strip()
        if value.endswith("Z"):  # fromisoformat only accepts "Z" from Python 3.11
            value = value[:-1] + "+00:00"
        return datetime.fromisoformat(value).timestamp()


def _num(value: str | None) -> float | None:
    if value is None or value.strip() in ("", "NA", "NaN", "nan", "null"):
        return None
    return float(value)


def load_csv(path: Path, columns: dict[str, str] | None = None) -> list[dict]:
    cols = {**DEFAULT_COLUMNS, **(columns or {})}
    rows = []
    with open(path, newline="", encoding="utf-8") as fh:
        for raw in csv.DictReader(fh):
            row = {"patient": raw[cols["patient"]], "ts": _parse_time(raw[cols["time"]])}
            for v in VITALS:
                row[v] = _num(raw.get(cols[v]))
            rows.append(row)
    rows.sort(key=lambda r: r["ts"])
    return rows


def run_replay(
    bus: Bus,
    settings: Settings,
    path: Path,
    speed: float = 1.0,
    columns: dict[str, str] | None = None,
    stop: threading.Event | None = None,
    shift_to_now: bool = True,
) -> int:
    stop = stop or threading.Event()
    rows = load_csv(path, columns)
    if not rows:
        log.warning("%s is empty", path)
        return 0
    prod = bus.producer()
    beds: dict[str, str] = {}
    seq = 0
    first = rows[0]["ts"]
    offset = (time.time() - first) if shift_to_now else 0.0
    wall0 = time.monotonic()
    sent = skipped = 0
    for row in rows:
        if stop.is_set():
            break
        pid = pseudonymise(row["patient"])
        if pid not in beds:
            beds[pid] = f"R{len(beds) + 1:02d}"
            prod.send(settings.topic_patients, {"patient_id": pid, "bed": beds[pid], "ward": settings.ward,
                                                "condition": "recorded"}, key=pid)
        due = (row["ts"] - first) / max(speed, 1e-9)
        delay = due - (time.monotonic() - wall0)
        if delay > 0:
            stop.wait(delay)
        seq += 1
        try:
            reading = VitalReading.from_dict({
                "patient_id": pid, "ts": row["ts"] + offset, "ward": settings.ward, "bed": beds[pid], "seq": seq,
                **{v: row[v] for v in VITALS},
            })
        except InvalidMessage as exc:
            skipped += 1
            log.debug("skipping row: %s", exc)
            continue
        reading.ingest_ts = time.time()
        prod.send(settings.topic_raw, reading.to_dict(), key=pid)
        sent += 1
    prod.flush()
    log.info("replayed %d readings for %d patients from %s (%d invalid rows skipped)", sent, len(beds), path, skipped)
    return sent
