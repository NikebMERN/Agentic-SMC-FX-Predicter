# tests/test_pair_ranking.py
from datetime import datetime, timezone

from services.pair_ranking import market_closed, open_sessions, rank_pairs

PAIRS = ["USDETB", "AUDNZD", "EURUSD", "GBPUSD", "USDJPY", "EURGBP"]
# Tuesday 14:00 UTC = London/New York overlap, New York kill zone (09:00 NY)
OVERLAP = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc)
# Saturday
WEEKEND = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def test_sessions_and_weekend():
    assert {"london", "new_york"} <= open_sessions(OVERLAP)
    assert market_closed(WEEKEND) and not market_closed(OVERLAP)


def test_alphabetic():
    assert rank_pairs(PAIRS, "alphabetic", now=OVERLAP, live_prices={})["pairs"] == sorted(PAIRS)


def test_tradeable_puts_liquid_open_pairs_first_and_exotics_last():
    live = {
        "EURUSD": {"spread_pips": 1.0, "spread_bps": 0.1, "tradeable": True},
        "GBPUSD": {"spread_pips": 1.5, "spread_bps": 0.12, "tradeable": True},
        "USDETB": {"spread_pips": 900, "spread_bps": 80.0, "tradeable": True},
        "AUDNZD": {"spread_pips": 3.0, "spread_bps": 2.7, "tradeable": True},
    }
    order = rank_pairs(PAIRS, "tradeable", now=OVERLAP, live_prices=live)["pairs"]
    assert order[0] == "EURUSD"
    assert order[-1] == "USDETB"
    assert order.index("GBPUSD") < order.index("AUDNZD")


def test_halted_pair_scores_zero():
    live = {"EURUSD": {"spread_pips": 1.0, "spread_bps": 0.1, "tradeable": False}}
    detail = {d["symbol"]: d for d in rank_pairs(PAIRS, "tradeable", now=OVERLAP, live_prices=live)["details"]}
    assert detail["EURUSD"]["score"] == 0 and detail["EURUSD"]["status"] == "halted"


def test_weekend_everything_closed():
    ranked = rank_pairs(PAIRS, "tradeable", now=WEEKEND, live_prices={})
    assert ranked["market_closed"] is True
    assert all(d["score"] == 0 and d["status"] == "closed" for d in ranked["details"])


def test_majors_and_spread_sorts():
    majors = rank_pairs(PAIRS, "majors", now=OVERLAP, live_prices={})["pairs"]
    assert majors[:3] == ["EURUSD", "GBPUSD", "USDJPY"]
    live = {"GBPUSD": {"spread_pips": 0.5, "spread_bps": 0.04, "tradeable": True},
            "EURUSD": {"spread_pips": 1.0, "spread_bps": 0.1, "tradeable": True}}
    spread = rank_pairs(PAIRS, "spread", now=OVERLAP, live_prices=live)["pairs"]
    assert spread[:2] == ["GBPUSD", "EURUSD"]  # unknown spreads go last


def test_pairs_endpoint_default_and_unknown_sort(initialized_db, monkeypatch):
    monkeypatch.setattr("services.market_pricing.get_live_prices", lambda symbols: {})
    from app import app
    client = app.test_client()
    body = client.get("/pairs?sort=bogus").get_json()
    assert body["sort"] == "tradeable"
    assert "alphabetic" in body["sort_methods"]
    assert len(body["pairs"]) == len(body["details"]) > 0
