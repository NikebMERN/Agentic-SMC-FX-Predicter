"""Walk-forward backtest aggregation for meta-models.

Persists the exact calibrator from the latest (or best) OOS-validated fold —
never a second full-dataset refit after walk-forward.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.metrics import brier_score_loss, f1_score, precision_score, recall_score

from ml.labels import model_would_trade
from ml.train_model import MIN_SAMPLES, train_candidate
from ml.walk_forward import windows_for_dates


def run_walk_forward_backtest(
    records: list[dict],
    *,
    model_type: str = "RANDOM_FOREST",
) -> dict:
    """records: [{date, features: dict, label: 0|1, risk_reward?, planned_rr?, weight?}, ...]
    risk_reward is what a win paid; planned_rr (default: the same) is what was known before
    the trade. A setup counts as accepted when the live system would trade it.

    Returns aggregate OOS metrics plus `validated_artifact` — the train_candidate
    result from the best OOS fold (by test F1), falling back to the latest fold.
    """
    if len(records) < 30:
        return {"windows": 0, "passed": False, "reason": "insufficient_data", "validated_artifact": None}

    df = pd.DataFrame(records)
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").reset_index(drop=True)
    windows, short_history = windows_for_dates(
        [d.to_pydatetime() for d in df["date"]], min_train=MIN_SAMPLES)
    if not windows:
        return {"windows": 0, "passed": False, "reason": "no_windows", "validated_artifact": None}

    # Records of different ages can have different features; a missing one counts as 0.
    feature_cols = list(dict.fromkeys(k for r in records for k in r["features"]))
    # Kept apart from df: "risk_reward" is both a feature and the trade's real payoff.
    features = pd.DataFrame([{c: f.get(c, 0) for c in feature_cols} for f in df["features"]], index=df.index)

    all_y, all_p, all_returns, all_taken = [], [], [], []
    window_metrics = []
    fold_artifacts: list[tuple[float, dict]] = []
    latest_artifact = None

    for win in windows:
        train_mask = (df["date"] >= win.train_start) & (df["date"] < win.train_end)
        test_mask = (df["date"] >= win.test_start) & (df["date"] < win.test_end)
        train_df = df[train_mask]
        test_df = df[test_mask]
        if len(train_df) < 20 or len(test_df) < 3:
            continue

        X_train = features[train_mask]
        y_train = train_df["label"].astype(int)
        w_train = None
        if "weight" in train_df.columns:
            w_train = train_df["weight"].astype(float).to_numpy()

        result = train_candidate(
            X_train, y_train, model_type=model_type, sample_weight=w_train, val_fraction=0.15,
        )
        if not result:
            continue

        cal = result["calibrator"]
        # Align test columns to the features the calibrator was fit on
        used_features = result.get("feature_names") or feature_cols
        X_test = features[test_mask].reindex(columns=used_features, fill_value=0.0)
        y_test = test_df["label"].astype(int)
        proba = cal.predict_proba(X_test)[:, 1]
        preds = (proba >= 0.5).astype(int)
        fold_f1 = float(f1_score(y_test, preds, zero_division=0))
        all_y.extend(y_test.tolist())
        all_p.extend(proba.tolist())
        rr_values = test_df.get("risk_reward", pd.Series(1.5, index=test_df.index)).astype(float)
        planned = test_df["planned_rr"].astype(float) if "planned_rr" in test_df else rr_values
        styles = test_df["trading_style"] if "trading_style" in test_df else ["intraday"] * len(test_df)
        taken = [model_would_trade(p, rr, style) for p, rr, style in zip(proba, planned, styles)]
        all_taken.extend(taken)
        all_returns.extend([
            (float(rr) if int(label) == 1 else -1.0) if take else 0.0
            for label, take, rr in zip(y_test, taken, rr_values)
        ])
        window_metrics.append({
            "test_start": win.test_start.isoformat(),
            "test_end": win.test_end.isoformat(),
            "precision": float(precision_score(y_test, preds, zero_division=0)),
            "f1": fold_f1,
        })
        fold_artifacts.append((fold_f1, result))
        latest_artifact = result

    if not all_y:
        return {"windows": 0, "passed": False, "reason": "no_valid_windows", "validated_artifact": None}

    # Prefer best OOS fold by F1; fall back to latest validated fold
    if fold_artifacts:
        best_f1, best_artifact = max(fold_artifacts, key=lambda item: item[0])
        validated = best_artifact if best_f1 >= 0 else latest_artifact
    else:
        validated = latest_artifact

    y_arr = np.array(all_y)
    p_arr = np.array(all_p)
    taken_arr = np.array(all_taken, dtype=bool)
    accepted = int(taken_arr.sum())
    preds = (p_arr >= 0.5).astype(int)
    returns = np.array(all_returns, dtype=float)
    traded = returns[returns != 0]
    gross_profit = float(traded[traded > 0].sum()) if len(traded) else 0.0
    gross_loss = abs(float(traded[traded < 0].sum())) if len(traded) else 0.0
    equity = np.concatenate(([0.0], np.cumsum(traded))) if len(traded) else np.array([0.0])
    peaks = np.maximum.accumulate(equity)
    drawdown = peaks - equity
    expectancy = float(traded.mean()) if len(traded) else 0.0
    sharpe = (
        float(traded.mean() / traded.std(ddof=1) * np.sqrt(len(traded)))
        if len(traded) > 1 and traded.std(ddof=1) > 0 else 0.0
    )
    return {
        "windows": len(window_metrics),
        "total_signals": len(all_y),
        "accepted_signals": accepted,
        "rejected_signals": len(all_y) - accepted,
        "win_rate": float(y_arr.mean()),
        # win_rate is every test setup; this one only those the model accepted
        "accepted_win_rate": float(y_arr[taken_arr].mean()) if accepted else None,
        "short_history": short_history,
        "precision": float(precision_score(y_arr, preds, zero_division=0)),
        "recall": float(recall_score(y_arr, preds, zero_division=0)),
        "f1": float(f1_score(y_arr, preds, zero_division=0)),
        "brier_score": float(brier_score_loss(y_arr, p_arr)),
        "walk_forward_score": float(np.mean([w["f1"] for w in window_metrics])),
        "profit_factor": gross_profit / gross_loss if gross_loss else (999.0 if gross_profit else 0.0),
        "expectancy": expectancy,
        "max_drawdown": float(drawdown.max()) if len(drawdown) else 0.0,
        "sharpe_ratio": sharpe,
        "window_metrics": window_metrics,
        "validated_artifact": validated,
        "passed": True,
    }
