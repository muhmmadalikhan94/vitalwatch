"""Train the anomaly models and pick their operating thresholds.

Data split (by simulator seed, i.e. by *patient cohort* - no patient ever
appears in more than one split):

    train       seeds 101-104   4 wards x 24 patients x 24 h
    validation  seed  201       1 ward  x 24 patients x 24 h   (threshold choice)
    test        seed  301       used only by `vitalwatch evaluate`

Two models are trained on the streaming feature vector:

* a gradient-boosted tree classifier (supervised) predicting "a clinically
  significant event is in progress" - labels come from the simulator's
  ground truth; artefact periods are labelled negative, which is precisely
  what teaches the model to ignore them;
* an Isolation Forest (unsupervised) fitted on artefact-free normal data
  only, as the "no labels needed" alternative.

Thresholds are then chosen at the *event* level on the validation ward:
the lowest false-alarm rate that still detects >= 95 % of events.
"""

from __future__ import annotations

import json
import platform
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import sklearn
from sklearn.ensemble import HistGradientBoostingClassifier, IsolationForest
from sklearn.inspection import permutation_importance
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from ..processing import StreamProcessor
from ..processing.detectors import HybridDetector, IsolationForestDetector, ModelDetector
from ..processing.features import FEATURE_NAMES
from ..evaluation.replay import LABEL_INTENSITY, replay
from ..evaluation.sweep import FrameRecorder, sweep
from .model import RiskModel

TRAIN_SEEDS = (101, 102, 103, 104)
VAL_SEED = 201
MIN_RECALL = 0.95
FA_TOLERANCE = 0.1  # false alarms / patient-day considered a tie

ML_GRID = [0.3, 0.5, 0.7, 0.8, 0.85, 0.9, 0.93, 0.95, 0.97, 0.98, 0.99, 0.995]
IF_GRID = [0.5, 0.6, 0.75, 0.9, 1.0, 1.25, 1.5, 2.0]
HYBRID_GRID = [
    {"veto": v, "confident": c}
    for v in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)
    for c in (0.95, 0.97, 0.98, 0.99, 1.01)  # 1.01 = model never alerts on its own
]


def log(msg: str) -> None:
    print(f"[train] {msg}", flush=True)


def build_dataset(seeds, n_patients: int, hours: float, keep_normal: float, rng: np.random.Generator):
    Xs, ys, arts = [], [], []
    for seed in seeds:
        t0 = time.perf_counter()
        res = replay(StreamProcessor([]), n_patients, hours, seed, collect=True)
        warm = res.ts >= res.not_before
        keep = warm & ((res.y == 1) | res.artifact | (rng.random(len(res.y)) < keep_normal))
        Xs.append(res.X[keep].astype(np.float32))
        ys.append(res.y[keep])
        arts.append(res.artifact[keep])
        log(f"seed {seed}: {res.readings:,} readings -> kept {keep.sum():,} "
            f"({res.y[keep].mean():.1%} positive, {len(res.sim.ground_truth)} events) in {time.perf_counter() - t0:.0f}s")
    return np.vstack(Xs), np.concatenate(ys), np.concatenate(arts)


def pick(points, min_recall: float = MIN_RECALL):
    """Operating-point rule, in priority order:

    1. event recall >= ``min_recall`` (missing deterioration is the worst outcome);
    2. as few false alarms per patient-day as possible - but differences smaller than
       ``FA_TOLERANCE`` (absolute, or 10 % relative) are treated as ties, because on a
       24 patient-day validation ward they amount to one or two alarms, i.e. noise;
    3. among those near-ties, the shortest median detection delay.
    """
    ok = [p for p in points if p.metrics.recall >= min_recall]
    if not ok:  # nothing reaches the target - take the most sensitive setting
        return max(points, key=lambda p: (p.metrics.recall, -p.metrics.fa_per_patient_day))
    best_fa = min(p.metrics.fa_per_patient_day for p in ok)
    tol = max(FA_TOLERANCE, 0.1 * best_fa)
    near = [p for p in ok if p.metrics.fa_per_patient_day <= best_fa + tol]
    return min(near, key=lambda p: (p.metrics.delay(50), p.metrics.fa_per_patient_day))


def _table(points) -> list[dict]:
    rows = []
    for p in points:
        s = p.metrics.summary()
        rows.append({**p.params, **{k: s[k] for k in ("recall", "ppv", "false_alarms_per_patient_day", "delay_median_s")}})
    return rows


def train(out_dir: Path, quick: bool = False, seed: int = 0) -> RiskModel:
    rng = np.random.default_rng(seed)
    n_pat, hours = (12, 6) if quick else (24, 24)
    seeds = TRAIN_SEEDS[:2] if quick else TRAIN_SEEDS
    t_start = time.perf_counter()

    log(f"building training set from seeds {list(seeds)} ({n_pat} patients x {hours} h each)")
    X, y, art = build_dataset(seeds, n_pat, hours, keep_normal=0.25, rng=rng)
    log(f"training rows: {len(y):,}  positives: {y.mean():.1%}  artefact rows: {art.mean():.1%}")

    log("fitting gradient-boosted trees")
    gbm = HistGradientBoostingClassifier(
        learning_rate=0.08,
        max_iter=60 if quick else 400,
        max_leaf_nodes=31,
        min_samples_leaf=80,
        l2_regularization=1.0,
        early_stopping=True,
        validation_fraction=0.1,
        n_iter_no_change=20,
        random_state=seed,
    )
    gbm.fit(X, y)
    log(f"  stopped after {gbm.n_iter_} iterations")

    log("fitting isolation forest on artefact-free normal data")
    normal = X[(y == 0) & ~art]
    impute = np.nanmedian(normal, axis=0)
    impute = np.where(np.isnan(impute), 0.0, impute)
    pick_rows = rng.choice(len(normal), size=min(len(normal), 60_000), replace=False)
    fit_rows, ref_rows = pick_rows[: len(pick_rows) // 2], pick_rows[len(pick_rows) // 2:]
    Xn = np.where(np.isnan(normal), impute, normal)
    iforest = IsolationForest(n_estimators=200, max_samples=512, random_state=seed, n_jobs=-1)
    iforest.fit(Xn[fit_rows])
    ref = -iforest.score_samples(Xn[ref_rows])
    q50, q999 = float(np.quantile(ref, 0.5)), float(np.quantile(ref, 0.999))

    model = RiskModel(gbm=gbm, iforest=iforest, impute=impute.astype(np.float64), iforest_q50=q50, iforest_q999=q999)
    model.meta = {
        "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "quick": quick,
        "python": platform.python_version(),
        "sklearn": sklearn.__version__,
        "label": f"event intensity >= {LABEL_INTENSITY}",
        "train": {"seeds": list(seeds), "patients_per_seed": n_pat, "hours": hours, "rows": int(len(y)),
                  "positive_rate": round(float(y.mean()), 4), "artefact_rows": round(float(art.mean()), 4)},
        "gbm": {"iterations": int(gbm.n_iter_), "learning_rate": gbm.learning_rate, "max_leaf_nodes": gbm.max_leaf_nodes},
        "iforest": {"n_estimators": 200, "max_samples": 512, "q50": q50, "q999": q999},
        "n_features": len(FEATURE_NAMES),
    }
    select_operating_points(model, quick=quick, seed=seed)
    model.meta["train_seconds"] = round(time.perf_counter() - t_start, 1)
    path = model.save(out_dir)
    write_model_card(out_dir, model.meta)
    log(f"saved {path} ({path.stat().st_size / 1e6:.1f} MB) in {model.meta['train_seconds']}s")
    return model


def reselect(model_dir: Path) -> RiskModel:
    """Re-pick operating points for an already-trained model (no refit)."""
    model = RiskModel.load(model_dir)
    if model is None:
        raise SystemExit(f"no model in {model_dir} - run `vitalwatch train` first")
    select_operating_points(model, quick=bool(model.meta.get("quick")), seed=0)
    model.save(model_dir)
    write_model_card(model_dir, model.meta)
    log(f"updated operating points in {model_dir}")
    return model


def select_operating_points(model: RiskModel, quick: bool, seed: int) -> None:
    """Validation ward: reading-level metrics, event-level threshold sweeps, feature importance."""
    rng = np.random.default_rng(seed)
    gbm = model.gbm
    val_pat, val_hours = (12, 6) if quick else (24, 24)
    log(f"validation ward: seed {VAL_SEED} ({val_pat} patients x {val_hours} h)")
    rec = FrameRecorder([], model=model)
    vres = replay(rec, val_pat, val_hours, VAL_SEED, collect=True)
    warm = vres.ts >= vres.not_before
    Xv, yv = vres.X[warm], vres.y[warm]
    pv = model.predict(Xv)
    av = model.anomaly(Xv)
    reading_metrics = {
        "gbm_auroc": round(float(roc_auc_score(yv, pv)), 4),
        "gbm_auprc": round(float(average_precision_score(yv, pv)), 4),
        "gbm_brier": round(float(brier_score_loss(yv, pv)), 4),
        "iforest_auroc": round(float(roc_auc_score(yv, av)), 4),
        "iforest_auprc": round(float(average_precision_score(yv, av)), 4),
        "positive_rate": round(float(yv.mean()), 4),
    }
    log(f"reading-level: {reading_metrics}")

    frames = rec.frames
    ml_pts = sweep(frames, vres, lambda threshold: ModelDetector(threshold), [{"threshold": t} for t in ML_GRID])
    if_pts = sweep(frames, vres, lambda threshold: IsolationForestDetector(threshold), [{"threshold": t} for t in IF_GRID])
    hy_pts = sweep(frames, vres, lambda veto, confident: HybridDetector(veto, confident), HYBRID_GRID)
    best_ml, best_if, best_hy = pick(ml_pts), pick(if_pts), pick(hy_pts)
    model.threshold = best_ml.params["threshold"]
    model.iforest_threshold = best_if.params["threshold"]
    model.hybrid_veto = best_hy.params["veto"]
    model.hybrid_confident = best_hy.params["confident"]
    for name, p in (("ml", best_ml), ("iforest", best_if), ("hybrid", best_hy)):
        s = p.metrics.summary()
        log(f"chosen {name}: {p.params} recall={s['recall']} FA/pd={s['false_alarms_per_patient_day']} "
            f"delay50={s['delay_median_s']}s")

    log("permutation importance (validation sample)")
    sub = rng.choice(len(yv), size=min(len(yv), 15_000), replace=False)
    imp = permutation_importance(gbm, Xv[sub], yv[sub], scoring="average_precision", n_repeats=3, random_state=seed)
    order = np.argsort(imp.importances_mean)[::-1][:20]
    importance = [{"feature": FEATURE_NAMES[i], "importance": round(float(imp.importances_mean[i]), 4)} for i in order]

    model.meta.update({
        "validation": {"seed": VAL_SEED, "patients": val_pat, "hours": val_hours, "events": len(vres.sim.ground_truth)},
        "reading_level": reading_metrics,
        "selection_rule": (f"event recall >= {MIN_RECALL}; then fewest false alarms / patient-day "
                           f"(differences < max({FA_TOLERANCE}, 10%) treated as ties); then shortest median delay"),
        "thresholds": {"ml": model.threshold, "iforest": model.iforest_threshold,
                       "hybrid_veto": model.hybrid_veto, "hybrid_confident": model.hybrid_confident},
        "validation_choice": {name: p.metrics.summary() | {"params": p.params}
                              for name, p in (("ml", best_ml), ("iforest", best_if), ("hybrid", best_hy))},
        "sweeps": {"ml": _table(ml_pts), "iforest": _table(if_pts), "hybrid": _table(hy_pts)},
        "feature_importance": importance,
    })
    for v in model.meta["validation_choice"].values():
        v.pop("per_kind", None)


def write_model_card(out_dir: Path, meta: dict) -> None:
    rl = meta["reading_level"]
    th = meta["thresholds"]
    imp = "\n".join(f"| {i + 1} | `{r['feature']}` | {r['importance']:.4f} |" for i, r in enumerate(meta["feature_importance"][:12]))
    card = f"""# Model card - VitalWatch deterioration models

*Generated by `vitalwatch train` on {meta['trained_at']} (scikit-learn {meta['sklearn']}).*

## Intended use
Decision **support** for ward nurses: rank and filter monitor alarms so that the
ones that matter get attention first. **Not a medical device**, not validated on
real patients, and never a reason to ignore a patient or a bedside alarm.

## Models
| Model | Type | Output |
|---|---|---|
| `gbm` | HistGradientBoostingClassifier, {meta['gbm']['iterations']} trees | P(clinical event in progress) |
| `iforest` | IsolationForest, 200 trees, fitted on artefact-free normal data only | anomaly score (1.0 = 99.9th pct of normal) |

## Data
Simulated ward data (see `src/vitalwatch/simulator`). Split **by cohort seed** so no patient
appears in more than one split.

* train: seeds {meta['train']['seeds']}, {meta['train']['patients_per_seed']} patients x {meta['train']['hours']} h each,
  {meta['train']['rows']:,} rows after down-sampling normal periods, {meta['train']['positive_rate']:.1%} positive
* validation (thresholds): seed {meta['validation']['seed']}, {meta['validation']['patients']} patients x {meta['validation']['hours']} h,
  {meta['validation']['events']} events
* test: seed 301, used only by `vitalwatch evaluate`

Label: a reading is positive when a ground-truth event is at least 20 % developed.
Sensor-artefact periods are labelled **negative** on purpose.

## Features
{meta['n_features']} streaming features per reading: for each of HR, SpO2, RR, SBP, DBP, temperature and
shock index - last value, 60 s mean/median/std/min/max, 5 min mean/std/slope, deviation from the
patient's learned baseline (60 s and 5 min), largest sample-to-sample jump; plus windowed NEWS2,
missing-data fraction, supplemental O2, SpO2 scale and new confusion.

**Deliberately excluded:** age, sex, ethnicity and any other demographic attribute.

## Performance (validation ward, reading level)
| Metric | GBM | Isolation Forest |
|---|---|---|
| AUROC | {rl['gbm_auroc']} | {rl['iforest_auroc']} |
| AUPRC | {rl['gbm_auprc']} | {rl['iforest_auprc']} |
| Brier | {rl['gbm_brier']} | - |

Base rate of positive readings: {rl['positive_rate']:.1%}. Event-level results on the held-out
test ward are in `docs/evaluation.md`.

## Operating points
Chosen on the validation ward with the rule: *{meta['selection_rule']}*.

* `ml` alert threshold: **{th['ml']}**
* `iforest` alert threshold: **{th['iforest']}**
* `hybrid`: rule alerts kept when model risk >= **{th['hybrid_veto']}**, model-only early warning at >= **{th['hybrid_confident']}**

## Most important features (permutation importance, AUPRC drop)
| # | Feature | Importance |
|---|---|---|
{imp}

## Limitations
* Trained on simulated physiology. Performance on real patients is unknown and almost
  certainly lower; real deployment would need retrospective validation on local data
  (e.g. MIMIC-IV, eICU) and a prospective silent trial.
* Pulse oximeters over-estimate SpO2 in patients with darker skin (Sjoding et al., NEJM 2020).
  The simulator does not model this, so the model cannot correct for it - see the ethics section.
* Thresholds trade missed events against alarm burden; the trade-off is a clinical decision,
  not a technical one.
"""
    (out_dir / "MODEL_CARD.md").write_text(card, encoding="utf-8")


if __name__ == "__main__":  # pragma: no cover
    import sys

    out = Path(sys.argv[1] if len(sys.argv) > 1 else "models")
    if "--thresholds-only" in sys.argv:
        reselect(out)
    else:
        train(out, quick="--quick" in sys.argv)
