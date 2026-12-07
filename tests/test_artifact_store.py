"""Object-store sync for Render multi-instance champion loading."""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
from sklearn.dummy import DummyClassifier
from sklearn.isotonic import IsotonicRegression


def test_artifact_store_disabled_is_noop(tmp_path, monkeypatch):
    monkeypatch.delenv("ARTIFACT_S3_BUCKET", raising=False)
    from ml import artifact_store as store

    assert store.artifact_store_enabled() is False
    assert store.upload_files([str(tmp_path / "missing.joblib")]) == {}
    assert store.download_file(str(tmp_path / "missing.joblib")) is False


def test_save_bundle_uploads_when_bucket_configured(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_ARTIFACT_DIR", str(tmp_path / "model"))
    monkeypatch.setenv("ARTIFACT_S3_BUCKET", "test-bucket")
    monkeypatch.setenv("ARTIFACT_S3_PREFIX", "smartflow")

    import ml.model_registry as reg
    monkeypatch.setattr(reg, "MODEL_ROOT", str(tmp_path / "model"))

    uploaded = {}

    def fake_upload(paths):
        for path in paths:
            uploaded[path] = f"smartflow/models/{Path(path).name}"
        return uploaded

    monkeypatch.setattr("ml.artifact_store.upload_files", fake_upload)
    # Also patch the import site used inside _sync_upload
    monkeypatch.setattr(
        "ml.artifact_store.artifact_store_enabled",
        lambda: True,
    )

    model = DummyClassifier(strategy="most_frequent").fit([[0], [1]], [0, 1])
    cal = IsotonicRegression(out_of_bounds="clip").fit([0.1, 0.9], [0, 1])
    paths = reg.save_bundle(
        99,
        model=model,
        calibrator=cal,
        feature_names=["f0"],
        metrics={"f1": 0.5},
        symbol="EURUSD",
        interval="5min",
    )
    assert os.path.exists(paths["model_path"])
    assert paths["model_path"] in uploaded or any(
        Path(p).name.endswith(".joblib") for p in uploaded
    )


def test_load_bundle_downloads_missing_local(tmp_path, monkeypatch):
    root = tmp_path / "model"
    root.mkdir()
    monkeypatch.setenv("MODEL_ARTIFACT_DIR", str(root))
    monkeypatch.setenv("ARTIFACT_S3_BUCKET", "test-bucket")

    import ml.model_registry as reg
    monkeypatch.setattr(reg, "MODEL_ROOT", str(root))

    # Create a real bundle locally, then delete model file and simulate download restore
    model = DummyClassifier(strategy="most_frequent").fit([[0], [1]], [0, 1])
    cal = IsotonicRegression(out_of_bounds="clip").fit([0.1, 0.9], [0, 1])
    paths = reg.save_bundle(
        5,
        model=model,
        calibrator=cal,
        feature_names=["f0"],
        metrics={"f1": 0.4},
        symbol="GBPUSD",
        interval="5min",
    )
    model_bytes = Path(paths["model_path"]).read_bytes()
    os.remove(paths["model_path"])
    assert not os.path.exists(paths["model_path"])

    def fake_download(local_path):
        if local_path == paths["model_path"]:
            Path(local_path).write_bytes(model_bytes)
            return True
        return os.path.exists(local_path)

    monkeypatch.setattr("ml.artifact_store.download_file", fake_download)
    monkeypatch.setattr("ml.artifact_store.ensure_local", lambda paths_iter: [
        p for p in paths_iter if not fake_download(p) and not os.path.exists(p)
    ])

    loaded = reg.load_bundle(5, symbol="GBPUSD", interval="5min")
    assert loaded is not None
    assert os.path.exists(paths["model_path"])
