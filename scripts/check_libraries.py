"""Prove that this environment can train and serve every model type.

The Docker build runs this, so an image with a missing system library (libgomp) or
incompatible versions (xgboost / scikit-learn) is never deployed.
"""
from __future__ import annotations

import importlib
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

MODULES = (
    "flask", "flask_cors", "flask_limiter", "flask_sock", "gunicorn", "telegram", "apscheduler",
    "pandas", "numpy", "sklearn", "joblib", "matplotlib", "seaborn", "lightgbm", "xgboost",
    "sqlalchemy", "pymysql", "alembic", "redis", "boto3", "jwt", "pydantic", "yaml",
    "psutil", "sentry_sdk", "requests", "certifi", "dotenv",
)
MODEL_TYPES = ("RANDOM_FOREST", "LIGHTGBM", "XGBOOST")


def import_problems() -> list[str]:
    problems = []
    for name in MODULES:
        try:
            importlib.import_module(name)
        except Exception as exc:
            problems.append(f"{name} cannot load: {exc}")
    return problems


def training_problems() -> list[str]:
    """Train and score each model type on a small made-up dataset."""
    import numpy as np
    import pandas as pd

    from ml.train_model import available_model_types, train_candidate

    rng = np.random.default_rng(0)
    X = pd.DataFrame(rng.random((120, 4)), columns=["a", "b", "c", "d"])
    y = pd.Series((X["a"] > 0.5).astype(int))
    available = available_model_types()
    problems = []
    for model_type in MODEL_TYPES:
        if model_type not in available:
            problems.append(f"{model_type} is not available")
            continue
        try:
            if not train_candidate(X, y, model_type=model_type):
                problems.append(f"{model_type} produced no model")
        except Exception as exc:
            problems.append(f"{model_type} cannot train: {exc}")
    return problems


def main() -> int:
    problems = import_problems() + training_problems()
    for problem in problems:
        print(f"PROBLEM: {problem}", file=sys.stderr)
    if not problems:
        print(f"All {len(MODULES)} libraries load; {', '.join(MODEL_TYPES)} can train")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
