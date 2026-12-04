"""Deterministic offline replay: simulator -> processor, no network involved.

Used both to build the training set and to evaluate detectors. One pass
through the stream drives *all* detectors at once (each with its own alert
state machine), so they see exactly the same data.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from ..processing import StreamProcessor
from ..schemas import Alert
from ..simulator import WardSimulator

LABEL_INTENSITY = 0.2  # an event counts as "in progress" once it is 20 % developed
BURN_IN = 600.0  # seconds ignored at the start while windows/baselines fill


@dataclass
class ReplayResult:
    sim: WardSimulator
    processor: StreamProcessor
    alerts: dict[str, list[Alert]]
    hours: float
    wall_s: float
    readings: int
    X: np.ndarray | None = None
    y: np.ndarray | None = None
    artifact: np.ndarray | None = None
    patient: np.ndarray | None = None
    ts: np.ndarray | None = None
    extra: dict = field(default_factory=dict)

    @property
    def patient_days(self) -> float:
        return self.sim.n * max(self.hours * 3600 - BURN_IN, 0) / 86400.0

    @property
    def not_before(self) -> float:
        return self.sim.t0 + BURN_IN


def replay(
    processor: StreamProcessor,
    n_patients: int,
    hours: float,
    seed: int,
    interval: float = 5.0,
    event_rate: float = 0.15,
    artifact_scale: float = 1.0,
    collect: bool = False,
    progress: bool = False,
) -> ReplayResult:
    sim = WardSimulator(
        n_patients=n_patients,
        seed=seed,
        start_ts=1_700_000_000.0 + seed * 1_000_000,
        interval=interval,
        event_rate=event_rate,
        artifact_scale=artifact_scale,
        horizon_s=hours * 3600,
    )
    index = {p.patient_id: i for i, p in enumerate(sim.profiles)}
    alerts: dict[str, list[Alert]] = {d.name: [] for d in processor.detectors}
    Xs, ys, arts, pats, tss = [], [], [], [], []
    steps = int(hours * 3600 // interval)
    t0 = time.perf_counter()
    n = 0
    for step in range(steps):
        batch = sim.step()
        results = processor.process_batch(batch)
        n += len(results)
        for res in results:
            for name, al in res.alerts.items():
                if al:
                    alerts[name].extend(al)
        if collect:
            for res in results:
                i = index[res.ctx.reading.patient_id]
                Xs.append(res.ctx.features.astype(np.float32))
                ys.append(sim.intensity[i] >= LABEL_INTENSITY)
                arts.append(sim.in_artifact[i])
                pats.append(i)
                tss.append(res.ctx.reading.ts)
        if progress and step % max(steps // 20, 1) == 0:
            print(f"  {100 * step / steps:5.1f}%  {n:,} readings", flush=True)
    wall = time.perf_counter() - t0
    out = ReplayResult(sim, processor, alerts, hours, wall, n)
    if collect:
        out.X = np.vstack(Xs)
        out.y = np.asarray(ys, dtype=np.int8)
        out.artifact = np.asarray(arts, dtype=bool)
        out.patient = np.asarray(pats, dtype=np.int32)
        out.ts = np.asarray(tss)
    return out
