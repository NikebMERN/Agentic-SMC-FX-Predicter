"""Which markets a meta-model learns from: currencies, gold, or both together.

One pair rarely collects enough setups for a model of its own, so records are pooled.
A pooled model is stored under its scope's symbol (ModelVersion.symbol).
"""
from __future__ import annotations

CURRENCY, GOLD, BOTH = "currency", "gold", "both"
SCOPES = (CURRENCY, GOLD, BOTH)

SCOPE_SYMBOL = {CURRENCY: "FX", GOLD: "XAUUSD", BOTH: "ALL"}
SCOPE_PREFIX = {CURRENCY: "FX", GOLD: "XAU", BOTH: "MIX"}
SCOPE_LABEL = {CURRENCY: "Currencies", GOLD: "Gold (XAUUSD)", BOTH: "Currencies + gold"}

# A "both" model needs at least this many records from each side to deserve the name.
MIN_BOTH_SIDE_RECORDS = 10


def market_of(symbol: str) -> str:
    """currency or gold, for a traded pair."""
    return GOLD if (symbol or "").upper().startswith("XAU") else CURRENCY


def scope_of_model(model_symbol: str) -> str:
    """Scope of a stored model; older one-pair models count by their own market."""
    symbol = (model_symbol or "").upper()
    return BOTH if symbol == SCOPE_SYMBOL[BOTH] else market_of(symbol)


def scopes_for_pairs(pairs) -> set[str]:
    """Scopes whose models learn from these pairs."""
    return {market_of(p) for p in pairs} | {BOTH}


def serving_symbols(symbol: str) -> list[str]:
    """Model symbols that can score this pair, most specific first."""
    symbol = symbol.upper()
    return list(dict.fromkeys([symbol, SCOPE_SYMBOL[market_of(symbol)], SCOPE_SYMBOL[BOTH]]))


def model_label(model_symbol: str) -> str:
    symbol = (model_symbol or "").upper()
    for scope, stored in SCOPE_SYMBOL.items():
        if symbol == stored:
            return SCOPE_LABEL[scope]
    return symbol


def default_model_name(version_id: int, model_symbol: str) -> str:
    """FX-Model 1.0 / XAU-Model 1.0 / MIX-Model 1.0"""
    position = max(int(version_id) - 1, 0)
    return f"{SCOPE_PREFIX[scope_of_model(model_symbol)]}-Model {position // 10 + 1}.{position % 10}"
