"""Evaluation figures, rendered from ``reports/figure_data.json``.

Kept separate from the (slow) replay so figures can be re-rendered in a second
without re-running the evaluation - and with any Python that has matplotlib::

    vitalwatch figures            # or: python -m vitalwatch.evaluation.figures

Only numpy, matplotlib and the standard library are needed here.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

from ..config import ROOT

DOCS = ROOT / "docs"
REPORTS = ROOT / "reports"
FIG_DATA = "figure_data.json"

INK = "#2f2b6b"
PALETTE = {  # the same colours as the dashboard: pink = bedside limits, violet = what is deployed
    "threshold": "#f5809b",
    "rules": "#ef9a2d",
    "baseline": "#41aeea",
    "iforest": "#a3a0c2",
    "ml": "#2f9e8f",
    "hybrid": "#6f5fe8",
}


def render(data: dict, fig_dir: Path = DOCS / "figures") -> list[dict]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({
        "figure.dpi": 130, "savefig.dpi": 130, "font.size": 9.5, "axes.spines.top": False, "axes.spines.right": False,
        "axes.grid": True, "grid.alpha": 0.25, "axes.titleweight": "bold", "axes.titlesize": 10.5,
        "text.color": INK, "axes.labelcolor": INK, "axes.edgecolor": "#a3a0c2", "xtick.color": INK, "ytick.color": INK,
    })
    fig_dir.mkdir(parents=True, exist_ok=True)
    names = data["names"]
    det = data["detectors"]
    colors = [PALETTE.get(n, "#555") for n in names]
    y = np.arange(len(names))
    made: list[dict] = []

    def save(fig, name, caption):
        fig.tight_layout()
        fig.savefig(fig_dir / name, facecolor="white")
        plt.close(fig)
        made.append({"file": name, "caption": caption})

    # 1. headline comparison ----------------------------------------------------------
    fig, axes = plt.subplots(1, 3, figsize=(11, 3.3))
    fa = [max(det[n]["fa_pd"], 0.005) for n in names]
    axes[0].barh(y, fa, color=colors)
    axes[0].set_xscale("log")
    axes[0].set_title("False alarms per patient-day (log)")
    for i, n in enumerate(names):
        v = det[n]["fa_pd"]
        axes[0].text(fa[i] * 1.12, i, f"{v:.2f}" if v < 10 else f"{v:.0f}", va="center", fontsize=8.5)
    rec = [100 * det[n]["recall"] for n in names]
    ppv = [100 * (det[n]["ppv"] or 0) for n in names]
    axes[1].barh(y - 0.2, rec, 0.4, color=colors)
    axes[1].barh(y + 0.2, ppv, 0.4, color=colors, alpha=0.4)
    axes[1].set_xlim(0, 108)
    axes[1].set_title("Event recall (solid) and alert PPV (light), %")
    for i in range(len(names)):
        axes[1].text(rec[i] + 1, i - 0.2, f"{rec[i]:.1f}", va="center", fontsize=7.5)
        axes[1].text(ppv[i] + 1, i + 0.2, f"{ppv[i]:.0f}", va="center", fontsize=7.5, alpha=0.8)
    delays = [(det[n]["delay50"] or 0) / 60 for n in names]
    axes[2].barh(y, delays, color=colors)
    axes[2].set_title("Median detection delay (min)")
    for i, v in enumerate(delays):
        axes[2].text(v + 0.08, i, f"{v:.1f}", va="center", fontsize=8.5)
    for ax in axes:
        ax.set_yticks(y, names)
        ax.invert_yaxis()
    save(fig, "detector_comparison.png", "Detector comparison on the held-out test ward")

    # 2. delay distribution ------------------------------------------------------------
    fig, ax = plt.subplots(figsize=(7.5, 3.4))
    series = [np.asarray(det[n]["delays"], dtype=float) / 60 for n in names]
    box_kw = dict(tick_labels=names, patch_artist=True, flierprops={"markersize": 3, "alpha": 0.5},
                  medianprops={"color": INK})
    data_ = [s if len(s) else [np.nan] for s in series]
    try:
        bp = ax.boxplot(data_, orientation="horizontal", **box_kw)  # matplotlib >= 3.10
    except TypeError:
        bp = ax.boxplot(data_, vert=False, **box_kw)
    for patch, c in zip(bp["boxes"], colors, strict=False):
        patch.set_facecolor(c)
        patch.set_alpha(0.55)
    ax.invert_yaxis()
    ax.set_xlabel("minutes from physiological onset to first alert")
    ax.set_title("Detection delay per detected event")
    save(fig, "detection_delay.png", "Distribution of detection delay (detected events only)")

    # 3. trade-off ---------------------------------------------------------------------
    if data.get("sweeps"):
        fig, ax = plt.subplots(figsize=(7.2, 4.2))
        for key, label in (("ml", "ml: threshold sweep"), ("hybrid", "hybrid: veto sweep")):
            pts = data["sweeps"].get(key) or []
            ax.plot([max(p["fa_pd"], 0.01) for p in pts], [100 * p["recall"] for p in pts], "-o",
                    color=PALETTE[key], ms=3.5, lw=1.4, label=label, alpha=0.9)
        pts = {n: (max(det[n]["fa_pd"], 0.01), 100 * det[n]["recall"]) for n in names}
        for n, (x, r) in pts.items():
            ax.scatter(x, r, s=70, color=PALETTE.get(n, "#555"), edgecolor=INK, zorder=5)
            # if another point sits close by and to the right, put this label on the left
            crowded = any(m != n and abs(np.log10(px) - np.log10(x)) < 0.35 and abs(pr - r) < 0.4 and px > x
                          for m, (px, pr) in pts.items())
            ax.annotate(n, (x, r), textcoords="offset points", xytext=(-8, -12) if crowded else (6, -11),
                        ha="right" if crowded else "left", fontsize=8.5)
        ax.set_xscale("log")
        ax.set_xlabel("false alarms per patient-day (log; 0 drawn at 0.01)")
        ax.set_ylabel("events detected (%)")
        ax.set_title("Sensitivity vs. alarm burden (up and left is better)")
        ax.legend(loc="lower right", fontsize=8.5)
        save(fig, "tradeoff.png", "Recall vs. false-alarm trade-off; large dots are the deployed operating points")

    # 4. false-alarm causes ---------------------------------------------------------------
    fig, ax = plt.subplots(figsize=(8.2, 3.5))
    left = np.zeros(len(names))
    cmap = plt.get_cmap("tab10")
    for i, cause in enumerate(data["causes"]):
        vals = np.array([det[n]["false_by_cause_pd"].get(cause, 0.0) for n in names])
        if not vals.any():
            continue
        ax.barh(y, vals, left=left, color=cmap(i % 10), label=cause.replace("_", " "))
        left += vals
    ax.set_xscale("symlog", linthresh=1)
    ax.set_yticks(y, names)
    ax.invert_yaxis()
    ax.set_xlabel("false alarms per patient-day (symlog)")
    ax.set_title("What caused the false alarms")
    ax.legend(fontsize=7.5, ncol=2, loc="lower right")
    save(fig, "false_alarm_causes.png", "False alarms broken down by the artefact that caused them")

    # 5. one patient's timeline -----------------------------------------------------------
    tl = data.get("timeline")
    if tl:
        t = np.asarray(tl["t"], dtype=float)
        panels = [p for p in [("hr", "HR (bpm)", INK), ("spo2", "SpO2 (%)", INK), ("rr", "RR (/min)", INK),
                              ("sbp", "SBP (mmHg)", INK), ("temp", "Temp (°C)", INK)] if p[0] in tl]
        fig, axes = plt.subplots(len(panels) + 1, 1, figsize=(10, 1.55 * len(panels) + 1.6), sharex=True,
                                 gridspec_kw={"height_ratios": [3] * len(panels) + [2.4]})
        for ax, (k, label, c) in zip(axes, panels, strict=False):  # the last axis is the alert strip
            v = np.array([np.nan if x is None else x for x in tl[k]], dtype=float)
            ax.plot(t, v, color=c, lw=0.9)
            ax.set_ylabel(label, fontsize=8.5)
            ax.axvspan(0, tl["event_end_min"], color=PALETTE["hybrid"], alpha=0.13, lw=0)
            for a0, a1, _ in tl["artifacts"]:
                ax.axvspan(a0, max(a1, a0 + 0.1), color="grey", alpha=0.28, lw=0)
        ax = axes[-1]
        rows = [n for n in ("threshold", "rules", "ml", "hybrid") if n in tl["alerts"]]
        for i, n in enumerate(rows):
            xs = tl["alerts"][n]
            ax.scatter(xs, [i] * len(xs), marker="|", s=170, color=PALETTE[n], lw=2)
            ax.text(t[-1] + 1, i, str(len(xs)), va="center", fontsize=8.5)
        ax.set_yticks(range(len(rows)), rows)
        ax.set_ylim(-0.6, len(rows) - 0.4)
        ax.invert_yaxis()
        kind = tl["kind"].replace("_", " ")
        ax.set_xlabel(f"minutes relative to onset of {kind} (violet band = event, grey = artefacts; count = alerts raised)")
        axes[0].set_title(f"Patient {tl['pid']}: every alert each detector raised")
        save(fig, "timeline.png", f"One patient's {kind}: vitals, artefacts (grey) and every alert raised")
    return made


def main(argv: list[str] | None = None) -> None:
    from .markdown import write_markdown

    path = REPORTS / FIG_DATA
    if not path.exists():
        sys.exit(f"{path} not found - run `vitalwatch evaluate` first")
    made = render(json.loads(path.read_text(encoding="utf-8")))
    ev_path = REPORTS / "evaluation.json"
    out = json.loads(ev_path.read_text(encoding="utf-8"))
    out["figures"] = made
    ev_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    write_markdown(out)
    print(f"[figures] rendered {len(made)} figures into {DOCS / 'figures'} and updated evaluation.md")


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1:])
