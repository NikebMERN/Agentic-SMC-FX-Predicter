# services/prediction_record.py
"""Shared prediction review creation for web API and Telegram bot."""
from __future__ import annotations

import os

from utils.logger import get_logger

log = get_logger("services.prediction_record")

from services.prediction_review import NON_TRADE_ACTIONS, create_review, is_trade_signal


def _shadow_context(result: dict, decision: dict) -> tuple[bool, str | None, str | None]:
    """Detect rule-approved setups vetoed by ML/risk — persist as shadow."""
    final_action = (decision.get("action") or "").upper()
    rule_action = (
        decision.get("ml_gate_original_action")
        or decision.get("rule_action")
        or ""
    )
    rule_action = str(rule_action).upper()
    if is_trade_signal(rule_action) and final_action in NON_TRADE_ACTIONS:
        reasons = decision.get("no_trade_reasons") or decision.get("vetoes") or []
        reason = "ml_gate"
        joined = " ".join(str(r) for r in reasons).lower()
        if "position sizing" in joined or "risk" in joined:
            reason = "risk_gate"
        elif "expectancy" in joined or "meta p(win)" in joined or "ml" in joined:
            reason = "ml_gate"
        return True, reason, rule_action
    # Risk veto after ML may have left ml_gate_original_action as trade while action NO_TRADE
    if final_action in NON_TRADE_ACTIONS and decision.get("entry") and decision.get("stop_loss"):
        vetoes = decision.get("vetoes") or []
        if any("Position sizing" in str(v) or "VETO" in str(v) for v in vetoes):
            # Only shadow if confluence originally produced levels for a trade direction
            direction = (decision.get("direction") or "").lower()
            inferred = None
            if direction in ("bullish", "buy"):
                inferred = "BUY"
            elif direction in ("bearish", "sell"):
                inferred = "SELL"
            if inferred:
                return True, "risk_gate", inferred
    return False, None, None


def _named_setup(result: dict) -> str | None:
    setup = ((result.get("signal_v2") or {}).get("setup")) or {}
    if isinstance(setup, dict) and setup.get("found"):
        return setup.get("name")
    return None


def record_prediction_from_result(
    *,
    user_id: int | None,
    result: dict,
    horizon: str = "intraday",
    signal_id: int | None = None,
    source: str = "web",
    collected_as: str | None = None,
):
    """Persist a pipeline result as a tracked prediction review (or shadow).

    collected_as: set by services/training_collector.py; stores the setup as a shadow
    under that reason, so it never counts as a prediction made for a user."""
    decision = result.get("decision") or {}
    entry = decision.get("entry")
    if entry is None and result.get("analysis_summary"):
        entry = result["analysis_summary"].get("price")

    is_shadow, shadow_reason, rule_action = _shadow_context(result, decision)
    if collected_as:
        is_shadow, shadow_reason = True, collected_as
    predicted_action = decision.get("action", "NO_TRADE")
    if is_shadow and rule_action:
        # Keep rule direction so triple-barrier outcome resolution can run
        predicted_action = rule_action

    review = create_review(
        signal_id=signal_id,
        user_id=user_id,
        symbol=result.get("symbol", ""),
        interval=result.get("interval", "60min"),
        predicted_action=predicted_action,
        predicted_confidence=float(decision.get("confidence", 0)),
        entry_price=float(entry or 0),
        features={
            **(result.get("feature_snapshot") or {}),
            "meta_features": result.get("meta_feature_snapshot"),
            "prediction": result.get("prediction"),
            "score": decision.get("score"),
            "trading_style": result.get("trading_style"),
            "final_pipeline_action": decision.get("action"),
            "is_shadow": is_shadow,
            "shadow_reason": shadow_reason,
            # Context for comparable-history lookups (core/history/comparable.py)
            "named_setup": _named_setup(result),
            "session": (result.get("analysis_summary") or {}).get("killzone"),
            "htf_bias": (result.get("analysis_summary") or {}).get("htf_bias"),
        },
        horizon=horizon,
        direction=decision.get("direction"),
        invalidation_price=decision.get("invalidation_price") or decision.get("stop_loss"),
        target_price=decision.get("target_liquidity") or decision.get("take_profit"),
        component_scores=decision.get("component_scores"),
        signals=result.get("structured_signals"),
        strategy_mode=result.get("strategy", "both"),
        threshold_version_id=result.get("threshold_version_id"),
        model_version_id=(result.get("ml") or {}).get("model_version_id"),
        meta_ml_probability=decision.get("meta_ml_probability"),
        confidence_before_ml=decision.get("confidence_before_ml"),
        final_confidence=decision.get("final_confidence") or decision.get("confidence"),
        trading_style=result.get("trading_style", "intraday"),
        rule_engine_version=(result.get("ml") or {}).get("rule_engine_version"),
        feature_schema_version=(result.get("ml") or {}).get("feature_schema_version"),
        snapshot_records=result.get("candle_snapshot"),
        source=source,
        risk_reward_planned=decision.get("risk_reward"),
        account_type=result.get("account_type") or source,
        volatility=(result.get("analysis_summary") or {}).get("atr"),
        spread=(result.get("validation") or {}).get("spread"),
        execution_delay_ms=result.get("execution_delay_ms"),
        manual_notes=result.get("manual_notes"),
        is_shadow=is_shadow,
        shadow_reason=shadow_reason,
    )
    if review and result.get("chart") and not collected_as:
        save_chart(review.id, result["chart"])
    # WAIT_FOR_CONFIRMATION is watched even when it is stored as a shadow (vetoed)
    # record: the user is told when the setup confirms and is ready to enter.
    waiting = str(decision.get("action") or "").upper() == "WAIT_FOR_CONFIRMATION"
    if review and user_id and (waiting or not is_shadow):
        from services.confirmation_monitor import maybe_create_watch
        maybe_create_watch(user_id=user_id, review=review, result=result)

    # Optional: offline score latest challenger on this snapshot (no decision effect)
    if review and result.get("meta_feature_snapshot"):
        try:
            _score_challenger_shadow(result)
        except Exception:
            pass
    return review


def _score_challenger_shadow(result: dict) -> None:
    from services.ml_service import resolve_challenger_model
    from ml.model_registry import load_bundle
    from ml.predict_quality import predict_quality
    from schemas.meta_feature_schema import MetaFeatureSnapshot

    symbol = result.get("symbol", "")
    interval = result.get("interval", "5min")
    style = result.get("trading_style", "intraday")
    challenger = resolve_challenger_model(symbol, interval, style)
    if not challenger:
        return
    bundle = load_bundle(
        challenger.id,
        symbol=challenger.symbol,
        interval=challenger.interval,
        model_path=challenger.path or None,
    )
    if not bundle:
        return
    snap = result.get("meta_feature_snapshot") or {}
    try:
        features = MetaFeatureSnapshot(**snap) if isinstance(snap, dict) else snap
    except Exception:
        return
    predict_quality(bundle, features)


def chart_path(review_id: int) -> str:
    from services.prediction_review import SNAPSHOT_DIR
    return os.path.join(SNAPSHOT_DIR, f"{int(review_id)}.chart.json")


def save_chart(review_id: int, chart: dict) -> None:
    """Persist the analysis chart so History can redraw exactly what the user saw."""
    import json
    try:
        os.makedirs(os.path.dirname(chart_path(review_id)), exist_ok=True)
        with open(chart_path(review_id), "w", encoding="utf-8") as fh:
            json.dump(chart, fh, default=str)
    except OSError as exc:
        log.warning("Could not save chart for review %s: %s", review_id, exc)


def load_chart(review_id: int) -> dict | None:
    import json
    path = chart_path(review_id)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None
