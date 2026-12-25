"""Trained models are kept in the database: a deploy wipes the disk but not the model."""
import os
import shutil

import numpy as np
import pandas as pd
import pytest

import ml.model_files as mf
import ml.model_registry as reg
from db.models import ModelFilePart
from db.session import SessionLocal
from ml.train_model import train_candidate


@pytest.fixture(autouse=True)
def _db_and_folder(initialized_db, tmp_path, monkeypatch):
    monkeypatch.delenv("ARTIFACT_S3_BUCKET", raising=False)
    monkeypatch.setattr(reg, "MODEL_ROOT", str(tmp_path / "before"))
    yield
    db = SessionLocal()
    try:
        db.query(ModelFilePart).filter(ModelFilePart.name.like("TST_%")).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


def _save(model_type="RANDOM_FOREST", version_id=900001):
    rng = np.random.default_rng(1)
    X = pd.DataFrame(rng.random((120, 4)), columns=list("abcd"))
    y = pd.Series((X["a"] > 0.5).astype(int))
    result = train_candidate(X, y, model_type=model_type)
    paths = reg.save_bundle(version_id, model=result["base_estimator"], calibrator=result["calibrator"],
                            feature_names=result["feature_names"], metrics={"f1": 0.7}, symbol="TST", interval="5min")
    return paths, X, result


@pytest.mark.parametrize("model_type", ["RANDOM_FOREST", "LIGHTGBM", "XGBOOST"])
def test_model_survives_a_deploy(tmp_path, monkeypatch, model_type):
    monkeypatch.setattr(mf, "PART_BYTES", 4096)  # force several rows per file
    paths, X, result = _save(model_type)
    expected = result["calibrator"].predict_proba(X[result["feature_names"]])
    shutil.rmtree(tmp_path / "before")
    monkeypatch.setattr(reg, "MODEL_ROOT", str(tmp_path / "after"))  # another server, another folder

    loaded = reg.load_bundle(900001, symbol="TST", interval="5min", model_path=paths["model_path"])
    assert loaded and loaded["calibrator"] is not None
    assert loaded["metrics"] == {"f1": 0.7}
    np.testing.assert_allclose(loaded["calibrator"].predict_proba(X[loaded["feature_names"]]), expected)
    assert loaded["model_path"].startswith(str(tmp_path / "after"))


def test_saving_again_replaces_the_stored_files(tmp_path):
    path = tmp_path / "before" / "TST_5min" / "1.joblib"
    path.parent.mkdir(parents=True)
    for content in (os.urandom(3 * mf.PART_BYTES), b"short"):
        path.write_bytes(content)
        assert mf.save_files([str(path)]) == 1
    path.unlink()
    assert mf.restore_files([str(path)]) == 1
    assert path.read_bytes() == b"short"


def test_damaged_model_is_not_loaded(tmp_path):
    paths, _, _ = _save()
    db = SessionLocal()
    try:
        db.query(ModelFilePart).filter(ModelFilePart.name == "TST_5min/900001.cal.joblib").update({"sha256": "0" * 64})
        db.commit()
    finally:
        db.close()
    shutil.rmtree(tmp_path / "before")
    assert reg.load_bundle(900001, symbol="TST", interval="5min") is None
    assert not os.path.exists(paths["model_path"])


def test_files_outside_the_model_folder_are_ignored(tmp_path):
    other = tmp_path / "other.joblib"
    other.write_bytes(b"x")
    assert mf.save_files([str(other)]) == 0
    other.unlink()
    assert mf.restore_files([str(other)]) == 0
