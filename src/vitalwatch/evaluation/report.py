"""`vitalwatch evaluate`: replay the held-out test ward and write the results.

Outputs
-------
* ``reports/evaluation.json``   - every number, machine-readable (the dashboard reads it)
* ``docs/evaluation.md``        - the same as tables, for the report
* ``docs/figures/*.png``        - comparison, delay, trade-off, false-alarm causes, timeline
"""

from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from ..config import ROOT
from ..ml import RiskModel
from ..processing import ALL_DETECTORS, build_detectors
from ..processing.detectors import HybridDetector, ModelDetector
from ..simulator.physiology import ARTIFACTS
from .metrics import DetectorMetrics, score
from .replay import replay
from .sweep import FrameRecorder, sweep

PRIMARY = "hybrid"
DOCS = ROOT / "docs"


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
                             [{"threshold": t} for t in (0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.98)])
        sweeps["hybrid"] = sweep(proc.frames, res, lambda veto, confident: HybridDetector(veto, confident),
                                 [{"veto": v, "confident": model.hybrid_confident} for v in (0.0, 0.02, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7)])

    st = proc.stats.to_dict()
    artifact_counts = Counter(a.kind for a in arts)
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
            "artifacts_by_kind": dict(artifact_counts),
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

    if figures:
        out["figures"] = make_figures(res, metrics, sweeps, names)
    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "evaluation.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    write_markdown(out, metrics)
    log(f"wrote {reports_dir / 'evaluation.json'} and {DOCS / 'evaluation.md'}")
    return out


# --------------------------------------------------------------------------- figures

PALETTE = {
    "threshold": "#c0392b",
    "rules": "#e67e22",
    "baseline": "#8e44ad",
    "iforest": "#7f8c8d",
    "ml": "#2980b9",
    "hybrid": "#27ae60",
}


def make_figures(res, metrics: dict[str, DetectorMetrics], sweeps: dict, names: list[str]) -> list[dict]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({
        "figure.dpi": 130, "savefig.dpi": 130, "font.size": 9.5, "axes.spines.top": False, "axes.spines.right": False,
        "axes.grid": True, "grid.alpha": 0.25, "axes.titleweight": "bold", "axes.titlesize": 10.5,
    })
    fig_dir = DOCS / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)
    made = []

    def save(fig, name, caption):
        fig.tight_layout()
        fig.savefig(fig_dir / name, facecolor="white")
        plt.close(fig)
        made.append({"file": name, "caption": caption})

    # 1. comparison --------------------------------------------------------------
    fig, axes = plt.subplots(1, 3, figsize=(11, 3.3))
    y = np.arange(len(names))
    colors = [PALETTE[n] for n in names]
    fa = [metrics[n].fa_per_patient_day for n in names]
    axes[0].barh(y, fa, color=colors)
    axes[0].set_xscale("log")
    axes[0].set_yticks(y, names)
    axes[0].invert_yaxis()
    axes[0].set_title("False alarms per patient-day (log)")
    for i, v in enumerate(fa):
        axes[0].text(v * 1.08, i, f"{v:.2f}" if v < 10 else f"{v:.0f}", va="center", fontsize=8.5)
    rec = [100 * metrics[n].recall for n in names]
    ppv = [100 * (metrics[n].ppv if metrics[n].ppv == metrics[n].ppv else 0) for n in names]
    axes[1].barh(y - 0.2, rec, 0.4, color=colors, label="recall")
    axes[1].barh(y + 0.2, ppv, 0.4, color=colors, alpha=0.45, label="PPV")
    axes[1].set_yticks(y, names)
    axes[1].invert_yaxis()
    axes[1].set_xlim(0, 105)
    axes[1].set_title("Event recall (solid) and alert PPV (light), %")
    delays = [metrics[n].delay(50) / 60 for n in names]
    axes[2].barh(y, delays, color=colors)
    axes[2].set_yticks(y, names)
    axes[2].invert_yaxis()
    axes[2].set_title("Median detection delay (min)")
    for i, v in enumerate(delays):
        axes[2].text(v + 0.1, i, f"{v:.1f}", va="center", fontsize=8.5)
    save(fig, "detector_comparison.png", "Detector comparison on the held-out test ward")

    # 2. delay distributions ----------------------------------------------------------
    fig, ax = plt.subplots(figsize=(7.5, 3.4))
    data = [np.asarray(metrics[n].delays) / 60 for n in names]
    bp = ax.boxplot(data, vert=False, tick_labels=names, patch_artist=True, showfliers=True,
                    flierprops={"markersize": 3, "alpha": 0.5}, medianprops={"color": "black"})
    for patch, c in zip(bp["boxes"], colors):
        patch.set_facecolor(c)
        patch.set_alpha(0.55)
    ax.invert_yaxis()
    ax.set_xlabel("minutes from physiological onset to first alert")
    ax.set_title("Detection delay per detected event")
    save(fig, "detection_delay.png", "Distribution of detection delay (detected events only)")

    # 3. trade-off ----------------------------------------------------------------
    if sweeps:
        fig, ax = plt.subplots(figsize=(7.2, 4.2))
        for key, label, c in (("ml", "ml: threshold sweep", PALETTE["ml"]), ("hybrid", "hybrid: veto sweep", PALETTE["hybrid"])):
            pts = sweeps.get(key, [])
            xs = [max(p.metrics.fa_per_patient_day, 0.01) for p in pts]
            ys = [100 * p.metrics.recall for p in pts]
            ax.plot(xs, ys, "-o", color=c, ms=3.5, lw=1.4, label=label, alpha=0.9)
        for n in names:
            m = metrics[n]
            ax.scatter(max(m.fa_per_patient_day, 0.01), 100 * m.recall, s=70, color=PALETTE[n], edgecolor="black", zorder=5)
            ax.annotate(n, (max(m.fa_per_patient_day, 0.01), 100 * m.recall), textcoords="offset points", xytext=(6, -10), fontsize=8.5)
        ax.set_xscale("log")
        ax.set_xlabel("false alarms per patient-day (log)")
        ax.set_ylabel("events detected (%)")
        ax.set_title("Sensitivity vs. alarm burden (up and left is better)")
        ax.legend(loc="lower right", fontsize=8.5)
        save(fig, "tradeoff.png", "Recall vs. false-alarm trade-off; large dots are the deployed operating points")

    # 4. false alarm causes -------------------------------------------------------------
    causes = list(ARTIFACTS) + ["normal variation"]
    fig, ax = plt.subplots(figsize=(8, 3.4))
    left = np.zeros(len(names))
    cmap = plt.get_cmap("tab10")
    for i, c in enumerate(causes):
        vals = np.array([metrics[n].false_by_cause.get(c, 0) / metrics[n].patient_days for n in names])
        if not vals.any():
            continue
        ax.barh(y, vals, left=left, color=cmap(i), label=c.replace("_", " "))
        left += vals
    ax.set_xscale("symlog", linthresh=1)
    ax.set_yticks(y, names)
    ax.invert_yaxis()
    ax.set_xlabel("false alarms per patient-day (symlog)")
    ax.set_title("What caused the false alarms")
    ax.legend(fontsize=7.5, ncol=2, loc="lower right")
    save(fig, "false_alarm_causes.png", "False alarms broken down by the artefact that caused them")

    # 5. timeline ----------------------------------------------------------------------
    tl = _timeline(res, plt)
    if tl:
        made.append(tl)
    return made


def _timeline(res, plt) -> dict | None:
    """One patient, a few hours: what the nurse would have heard with each detector."""
    gt = res.sim.ground_truth
    if not gt:
        return None
    # pick a slow event (sepsis/pyrexia if any) on a patient that also has artefacts
    by_patient_art = Counter(a.patient_id for a in res.sim.artifact_log)
    pref = sorted(gt, key=lambda e: (e.kind not in ("sepsis", "hypoxaemia"), -by_patient_art[e.patient_id]))
    ev = pref[0]
    pid = ev.patient_id
    t0 = max(res.sim.t0, ev.onset - 3600)
    t1 = min(res.sim.t, ev.end + 1800)
    frames = [f for f in res.processor.frames if f.reading.patient_id == pid and t0 <= f.reading.ts <= t1]
    if not frames:
        return None
    ts = np.array([(f.reading.ts - ev.onset) / 60 for f in frames])
    fig, axes = plt.subplots(5, 1, figsize=(10, 7.2), sharex=True, gridspec_kw={"height_ratios": [3, 3, 3, 3, 2.2]})
    series = [("hr", "HR (bpm)", "#27ae60"), ("spo2", "SpO2 (%)", "#2980b9"), ("sbp", "SBP (mmHg)", "#c0392b"), ("temp", "Temp (°C)", "#e67e22")]
    for ax, (k, label, c) in zip(axes, series):
        vals = np.array([getattr(f.reading, k) if getattr(f.reading, k) is not None else np.nan for f in frames])
        ax.plot(ts, vals, color=c, lw=0.9)
        ax.set_ylabel(label, fontsize=8.5)
    for ax in axes[:4]:
        ax.axvspan(0, (ev.end - ev.onset) / 60, color="#27ae60", alpha=0.08)
        for a in res.sim.artifact_log:
            if a.patient_id == pid and a.end >= t0 and a.start <= t1:
                ax.axvspan((a.start - ev.onset) / 60, (max(a.end, a.start + 5) - ev.onset) / 60, color="grey", alpha=0.25, lw=0)
    ax = axes[4]
    rows = ["threshold", "rules", "ml", "hybrid"]
    for i, n in enumerate(rows):
        if n not in res.alerts:
            continue
        xs = [(a.ts - ev.onset) / 60 for a in res.alerts[n] if a.patient_id == pid and a.status == "raised" and t0 <= a.ts <= t1]
        ax.scatter(xs, [i] * len(xs), marker="|", s=160, color=PALETTE[n], lw=2)
        ax.text(ts[-1] + 1, i, f"{len(xs)}", va="center", fontsize=8.5)
    ax.set_yticks(range(len(rows)), rows)
    ax.set_ylim(-0.6, len(rows) - 0.4)
    ax.invert_yaxis()
    ax.set_xlabel(f"minutes relative to onset of {ev.kind.replace('_', ' ')} (green band = event, grey = artefacts)")
    axes[0].set_title(f"Patient {pid}: alerts raised by each detector")
    fig.tight_layout()
    name = "timeline.png"
    fig.savefig(DOCS / "figures" / name, facecolor="white")
    plt.close(fig)
    return {"file": name, "caption": f"One patient's {ev.kind.replace('_', ' ')}: vitals, artefacts (grey) and every alert raised"}


# -------------------------------------------------------------------------- markdown


def write_markdown(out: dict, metrics: dict[str, DetectorMetrics]) -> None:
    c = out["cohort"]
    lines = [
        "# Evaluation results",
        "",
        f"*Generated by `vitalwatch evaluate` on {out['generated_at']}. Do not edit by hand - re-run the command.*",
        "",
        f"Held-out test ward: **{c['patients']} patients x {c['hours']:g} h** (simulator seed {c['seed']}, never used for "
        f"training or threshold selection), {c['patient_days']} patient-days after a 10 min burn-in, "
        f"**{c['readings']:,} readings**, **{c['events']} clinical events** and **{c['artifacts']:,} artefacts / "
        "non-actionable episodes**.",
        "",
        "## Headline comparison",
        "",
        "| Detector | Recall | Missed | Alerts | PPV | False alarms / patient-day | Median delay | p90 delay |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for d in out["detectors"]:
        bold = "**" if d["detector"] == out["primary"] else ""
        lines.append(
            f"| {bold}{d['detector']}{bold} | {100 * d['recall']:.1f}% | {d['missed']} | {d['alarms']} | "
            f"{100 * (d['ppv'] or 0):.1f}% | {d['false_alarms_per_patient_day']:.2f} | "
            f"{(d['delay_median_s'] or 0) / 60:.1f} min | {(d['delay_p90_s'] or 0) / 60:.1f} min |"
        )
    by = {d["detector"]: d for d in out["detectors"]}
    if "threshold" in by and out["primary"] in by:
        b, p = by["threshold"], by[out["primary"]]
        red = 100 * (1 - p["false_alarms_per_patient_day"] / b["false_alarms_per_patient_day"])
        lines += ["", f"The deployed **{out['primary']}** detector cuts false alarms by **{red:.1f}%** compared with "
                      f"bedside thresholds ({b['false_alarms_per_patient_day']:.1f} -> {p['false_alarms_per_patient_day']:.2f} "
                      f"per patient-day) while detecting {100 * p['recall']:.1f}% of events."]

    lines += ["", "## Recall and median delay by event type", ""]
    kinds = sorted({k for d in out["detectors"] for k in d["per_kind"]})
    head = "| Event | n | " + " | ".join(d["detector"] for d in out["detectors"]) + " |"
    lines += [head, "|---|---:|" + "---:|" * len(out["detectors"])]
    for k in kinds:
        n = out["detectors"][0]["per_kind"].get(k, {}).get("events", 0)
        cells = []
        for d in out["detectors"]:
            pk = d["per_kind"].get(k)
            if not pk:
                cells.append("-")
                continue
            delay = f"{pk['median_delay_s'] / 60:.1f}m" if pk["median_delay_s"] is not None else "-"
            cells.append(f"{pk['detected']}/{pk['events']} · {delay}")
        lines.append(f"| {k.replace('_', ' ')} | {n} | " + " | ".join(cells) + " |")

    lines += ["", "## False alarms by cause (per patient-day)", ""]
    causes = list(ARTIFACTS) + ["normal variation"]
    lines += ["| Detector | " + " | ".join(c.replace("_", " ") for c in causes) + " |",
              "|---|" + "---:|" * len(causes)]
    for d in out["detectors"]:
        pd = c["patient_days"]
        lines.append(f"| {d['detector']} | " + " | ".join(f"{d['false_by_cause'].get(x, 0) / pd:.2f}" for x in causes) + " |")

    primary = by.get(out["primary"])
    if primary and primary["false_by_category"]:
        lines += ["", f"## What the {out['primary']} detector's false alarms were", "",
                  "| Alert category | False alarms | per patient-day |", "|---|---:|---:|"]
        for cat, n in sorted(primary["false_by_category"].items(), key=lambda kv: -kv[1]):
            lines.append(f"| {cat.replace('_', ' ')} | {n} | {n / c['patient_days']:.2f} |")

    lat = out["latency"]
    lines += ["", "## Processing cost", "",
              f"Offline replay evaluates **all {len(out['detectors'])} detectors** on every reading: "
              f"**{lat['mean_us_per_reading']:.0f} µs per reading**, i.e. ~{lat['readings_per_s']:,.0f} readings/s on one core "
              f"- enough for ~{lat['readings_per_s'] * 5:,.0f} beds at one reading every 5 s. Live end-to-end latency "
              "is measured separately with `vitalwatch bench` (see the report)."]

    if out["figures"]:
        lines += ["", "## Figures", ""]
        for f in out["figures"]:
            lines += [f"![{f['caption']}](figures/{f['file']})", "", f"*{f['caption']}*", ""]
    if out["thresholds"]:
        t = out["thresholds"]
        lines += ["## Operating points (chosen on the validation ward)", "",
                  f"* ml threshold: {t['ml']}", f"* iforest threshold: {t['iforest']}",
                  f"* hybrid: rules kept when model risk >= {t['hybrid_veto']}; model-only early warning at >= {t['hybrid_confident']}", ""]
    DOCS.mkdir(parents=True, exist_ok=True)
    (DOCS / "evaluation.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
