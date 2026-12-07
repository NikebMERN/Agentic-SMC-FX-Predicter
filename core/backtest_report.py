"""Per-setup backtest attribution and expectancy filters."""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from core.config_loader import section


def _sharpe(returns: list[float]) -> float:
    if len(returns) < 2:
        return 0.0
    mean = sum(returns) / len(returns)
    var = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    std = math.sqrt(var) if var > 0 else 0.0
    return float(mean / std) if std > 0 else 0.0


def _sortino(returns: list[float]) -> float:
    if len(returns) < 2:
        return 0.0
    mean = sum(returns) / len(returns)
    downside = [r for r in returns if r < 0]
    if not downside:
        return 999.0 if mean > 0 else 0.0
    var = sum(r ** 2 for r in downside) / len(downside)
    std = math.sqrt(var) if var > 0 else 0.0
    return float(mean / std) if std > 0 else 0.0


def summarize_by_setup(trades: list[dict]) -> dict[str, Any]:
    """Aggregate trade list that includes optional ``setup_name`` keys."""
    cfg = section("backtest")
    min_n = int(cfg.get("min_setup_occurrences", 20))
    drop_neg = bool(cfg.get("drop_negative_expectancy", True))

    groups: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        name = t.get("setup_name") or "unattributed"
        groups[name].append(t)

    reports = {}
    dropped = []
    for name, rows in groups.items():
        n = len(rows)
        wins = sum(1 for r in rows if r.get("outcome") == "win")
        r_list = [float(r.get("r_multiple") or 0) for r in rows]
        expectancy = sum(r_list) / n if n else 0.0
        equity = 0.0
        peak = 0.0
        max_dd = 0.0
        for r in r_list:
            equity += r
            peak = max(peak, equity)
            dd = (peak - equity) / peak if peak > 0 else 0.0
            max_dd = max(max_dd, dd)
        report = {
            "setup_name": name,
            "count": n,
            "wins": wins,
            "win_rate": round(wins / n, 4) if n else 0.0,
            "avg_r": round(sum(r_list) / n, 4) if n else 0.0,
            "expectancy": round(expectancy, 4),
            "max_drawdown": round(max_dd, 4),
            "sharpe": round(_sharpe(r_list), 4),
            "sortino": round(_sortino(r_list), 4),
            "keep": True,
            "drop_reason": None,
        }
        if n < min_n:
            report["keep"] = False
            report["drop_reason"] = f"too few occurrences ({n} < {min_n})"
            dropped.append(name)
        elif drop_neg and expectancy < 0:
            report["keep"] = False
            report["drop_reason"] = "negative expectancy"
            dropped.append(name)
        reports[name] = report

    return {
        "by_setup": reports,
        "dropped_setups": dropped,
        "min_setup_occurrences": min_n,
        "disclaimer": (
            "Backtest results are probabilistic simulations with spread/slippage/"
            "commission — not financial advice and not a guarantee of live performance."
        ),
    }


def attach_setup_names_to_backtest(result: dict) -> dict:
    """Enrich an existing backtest result with per-setup summary."""
    trades = result.get("trade_list") or result.get("trades_detail") or []
    if isinstance(result.get("trades"), list):
        trades = result["trades"]
    if not isinstance(trades, list) or not trades or isinstance(trades[0], (int, float)):
        # Some callers only store count
        result["setup_report"] = summarize_by_setup([])
        return result
    result["setup_report"] = summarize_by_setup(trades)
    return result
