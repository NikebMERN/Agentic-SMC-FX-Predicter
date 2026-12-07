# batch_fetch.py
"""Refresh the CSVs for all supported pairs.

Data refresh only by default — models are trained by the scheduled
nightly/weekly jobs (or an explicit admin MANUAL retrain), never as a
side-effect of fetching candles.

Alpha Vantage's free tier allows ~5 requests/minute, hence the pause.
"""
import time

from engine.data import get_data
from utils.config import INTERVAL
from utils.logger import get_logger
from utils.settings import get_supported_pairs

log = get_logger("batch_fetch")

PAUSE_SECONDS = 15


def refresh_all(pairs=None, train: bool = False):
    """Fetch/cache candles for each pair.

    ``train`` is accepted for backward compatibility but ignored — use
    ``services.nightly_retrain.run_retrain`` to train the meta-model.
    """
    if train:
        log.warning(
            "refresh_all(train=True) is deprecated — training is scheduled "
            "(nightly/weekly) or triggered via run_retrain(MANUAL); skipping train"
        )
    pairs = pairs or get_supported_pairs()
    for symbol in pairs:
        log.info("=== Refreshing %s ===", symbol)
        try:
            df, source = get_data(symbol, INTERVAL, fetch=True)
            log.info("%s: %d candles (%s)", symbol, len(df), source)
        except Exception as exc:
            log.error("Refresh failed for %s: %s", symbol, exc)
        time.sleep(PAUSE_SECONDS)


if __name__ == "__main__":
    refresh_all()
