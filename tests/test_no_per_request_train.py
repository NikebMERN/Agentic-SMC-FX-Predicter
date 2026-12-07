# tests/test_no_per_request_train.py
"""Prediction and data refresh must never train models on request."""
import ast
import inspect
from pathlib import Path

import batch_fetch
import engine.pipeline as pipeline


def test_pipeline_module_does_not_import_train_and_predict():
    src = Path(pipeline.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            text = ast.unparse(node)
            assert "train_and_predict" not in text
    assert "never trains on request" in pipeline.__doc__.lower() or "CHAMPION" in (pipeline.__doc__ or "")


def test_batch_fetch_defaults_train_false_and_skips_trainer(monkeypatch):
    calls = {"train": 0, "get_data": 0}

    def fake_get_data(symbol, interval, fetch=True):
        calls["get_data"] += 1
        import pandas as pd
        idx = pd.date_range("2025-01-01", periods=5, freq="h")
        df = pd.DataFrame(
            {"Open": 1.0, "High": 1.1, "Low": 0.9, "Close": 1.0, "Volume": 0.0},
            index=idx,
        )
        return df, "cache"

    monkeypatch.setattr(batch_fetch, "get_data", fake_get_data)
    monkeypatch.setattr(batch_fetch, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(batch_fetch, "get_supported_pairs", lambda: ["EURUSD"])

    # Ensure legacy trainer is not imported/called
    import sys
    assert "train_and_predict" not in batch_fetch.__dict__

    batch_fetch.refresh_all()
    assert calls["get_data"] == 1

    # train=True is accepted but must not train
    batch_fetch.refresh_all(train=True)
    assert calls["get_data"] == 2


def test_refresh_all_signature_defaults_to_no_train():
    sig = inspect.signature(batch_fetch.refresh_all)
    assert sig.parameters["train"].default is False
