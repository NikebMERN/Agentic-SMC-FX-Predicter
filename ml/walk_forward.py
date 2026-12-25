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


# Less history than one full train + test window: use expanding windows instead, as long
# as the records cover this many days.
MIN_HISTORY_DAYS = 5
SHORT_HISTORY_FOLDS = 4
SHORT_HISTORY_TEST_RECORDS = 10


def count_records(window: WalkForwardWindow, dates: list[datetime]) -> tuple[int, int]:
    return (sum(1 for d in dates if window.train_start <= d < window.train_end),
            sum(1 for d in dates if window.test_start <= d < window.test_end))


def windows_for_dates(
    dates: list[datetime], *, min_train: int, min_test: int = 3,
) -> tuple[list[WalkForwardWindow], bool]:
    """Usable walk-forward windows for these records: (windows, short_history).

    Normal rolling windows when at least one holds enough records. Otherwise, when the
    history is still shorter than one such window, the model trains on the older records
    and is tested on the newer ones, in up to four steps. Tests always come after the
    training records, with the same purge + embargo gap between them.
    """
    ordered = sorted(dates)
    if len(ordered) < min_train + min_test:
        return [], False
    first, last = ordered[0], ordered[-1]
    rolling = [w for w in generate_windows(first, last)
               if (n := count_records(w, ordered))[0] >= min_train and n[1] >= min_test]
    if rolling:
        return rolling, False

    train_days, test_days, _step, embargo_days = walk_forward_params()
    span = last - first
    if span < timedelta(days=MIN_HISTORY_DAYS) or span >= timedelta(days=train_days + test_days + 2 * embargo_days):
        return [], False
    gap = timedelta(days=2 * embargo_days)
    start = next((i for i in range(int(len(ordered) * 0.6), len(ordered))
                  if sum(1 for d in ordered if d < ordered[i] - gap) >= min_train), None)
    if start is None or len(ordered) - start < min_test:
        return [], False
    remaining = len(ordered) - start
    folds = max(1, min(SHORT_HISTORY_FOLDS, remaining // SHORT_HISTORY_TEST_RECORDS))
    cuts = [ordered[start + remaining * k // folds] for k in range(folds)]
    ends = cuts[1:] + [last + timedelta(microseconds=1)]
    windows = [WalkForwardWindow(first, cut - gap, cut, end, embargo_start=cut - gap, embargo_end=cut)
               for cut, end in zip(cuts, ends)]
    windows = [w for w in windows if count_records(w, ordered)[1] >= min_test]
    return windows, bool(windows)
