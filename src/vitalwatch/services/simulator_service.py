"""Bedside gateway: publishes simulated monitor readings to ``vitals.raw``.

Plays the role of the device-integration gateway in a hospital: it knows
the real MRN (inside the simulator), pseudonymises it, and stamps each
reading with ``ingest_ts`` - the wall-clock moment the reading entered the
pipeline, which is what end-to-end latency is measured from.
"""

from __future__ import annotations

import logging
import threading
import time

from ..config import Settings
from ..simulator import WardSimulator
from ..streaming import Bus

log = logging.getLogger("vitalwatch.simulator")


def run_simulator(
    bus: Bus,
    settings: Settings,
    n_patients: int = 24,
    speed: float = 1.0,
    interval: float = 5.0,
    seed: int = 42,
    event_rate: float = 0.15,
    stop: threading.Event | None = None,
    max_steps: int | None = None,
) -> None:
    stop = stop or threading.Event()
    sim = WardSimulator(
        n_patients=n_patients,
        seed=seed,
        start_ts=time.time(),
        interval=interval,
        ward=settings.ward,
        event_rate=event_rate,
    )
    prod = bus.producer()
    for p in sim.patients():
        prod.send(settings.topic_patients, p, key=p["patient_id"])
    prod.flush()
    log.info("simulating %d patients, 1 reading / %.1fs sim-time, speed x%.1f", n_patients, interval, speed)

    period = interval / max(speed, 1e-6)
    next_tick = time.monotonic()
    steps = 0
    last_log = time.monotonic()
    while not stop.is_set():
        batch = sim.step()
        for r in batch:
            r.ingest_ts = time.time()
            prod.send(settings.topic_raw, r.to_dict(), key=r.patient_id)
        steps += 1
        if max_steps is not None and steps >= max_steps:
            break
        if time.monotonic() - last_log > 30:
            active = sum(1 for e in sim.events if e is not None)
            log.info("step %d: %d readings sent, %d patients in an event, %d events so far",
                     steps, steps * n_patients, active, len(sim.ground_truth))
            last_log = time.monotonic()
            # re-announce patients occasionally so late joiners (in-memory bus) see them
            for p in sim.patients():
                prod.send(settings.topic_patients, p, key=p["patient_id"])
        next_tick += period
        delay = next_tick - time.monotonic()
        if delay > 0:
            stop.wait(delay)
        else:
            next_tick = time.monotonic()  # we're behind; don't try to catch up in a burst
    prod.flush()
