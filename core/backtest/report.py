"""Per-setup_id backtest performance reporting."""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, asdict
from typing import Any, Iterable

from core.config_loader import get_section


@dataclass
class TradeResult:
    setup_id: str
    r_multiple: float
    win: bool
    pnl: float = 0.0


@dataclass
class SetupReport:
    setup_id: str
    count: int
    wins: int
    win_rate: float
    avg_r: float
    expectancy: float
    max_drawdown_r: float
    sharpe: float | None
    sortino: float | None
    dropped: bool = False
    drop_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _max_dd(rs: list[float]) -> float:
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for r in rs:
        equity += r
        peak = max(peak, equity)
        max_dd = min(max_dd, equity - peak)
    return abs(max_dd)


def _sharpe(rs: list[float]) -> float | None:
    if len(rs) < 2:
        return None
    mu = sum(rs) / len(rs)
    var = sum((x - mu) ** 2 for x in rs) / (len(rs) - 1)
    sd = math.sqrt(var) if var > 0 else 0.0
    return (mu / sd) if sd else None


def _sortino(rs: list[float]) -> float | None:
    if len(rs) < 2:
        return None
    mu = sum(rs) / len(rs)
    downside = [min(0.0, x - 0.0) for x in rs]
    dvar = sum(d ** 2 for d in downside) / (len(rs) - 1)
    dsd = math.sqrt(dvar) if dvar > 0 else 0.0
    return (mu / dsd) if dsd else None


def setup_performance_report(trades: Iterable[TradeResult]) -> list[SetupReport]:
    cfg = get_section("backtest")
    min_n = int(cfg.get("min_setup_samples", 8))
    drop_neg = bool(cfg.get("drop_negative_expectancy", True))

    by_id: dict[str, list[TradeResult]] = defaultdict(list)
    for t in trades:
        by_id[t.setup_id].append(t)

    reports: list[SetupReport] = []
    for setup_id, rows in sorted(by_id.items()):
        rs = [r.r_multiple for r in rows]
        wins = sum(1 for r in rows if r.win)
        n = len(rows)
        wr = wins / n if n else 0.0
        avg_r = sum(rs) / n if n else 0.0
        # expectancy ≈ p*avg_win + (1-p)*avg_loss ≈ avg_r when R already signed
        expectancy = avg_r
        rep = SetupReport(
            setup_id=setup_id,
            count=n,
            wins=wins,
            win_rate=wr,
            avg_r=avg_r,
            expectancy=expectancy,
            max_drawdown_r=_max_dd(rs),
            sharpe=_sharpe(rs),
            sortino=_sortino(rs),
        )
        if n < min_n:
            rep.dropped = True
            rep.drop_reason = f"too few occurrences ({n} < {min_n})"
        elif drop_neg and expectancy < 0:
            rep.dropped = True
            rep.drop_reason = "negative expectancy"
        reports.append(rep)
    return reports
