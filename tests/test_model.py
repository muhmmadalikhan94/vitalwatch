"""The trained model that ships with the repository, and what happens when it cannot be used."""

import logging

import numpy as np
import pytest

from vitalwatch.config import Settings
from vitalwatch.ml import RiskModel
from vitalwatch.ml.model import MODEL_FILE
from vitalwatch.processing.features import FEATURE_NAMES
from vitalwatch.services import make_processor


def test_shipped_model_works_with_the_installed_scikit_learn():
    model = RiskModel.load(Settings().model_dir)
    assert model is not None, "models/ cannot be read by this scikit-learn version"
    p = model.predict(np.zeros((3, len(FEATURE_NAMES))))
    assert p.shape == (3,) and ((0 <= p) & (p <= 1)).all()


def test_unusable_model_is_reported_and_rules_keep_running(tmp_path, caplog):
    (tmp_path / MODEL_FILE).write_bytes(b"not a model")
    with caplog.at_level(logging.ERROR):
        proc = make_processor("hybrid", tmp_path)
    assert proc.model is None and "hybrid" in proc.managers  # falls back to the clinical rules
    assert "vitalwatch train" in caplog.text
    with pytest.raises(RuntimeError):  # a detector that is nothing but the model must not start silently
        make_processor("ml", tmp_path)
