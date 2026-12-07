"""Registry path layout, champion promote swap, and rollback."""
from __future__ import annotations

import json
import os

import numpy as np
import pytest
from sklearn.dummy import DummyClassifier
from sklearn.isotonic import IsotonicRegression


@pytest.fixture()
def model_root(tmp_path, monkeypatch):
    root = tmp_path / "model"
    root.mkdir()
    monkeypatch.setenv("MODEL_ARTIFACT_DIR", str(root))
    # Reload registry module constants that bind at import
    import ml.model_registry as reg
    monkeypatch.setattr(reg, "MODEL_ROOT", str(root))
    monkeypatch.setattr(reg, "LEGACY_ARTIFACT_DIR", str(root / "artifacts"))
    return root


def _toy_bundle():
    model = DummyClassifier(strategy="most_frequent")
    X = np.array([[0.0], [1.0], [0.0], [1.0]])
    y = np.array([0, 1, 0, 1])
    model.fit(X, y)
    cal = IsotonicRegression(out_of_bounds="clip")
    cal.fit([0.1, 0.9], [0, 1])
    return {
        "base_estimator": model,
        "calibrator": cal,
        "feature_names": ["f0"],
    }


def test_canonical_save_layout(model_root):
    from ml.model_registry import canonical_paths, load_bundle, save_bundle

    train = _toy_bundle()
    paths = save_bundle(
        42,
        model=train["base_estimator"],
        calibrator=train["calibrator"],
        feature_names=train["feature_names"],
        metrics={"f1": 0.5},
        symbol="EURUSD",
        interval="5min",
        train_window={"start": "2024-01-01", "end": "2024-06-01", "record_count": 100},
    )
    expected = canonical_paths("EURUSD", "5min", 42)
    assert paths["model_path"] == expected["model_path"]
    assert os.path.exists(expected["model_path"])
    assert os.path.exists(expected["calibrator_path"])
    assert os.path.exists(expected["meta_path"])
    with open(expected["meta_path"], encoding="utf-8") as fh:
        meta = json.load(fh)
    assert meta["feature_names"] == ["f0"]
    assert meta["train_window"]["record_count"] == 100
    assert "git_hash" in meta

    loaded = load_bundle(42, symbol="EURUSD", interval="5min")
    assert loaded is not None
    assert loaded["feature_names"] == ["f0"]
    assert loaded["metrics"]["f1"] == 0.5


def test_legacy_artifact_fallback(model_root):
    from ml.model_registry import LEGACY_ARTIFACT_DIR, load_bundle, save_bundle

    train = _toy_bundle()
    paths = save_bundle(
        7,
        model=train["base_estimator"],
        calibrator=train["calibrator"],
        feature_names=train["feature_names"],
        metrics={"precision": 0.6},
    )
    assert "artifacts" in paths["model_path"].replace("\\", "/")
    assert os.path.exists(os.path.join(LEGACY_ARTIFACT_DIR, "7", "model.joblib"))
    loaded = load_bundle(7)
    assert loaded is not None
    assert loaded["metrics"]["precision"] == 0.6


def test_promote_and_rollback(initialized_db, model_root):
    from db.models import ModelVersion
    from db.session import SessionLocal
    from services.ml_service import (
        get_active_model,
        promote_version,
        rollback_to_version,
        save_candidate_version,
    )

    train = _toy_bundle()
    first = save_candidate_version(
        symbol="EURUSD",
        interval="5min",
        trading_style="intraday",
        model_type="META_RF",
        train_result=train,
        metrics={"f1": 0.4, "samples": 10},
        training_record_count=10,
    )
    second = save_candidate_version(
        symbol="EURUSD",
        interval="5min",
        trading_style="intraday",
        model_type="META_RF",
        train_result=train,
        metrics={"f1": 0.55, "samples": 12},
        training_record_count=12,
    )
    assert first is not None and second is not None
    assert first.status == "challenger"
    assert os.path.exists(first.path)
    assert "EURUSD_5min" in first.path.replace("\\", "/")

    assert promote_version(first.id)
    champ = get_active_model("EURUSD", "5min", "intraday")
    assert champ is not None
    assert champ.id == first.id
    assert champ.status == "champion"
    assert champ.is_active is True

    assert promote_version(second.id)
    db = SessionLocal()
    try:
        old = db.query(ModelVersion).filter_by(id=first.id).one()
        new = db.query(ModelVersion).filter_by(id=second.id).one()
        assert old.status == "retired"
        assert old.is_active is False
        assert new.status == "champion"
        assert new.is_active is True
        assert new.promoted_from_version_id == first.id
    finally:
        db.close()

    assert rollback_to_version(first.id)
    champ = get_active_model("EURUSD", "5min", "intraday")
    assert champ is not None
    assert champ.id == first.id
    assert champ.status == "champion"

    db = SessionLocal()
    try:
        retired = db.query(ModelVersion).filter_by(id=second.id).one()
        assert retired.status == "retired"
    finally:
        db.close()


def test_status_normalization():
    from ml.model_registry import normalize_status

    assert normalize_status("ACTIVE") == "champion"
    assert normalize_status("CANDIDATE") == "challenger"
    assert normalize_status("ARCHIVED") == "retired"
    assert normalize_status("champion") == "champion"
