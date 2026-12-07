"""Load config.yaml with env-secret overrides only for keys/URLs."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_PATH = _ROOT / "config.yaml"


@lru_cache(maxsize=4)
def load_config(path: str | None = None) -> dict[str, Any]:
    cfg_path = Path(path) if path else _DEFAULT_PATH
    if not cfg_path.exists():
        return {}
    with cfg_path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    # Env overrides for news provider selection only (not secrets in yaml)
    if os.getenv("NEWS_PROVIDER"):
        data.setdefault("news", {})["provider"] = os.getenv("NEWS_PROVIDER")
    return data


def reset_config_cache() -> None:
    load_config.cache_clear()


def get_section(name: str, default: dict | None = None) -> dict[str, Any]:
    cfg = load_config()
    section = cfg.get(name)
    if isinstance(section, dict):
        return section
    return dict(default or {})
