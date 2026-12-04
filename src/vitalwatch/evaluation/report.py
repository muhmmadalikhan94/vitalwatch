"""`vitalwatch evaluate`: replay the held-out test ward and write the results.

Outputs, in this order (so a plotting problem can never lose the numbers):

1. ``reports/evaluation.json``   - every number, machine-readable (the dashboard reads it)
2. ``reports/figure_data.json``  - just what the figures need
3. ``docs/evaluation.md``        - the same numbers as tables, for the report
4. ``docs/figures/*.png``        - rendered by :mod:`.figures` (re-runnable: `vitalwatch figures`)
"""

from __future__ import annotations

import json
import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from ..ml import RiskModel
from ..processing import ALL_DETECTORS, build_detectors
from ..processing.detectors import HybridDetector, ModelDetector
from ..simulator.physiology import ARTIFACTS
from .figures import DOCS, FIG_DATA, render
from .markdown import write_markdown
from .metrics import DetectorMetrics, score
from .replay import ReplayResult, replay
from .sweep import FrameRecorder, sweep

PRIMARY = "hybrid"


def log(msg: str) -> None:
    print(f"[evaluate] {msg}", flush=True)


def evaluate(n_patients: int, hours: float, seed: int, model_dir: Path, reports_dir: Path, figures: bool = True) -> dict:
    model = RiskModel.load(model_dir)
    names = ALL_DETECTORS if model else ["threshold", "rules", "baseline", "hybrid"]
    kw = {}
    if model:
        kw = dict(ml_threshold=model.threshold, iforest_threshold=model.iforest_threshold,
                  hybrid_veto=model.hybrid_veto, hybrid_confident=model.hybrid_confident)
    proc = FrameRecorder(build_detectors(names, **kw), model=model)
    log(f"replaying test ward: seed {seed}, {n_patients} patients x {hours} h, detectors {names}")
    res = replay(proc, n_patients, hours, seed, progress=True)
    log(f"{res.readings:,} readings in {res.wall_s:.0f}s ({proc.stats.to_dict()['mean_us_per_reading']} µs/reading, all detectors)")

    gt, arts = res.sim.ground_truth, res.sim.artifact_log
    metrics: dict[str, DetectorMetrics] = {
        n: score(n, res.alerts[n], gt, arts, res.patient_days, not_before=res.not_before) for n in names
    }
    for n, m in metrics.items():
        s = m.summary()
        log(f"{n:10s} recall={s['recall']} ppv={s['ppv']} FA/pd={s['false_alarms_per_patient_day']} "
            f"delay50={s['delay_median_s']}s p90={s['delay_p90_s']}s")

    sweeps = {}
    if model:
        log("threshold sweeps on the test ward (for the trade-off figure only - thresholds were fixed on validation)")
        sweeps["ml"] = sweep(proc.frames, res, lambda threshold: ModelDetector(threshold),
                             [{"threshold": t} for t in (0.2, 0.3, 0.5, 0.7, 0.8, 0.9, 0.95, 0.97, 0.99, 0.995, 0.999)])
        sweeps["hybrid"] = sweep(proc.frames, res, lambda veto, confident: HybridDetector(veto, confident),
                                 [{"veto": v, "confident": model.hybrid_confident}
                                  for v in (0.0, 0.05, 0.1, 0.2, 0.3, 0.5, 0.7, 0.8, 0.9, 0.95, 0.99)])

    st = proc.stats.to_dict()
    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "primary": PRIMARY,
        "cohort": {
            "seed": seed,
            "patients": n_patients,
            "hours": hours,
            "patient_days": round(res.patient_days, 2),
            "readings": res.readings,
            "events": len(gt),
            "events_by_kind": dict(Counter(e.kind for e in gt)),
            "artifacts": len(arts),
            "artifacts_by_kind": dict(Counter(a.kind for a in arts)),
        },
        "thresholds": None if model is None else model.meta.get("thresholds"),
        "detectors": [metrics[n].summary() for n in names],
        "latency": {
            "mean_us_per_reading": st["mean_us_per_reading"],
            "readings_per_s": round(1e6 / st["mean_us_per_reading"], 0) if st["mean_us_per_reading"] else None,
            "note": "offline replay, all detectors evaluated on every reading, single Python process",
        },
        "sweeps": {k: [{**p.params, **{x: p.metrics.summary()[x] for x in ("recall", "ppv", "false_alarms_per_patient_day", "delay_median_s")}}
                       for p in pts] for k, pts in sweeps.items()},
        "figures": [],
    }

    reports_dir.mkdir(parents=True, exist_ok=True)
    data = figure_data(res, metrics, sweeps, names)
    (reports_dir / FIG_DATA).write_text(json.dumps(data), encoding="utf-8")
    (reports_dir / "evaluation.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    write_markdown(out)
    log(f"wrote {reports_dir / 'evaluation.json'} and {DOCS / 'evaluation.md'}")

    if figures:
        try:
            out["figures"] = render(data)
        except (ImportError, OSError) as exc:  # e.g. a broken matplotlib install - numbers are already saved
            log(f"figures skipped ({exc}); render them later with `vitalwatch figures`")
        else:
            (reports_dir / "evaluation.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
            write_markdown(out)
            log(f"rendered {len(out['figures'])} figures into {DOCS / 'figures'}")
    return out


def _clean(v):
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else v


def figure_data(res: ReplayResult, metrics: dict[str, DetectorMetrics], sweeps: dict, names: list[str]) -> dict:
    pd = res.patient_days
    data = {
        "names": names,
        "causes": list(ARTIFACTS) + ["normal variation"],
        "detectors": {
            n: {
                "fa_pd": m.fa_per_patient_day,
                "recall": m.recall,
                "ppv": _clean(m.ppv),
                "delay50": _clean(m.delay(50)),
                "delays": m.delays,
                "false_by_cause_pd": {k: v / pd for k, v in m.false_by_cause.items()},
            }
            for n, m in metrics.items()
        },
        "sweeps": {k: [{"fa_pd": p.metrics.fa_per_patient_day, "recall": p.metrics.recall} for p in pts]
                   for k, pts in sweeps.items()},
        "timeline": _timeline(res),
    }
    return data


def _timeline(res: ReplayResult) -> dict | None:
    """One patient around one event: vitals, artefacts and every alert each detector raised."""
    gt = res.sim.ground_truth
    if not gt:
        return None
    art_count = Counter(a.patient_id for a in res.sim.artifact_log)
    ev = sorted(gt, key=lambda e: (e.kind not in ("sepsis", "hypoxaemia"), -art_count[e.patient_id]))[0]
    pid = ev.patient_id
    t0 = max(res.sim.t0, ev.onset - 3600)
    t1 = min(res.sim.t, ev.end + 1800)
    frames = [f for f in res.processor.frames if f.reading.patient_id == pid and t0 <= f.reading.ts <= t1]
    if not frames:
        return None
    m = lambda ts: round((ts - ev.onset) / 60, 3)  # noqa: E731
    return {
        "pid": pid,
        "kind": ev.kind,
        "event_end_min": m(ev.end),
        "t": [m(f.reading.ts) for f in frames],
        **{k: [getattr(f.reading, k) for f in frames] for k in ("hr", "spo2", "rr", "sbp", "temp")},
        "artifacts": [[m(a.start), m(a.end), a.kind] for a in res.sim.artifact_log
                      if a.patient_id == pid and a.end >= t0 and a.start <= t1],
        "alerts": {n: [m(a.ts) for a in res.alerts[n] if a.patient_id == pid and a.status == "raised" and t0 <= a.ts <= t1]
                   for n in res.alerts},
    }
