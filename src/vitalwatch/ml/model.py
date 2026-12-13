"""Loading and serving the trained models."""

from __future__ import annotations

import json
import logging
import math
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import joblib
import numpy as np
import sklearn

from ..processing.features import FEATURE_NAMES

log = logging.getLogger(__name__)

MODEL_FILE = "vitals_model.joblib"
META_FILE = "metadata.json"


@dataclass
class RiskModel:
    gbm: object
    threshold: float = 0.5
    iforest: object | None = None
    iforest_q50: float = 0.0
    iforest_q999: float = 1.0
    iforest_threshold: float = 1.0
    impute: np.ndarray | None = None
    hybrid_veto: float = 0.2
    hybrid_confident: float = 0.85
    meta: dict = field(default_factory=dict)

    def predict(self, X: np.ndarray) -> np.ndarray:
        """P(clinically significant event in progress) per row."""
        return self.gbm.predict_proba(X)[:, 1]

    def anomaly(self, X: np.ndarray) -> np.ndarray:
        """Isolation-forest score, rescaled so that 1.0 ~ 99.9th percentile of normal data."""
        if self.iforest is None:
            return np.full(len(X), math.nan)
        Xi = np.where(np.isnan(X), self.impute, X)
        raw = -self.iforest.score_samples(Xi)
        return (raw - self.iforest_q50) / max(self.iforest_q999 - self.iforest_q50, 1e-9)

    # ------------------------------------------------------------ persistence

    def save(self, directory: Path) -> Path:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / MODEL_FILE
        joblib.dump(
            {
                "gbm": self.gbm,
                "iforest": self.iforest,
                "impute": self.impute,
                "params": {
                    "threshold": self.threshold,
                    "iforest_q50": self.iforest_q50,
                    "iforest_q999": self.iforest_q999,
                    "iforest_threshold": self.iforest_threshold,
                    "hybrid_veto": self.hybrid_veto,
                    "hybrid_confident": self.hybrid_confident,
                },
                "feature_names": FEATURE_NAMES,
            },
            path,
            compress=3,
        )
        (directory / META_FILE).write_text(json.dumps(self.meta, indent=2), encoding="utf-8")
        return path

    @classmethod
    def load(cls, directory: str | Path) -> "RiskModel | None":
        directory = Path(directory)
        path = directory / MODEL_FILE
        if not path.exists():
            log.warning("no model at %s - ML detectors disabled (run `vitalwatch train`)", path)
            return None
        meta_path = directory / META_FILE
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # sklearn patch-version pickle warnings
                blob = joblib.load(path)
            # a model from another scikit-learn release can load fine and only fail once it is used
            blob["gbm"].predict_proba(np.zeros((1, len(FEATURE_NAMES))))
        except Exception as exc:  # noqa: BLE001 - whatever is wrong with it, the ward must keep its alerts
            log.error("cannot use the model at %s (saved with scikit-learn %s, installed %s): %s - ML detectors "
                      "disabled, retrain with `vitalwatch train`", path, meta.get("sklearn", "?"), sklearn.__version__, exc)
            return None
        if blob.get("feature_names") != FEATURE_NAMES:
            raise RuntimeError("model was trained on a different feature set - retrain with `vitalwatch train`")
        p = blob["params"]
        return cls(
            gbm=blob["gbm"],
            iforest=blob.get("iforest"),
            impute=blob.get("impute"),
            meta=meta,
            **p,
        )
