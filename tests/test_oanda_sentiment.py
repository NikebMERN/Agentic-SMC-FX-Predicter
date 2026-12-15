# tests/test_oanda_sentiment.py
"""OANDA position/order book: context only, honest when unavailable."""


def _book(price, buckets):
    return {"time": "2026-12-15T10:00:00Z", "price": str(price),
            "buckets": [{"price": str(p), "longCountPercent": str(l), "shortCountPercent": str(s)}
                        for p, l, s in buckets]}


def test_sentiment_summary(monkeypatch):
    from services import oanda_sentiment
    oanda_sentiment._cache.clear()
    monkeypatch.setattr("services.market_pricing._config", lambda: ("token", "host"))
    books = {
        "positionBook": _book(1.1000, [(1.0990, 30, 5), (1.1010, 40, 10), (1.2000, 5, 10)]),
        "orderBook": _book(1.1000, [(1.1005, 2, 8)]),
    }
    monkeypatch.setattr(oanda_sentiment, "_book", lambda kind, inst: books[kind])
    out = oanda_sentiment.get_sentiment("EURUSD")
    assert out["available"] and out["context_only"]
    assert out["positioning"]["long_pct"] == 75.0
    assert len(out["positioning"]["clusters_near_price"]) == 2  # 1.2000 is outside ±0.5 %
    assert "crowded long" in out["note"] and "does not change this signal" in out["note"]


def test_sentiment_unavailable_is_reported(monkeypatch):
    from services import oanda_sentiment
    oanda_sentiment._cache.clear()
    monkeypatch.setattr("services.market_pricing._config", lambda: ("token", "host"))

    def boom(kind, inst):
        raise RuntimeError("404 no book")

    monkeypatch.setattr(oanda_sentiment, "_book", boom)
    out = oanda_sentiment.get_sentiment("USDZAR")
    assert out["available"] is False
    assert "unavailable" in out["note"].lower() and "404" in out["note"]


def test_sentiment_not_configured():
    from services import oanda_sentiment
    oanda_sentiment._cache.clear()
    assert oanda_sentiment.get_sentiment("EURUSD")["available"] is False
