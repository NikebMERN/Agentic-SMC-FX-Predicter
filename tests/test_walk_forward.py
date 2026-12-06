"""Tests for walk-forward windows."""
from datetime import datetime, timedelta

from ml.walk_forward import generate_windows


def test_generate_windows():
    start = datetime(2024, 1, 1)
    end = start + timedelta(days=120)
    windows = generate_windows(start, end, train_days=45, test_days=7, step_days=7, embargo_days=0)
    assert len(windows) >= 1
    assert windows[0].train_start == start


def test_generate_windows_with_embargo_gap():
    start = datetime(2024, 1, 1)
    end = start + timedelta(days=120)
    windows = generate_windows(
        start, end, train_days=45, test_days=7, step_days=7, embargo_days=4 / 24,
    )
    assert len(windows) >= 1
    w = windows[0]
    assert w.test_start > w.train_end
    assert w.embargo_start == w.train_end
    assert w.embargo_end == w.test_start
