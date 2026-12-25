"""Load active meta-model and predict calibrated P(win)."""
from __future__ import annotations

import pandas as pd

from ml.feature_schema import numeric_features
from ml.model_registry import load_bundle
from schemas.meta_feature_schema import MetaFeatureSnapshot


def predict_quality(
    bundle: dict,
    features: MetaFeatureSnapshot | dict,
) -> float | None:
    cal = bundle.get("calibrator") or bundle.get("model")
    if cal is None:
        return None

    if isinstance(features, MetaFeatureSnapshot):
        vec = features.feature_vector()
    else:
        vec = features

    vec = numeric_features(vec)
    names = bundle.get("feature_names") or list(vec.keys())
    row = {n: vec.get(n, 0) for n in names}
    X = pd.DataFrame([row])
    try:
        proba = cal.predict_proba(X)[0]
        if len(proba) >= 2:
            return float(proba[1])
        return float(proba[0])
    except Exception:
        return None


def predict_quality_many(bundle: dict, rows: list[dict]) -> list[float]:
    """P(win) for many feature dicts at once. Raises when the model cannot score them."""
    if not rows:
        return []
    cal = bundle.get("calibrator") or bundle.get("model")
    vectors = [numeric_features(r) for r in rows]
    names = bundle.get("feature_names") or list(vectors[0])
    X = pd.DataFrame([{n: v.get(n, 0.0) for n in names} for v in vectors])
    return [float(p) for p in cal.predict_proba(X)[:, -1]]


def load_and_predict(version_id: int | str, features: MetaFeatureSnapshot | dict) -> float | None:
    bundle = load_bundle(version_id)
    if not bundle:
        return None
    return predict_quality(bundle, features)
