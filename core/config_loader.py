"""Load declarative defaults from config/config.yaml with env overrides."""
from __future__ import annotations

import os
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "config.yaml"


def _deep_merge(base: dict, overlay: dict) -> dict:
    out = deepcopy(base)
    for key, value in (overlay or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = deepcopy(value)
    return out


@lru_cache(maxsize=1)
def load_core_config(path: str | None = None) -> dict[str, Any]:
    cfg_path = Path(path) if path else _CONFIG_PATH
    if not cfg_path.exists():
        return {}
    with cfg_path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return data if isinstance(data, dict) else {}


def reload_core_config() -> dict[str, Any]:
    load_core_config.cache_clear()
    return load_core_config()


def setups_enabled(cfg: dict | None = None) -> bool:
    cfg = cfg or load_core_config()
    flag = (cfg.get("setups") or {}).get("feature_flag", "CORE_SETUPS_ENABLED")
    env = os.getenv(str(flag), "").strip().lower()
    if env in {"0", "false", "no", "off"}:
        return False
    if env in {"1", "true", "yes", "on"}:
        return True
    return bool((cfg.get("setups") or {}).get("enabled", True))


def section(name: str, cfg: dict | None = None) -> dict[str, Any]:
    cfg = cfg or load_core_config()
    raw = cfg.get(name) or {}
    return raw if isinstance(raw, dict) else {}
