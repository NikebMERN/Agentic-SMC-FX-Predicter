"""Model artifact persistence — champion/challenger registry layout.

Canonical layout:
  model/{SYMBOL}_{interval}/{version_id}.joblib
  model/{SYMBOL}_{interval}/{version_id}.cal.joblib
  model/{SYMBOL}_{interval}/{version_id}.meta.json

Legacy layout (still loadable):
  model/artifacts/{version_id}/model.joblib (+ calibrator, feature_names, metrics)
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime, timezone
from typing import Any

import joblib

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MODEL_ROOT = os.environ.get("MODEL_ARTIFACT_DIR", os.path.join(PROJECT_ROOT, "model"))
LEGACY_ARTIFACT_DIR = os.path.join(PROJECT_ROOT, "model", "artifacts")

STATUS_CHAMPION = "champion"
STATUS_CHALLENGER = "challenger"
STATUS_RETIRED = "retired"

# Accept legacy DB values during transition
STATUS_ALIASES = {
    "ACTIVE": STATUS_CHAMPION,
    "CANDIDATE": STATUS_CHALLENGER,
    "ARCHIVED": STATUS_RETIRED,
    "DISCARDED": STATUS_RETIRED,
    STATUS_CHAMPION: STATUS_CHAMPION,
    STATUS_CHALLENGER: STATUS_CHALLENGER,
    STATUS_RETIRED: STATUS_RETIRED,
}

CHAMPION_STATUSES = frozenset({STATUS_CHAMPION, "ACTIVE"})
CHALLENGER_STATUSES = frozenset({STATUS_CHALLENGER, "CANDIDATE"})
RETIRED_STATUSES = frozenset({STATUS_RETIRED, "ARCHIVED", "DISCARDED"})


def normalize_status(raw: str | None) -> str:
    key = (raw or STATUS_CHALLENGER).strip()
    return STATUS_ALIASES.get(key, STATUS_ALIASES.get(key.upper(), STATUS_CHALLENGER))


def pair_dir(symbol: str, interval: str) -> str:
    path = os.path.join(MODEL_ROOT, f"{symbol.upper()}_{interval}")
    os.makedirs(path, exist_ok=True)
    return path


def artifact_dir(version_id: int | str) -> str:
    """Legacy helper — kept for callers that still pass only version_id."""
    path = os.path.join(LEGACY_ARTIFACT_DIR, str(version_id))
    os.makedirs(path, exist_ok=True)
    return path


def _git_hash() -> str | None:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=PROJECT_ROOT,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return out.strip() or None
    except Exception:
        return None


def canonical_paths(symbol: str, interval: str, version_id: int | str) -> dict[str, str]:
    base = pair_dir(symbol, interval)
    vid = str(version_id)
    return {
        "model_path": os.path.join(base, f"{vid}.joblib"),
        "calibrator_path": os.path.join(base, f"{vid}.cal.joblib"),
        "meta_path": os.path.join(base, f"{vid}.meta.json"),
    }


def save_bundle(
    version_id: int | str,
    *,
    model,
    calibrator,
    feature_names: list[str],
    metrics: dict,
    symbol: str | None = None,
    interval: str | None = None,
    train_window: dict | None = None,
    extra_meta: dict | None = None,
) -> dict[str, str]:
    """Persist model + calibrator + metadata JSON.

    When symbol/interval are provided, uses the canonical pair layout.
    Otherwise falls back to legacy artifacts/{id}/ for compatibility.
    """
    meta: dict[str, Any] = {
        "version_id": version_id,
        "symbol": (symbol or "").upper() or None,
        "interval": interval,
        "feature_names": list(feature_names),
        "metrics": metrics,
        "train_window": train_window or {},
        "git_hash": _git_hash(),
        "saved_at": datetime.now(timezone.utc).isoformat(),
    }
    if extra_meta:
        meta.update(extra_meta)

    if symbol and interval:
        paths = canonical_paths(symbol, interval, version_id)
        _atomic_dump(model, paths["model_path"])
        _atomic_dump(calibrator, paths["calibrator_path"])
        with open(paths["meta_path"], "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=2, default=str)
        result = {
            "model_path": paths["model_path"],
            "calibrator_path": paths["calibrator_path"],
            "meta_path": paths["meta_path"],
            "feature_names_path": paths["meta_path"],
            "metrics_path": paths["meta_path"],
        }
        _sync_upload(result)
        return result

    # Legacy layout
    base = artifact_dir(version_id)
    model_path = os.path.join(base, "model.joblib")
    cal_path = os.path.join(base, "calibrator.joblib")
    names_path = os.path.join(base, "feature_names.json")
    metrics_path = os.path.join(base, "metrics.json")
    meta_path = os.path.join(base, "meta.json")
    _atomic_dump(model, model_path)
    _atomic_dump(calibrator, cal_path)
    with open(names_path, "w", encoding="utf-8") as fh:
        json.dump(feature_names, fh)
    with open(metrics_path, "w", encoding="utf-8") as fh:
        json.dump(metrics, fh)
    with open(meta_path, "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2, default=str)
    result = {
        "model_path": model_path,
        "calibrator_path": cal_path,
        "feature_names_path": names_path,
        "metrics_path": metrics_path,
        "meta_path": meta_path,
    }
    _sync_upload(result)
    return result


def load_bundle(
    version_id: int | str,
    *,
    symbol: str | None = None,
    interval: str | None = None,
    model_path: str | None = None,
) -> dict | None:
    """Load a bundle from canonical path, explicit path, object store, or legacy."""
    candidates: list[tuple[str | None, str | None, str | None]] = []
    if symbol and interval:
        paths = canonical_paths(symbol, interval, version_id)
        candidates.append((paths["model_path"], paths["calibrator_path"], paths["meta_path"]))
    if model_path:
        cal = model_path.replace(".joblib", ".cal.joblib") if model_path.endswith(".joblib") else None
        meta = model_path.replace(".joblib", ".meta.json") if model_path.endswith(".joblib") else None
        candidates.append((model_path, cal, meta))
    # Legacy
    legacy_base = os.path.join(LEGACY_ARTIFACT_DIR, str(version_id))
    candidates.append((
        os.path.join(legacy_base, "model.joblib"),
        os.path.join(legacy_base, "calibrator.joblib"),
        os.path.join(legacy_base, "meta.json"),
    ))

    for m_path, c_path, meta_path in candidates:
        if not m_path:
            continue
        _ensure_local_bundle(m_path, c_path, meta_path)
        if not os.path.exists(m_path):
            continue
        feature_names: list = []
        metrics: dict = {}
        meta: dict = {}
        if meta_path and os.path.exists(meta_path):
            with open(meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
            feature_names = list(meta.get("feature_names") or [])
            metrics = dict(meta.get("metrics") or {})
        else:
            # Legacy sidecars
            base = os.path.dirname(m_path)
            names_path = os.path.join(base, "feature_names.json")
            metrics_path = os.path.join(base, "metrics.json")
            if os.path.exists(names_path):
                with open(names_path, encoding="utf-8") as fh:
                    feature_names = json.load(fh)
            if os.path.exists(metrics_path):
                with open(metrics_path, encoding="utf-8") as fh:
                    metrics = json.load(fh)
        return {
            "model": joblib.load(m_path),
            "calibrator": joblib.load(c_path) if c_path and os.path.exists(c_path) else None,
            "feature_names": feature_names,
            "metrics": metrics,
            "meta": meta,
            "model_path": m_path,
            "calibrator_path": c_path if c_path and os.path.exists(c_path) else None,
            "meta_path": meta_path if meta_path and os.path.exists(meta_path) else None,
        }
    return None


def load_champion_bundle(symbol: str, interval: str, version_id: int | str, model_path: str | None = None) -> dict | None:
    return load_bundle(version_id, symbol=symbol, interval=interval, model_path=model_path)


def _sync_upload(paths: dict[str, str]) -> None:
    """Copy the files to the S3 bucket when one is configured, else to the database."""
    files = list(dict.fromkeys(p for p in (
        paths.get("model_path"),
        paths.get("calibrator_path"),
        paths.get("meta_path"),
        paths.get("feature_names_path"),
        paths.get("metrics_path"),
    ) if p))
    for attempt in range(2):
        try:
            from ml.artifact_store import artifact_store_enabled, upload_files
            if artifact_store_enabled():
                upload_files(files)
            else:
                from ml.model_files import save_files
                save_files(files)
            return
        except Exception:
            # The model still works from this disk, but the next deploy would lose it.
            from utils.logger import get_logger
            get_logger("ml.model_registry").exception(
                "Could not store the model files (attempt %s of 2)", attempt + 1)


def _ensure_local_bundle(model_path: str | None, cal_path: str | None, meta_path: str | None) -> None:
    files = [p for p in (model_path, cal_path, meta_path) if p]
    if all(os.path.exists(p) for p in files):
        return
    try:
        from ml.artifact_store import artifact_store_enabled, ensure_local
        if artifact_store_enabled():
            ensure_local(files)
        else:
            from ml.model_files import restore_files
            restore_files(files)
    except Exception as exc:
        from utils.logger import get_logger
        get_logger("ml.model_registry").warning("Could not restore the model files: %s", exc)


def _atomic_dump(obj, path: str) -> None:
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    for attempt in range(5):
        tmp = os.path.join(directory, f".{os.path.basename(path)}.{os.getpid()}.{attempt}.tmp")
        try:
            joblib.dump(obj, tmp)
            os.replace(tmp, path)
            return
        except OSError:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            time.sleep(0.15 * (attempt + 1))
