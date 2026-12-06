"""Rolling walk-forward window generation with purge/embargo gaps."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from utils import settings


@dataclass
class WalkForwardWindow:
    train_start: datetime
    train_end: datetime
    test_start: datetime
    test_end: datetime
    embargo_start: datetime | None = None
    embargo_end: datetime | None = None


def walk_forward_params() -> tuple[int, int, int, int]:
    train_days = int(settings.get("walk_forward_train_days", "45") or 45)
    test_days = int(settings.get("walk_forward_test_days", "7") or 7)
    step_days = int(settings.get("walk_forward_step_days", "7") or 7)
    # Embargo after train (and purge before test) to avoid label overlap leakage.
    # Default 4h ≈ one intraday max hold, expressed in days.
    embargo_hours = float(settings.get("walk_forward_embargo_hours", "4") or 4)
    embargo_days = max(0.0, embargo_hours / 24.0)
    return train_days, test_days, step_days, embargo_days


def generate_windows(
    start: datetime,
    end: datetime,
    *,
    train_days: int | None = None,
    test_days: int | None = None,
    step_days: int | None = None,
    embargo_days: float | None = None,
) -> list[WalkForwardWindow]:
    td, vd, sd, ed = walk_forward_params()
    train_days = train_days or td
    test_days = test_days or vd
    step_days = step_days or sd
    embargo_days = ed if embargo_days is None else embargo_days
    windows: list[WalkForwardWindow] = []
    cursor = start
    while True:
        train_end = cursor + timedelta(days=train_days)
        embargo_delta = timedelta(days=float(embargo_days))
        # Purge: drop the last embargo window from usable train labels;
        # Embargo: gap between train_end and test_start.
        purged_train_end = train_end - embargo_delta if embargo_days else train_end
        test_start = train_end + embargo_delta
        test_end = test_start + timedelta(days=test_days)
        if purged_train_end <= cursor:
            cursor += timedelta(days=step_days)
            continue
        if test_end > end:
            break
        windows.append(
            WalkForwardWindow(
                cursor,
                purged_train_end,
                test_start,
                test_end,
                embargo_start=purged_train_end,
                embargo_end=test_start,
            )
        )
        cursor += timedelta(days=step_days)
    return windows
