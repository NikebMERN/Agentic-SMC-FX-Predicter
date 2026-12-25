"""A model library that is installed but cannot load must not stop the other model types."""
import builtins

import pytest

import ml.train_model as tm


def _break_import(monkeypatch, broken):
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name in broken:
            raise broken[name]
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.setattr(tm, "_unloadable", set())


@pytest.mark.parametrize("error", [
    OSError("libgomp.so.1: cannot open shared object file"),  # LightGBM
    ValueError("XGBoost Library could not be loaded"),  # XGBoostError is a ValueError
    ImportError("not installed"),
])
def test_random_forest_still_available_when_libraries_cannot_load(monkeypatch, error):
    _break_import(monkeypatch, {"lightgbm": error, "xgboost": error})
    assert tm.available_model_types() == ["RANDOM_FOREST"]


def test_one_broken_library_leaves_the_other(monkeypatch):
    pytest.importorskip("xgboost")
    _break_import(monkeypatch, {"lightgbm": OSError("libgomp.so.1")})
    assert tm.available_model_types() == ["RANDOM_FOREST", "XGBOOST"]


def test_every_model_type_trains_with_the_pinned_versions():
    """xgboost 2.1.3 loaded but could not train with scikit-learn 1.7."""
    from scripts.check_libraries import training_problems
    assert training_problems() == []
