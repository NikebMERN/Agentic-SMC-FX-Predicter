"""Named SMC/ICT setup detectors."""
from core.patterns.catalog import SETUP_CATALOG, detect_all_setups, get_setup
from core.patterns.validity import validate_setup

__all__ = ["SETUP_CATALOG", "detect_all_setups", "get_setup", "validate_setup"]
