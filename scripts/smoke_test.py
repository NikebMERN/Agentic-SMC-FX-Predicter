"""Check a deployed SmartFlow instance end to end (read-only: creates nothing, costs no quota).

Usage:
    python scripts/smoke_test.py https://smartflow-api.onrender.com
    python scripts/smoke_test.py https://smartflow-api.onrender.com --login     # also signs in

--login reads SMOKE_EMAIL and SMOKE_PASSWORD from the environment (never from the command
line, so they stay out of shell history) and checks /me, the pair list and a live candle.
Exit code 0 = everything passed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

RESULTS: list[tuple[bool, str, str]] = []


def call(base: str, path: str, *, token: str | None = None, body: dict | None = None,
         timeout: float = 30) -> tuple[int, dict | str]:
    req = urllib.request.Request(base.rstrip("/") + path, method="POST" if body is not None else "GET")
    req.add_header("User-Agent", "smartflow-smoke-test")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    data = None
    if body is not None:
        req.add_header("Content-Type", "application/json")
        data = json.dumps(body).encode()
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as res:
            raw = res.read().decode("utf-8", "replace")
            status = res.status
    except urllib.error.HTTPError as exc:
        raw, status = exc.read().decode("utf-8", "replace"), exc.code
    except Exception as exc:  # network error, DNS, timeout
        return 0, str(exc)
    try:
        return status, json.loads(raw)
    except json.JSONDecodeError:
        return status, raw


def check(ok: bool, name: str, detail: str = "") -> bool:
    RESULTS.append((ok, name, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{' - ' + detail if detail else ''}")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("base_url")
    ap.add_argument("--login", action="store_true")
    args = ap.parse_args()
    base = args.base_url

    status, body = call(base, "/healthz")
    check(status == 200, "API is up (/healthz)", f"HTTP {status}")

    status, body = call(base, "/readyz")
    db = body.get("database") if isinstance(body, dict) else None
    check(status == 200, "Ready: database and Redis reachable (/readyz)",
          f"HTTP {status} {json.dumps(body)[:200] if status != 200 else ''}".strip())
    if isinstance(db, dict) and db.get("latency_ms") is not None:
        print(f"       database latency {db['latency_ms']} ms")

    status, body = call(base, "/pairs")
    pairs = body.get("pairs") if isinstance(body, dict) else body
    names = {p.get("symbol") if isinstance(p, dict) else p for p in (pairs or [])}
    check(status == 200 and len(names) > 20, "Pair list loads", f"{len(names)} pairs")
    check("XAUUSD" in names, "XAUUSD is in the pair list")
    check(not any(isinstance(n, str) and len(n) != 6 for n in names), "No cut-off pair entries")

    for path, label in (("/app/", "User website (/app/)"), ("/admin/", "Admin panel (/admin/)")):
        status, body = call(base, path)
        check(status == 200 and isinstance(body, str) and "<div id=\"root\"" in body, label, f"HTTP {status}")

    if args.login:
        email, password = os.getenv("SMOKE_EMAIL"), os.getenv("SMOKE_PASSWORD")
        if not email or not password:
            check(False, "Login", "set SMOKE_EMAIL and SMOKE_PASSWORD in the environment first")
        else:
            status, body = call(base, "/login", body={"email": email, "password": password})
            token = body.get("token") if isinstance(body, dict) else None
            if check(status == 200 and bool(token), "Login", f"HTTP {status}"):
                status, me = call(base, "/me", token=token)
                check(status == 200, "Profile (/me)", f"HTTP {status}")
                started = time.time()
                status, candles = call(base, "/api/market/candles/EURUSD?interval=1min&count=3", token=token)
                got = candles.get("candles") if isinstance(candles, dict) else None
                check(status == 200 and bool(got) and not candles.get("stale"), "Live price data (OANDA key works)",
                      f"HTTP {status}, {len(got or [])} candles in {time.time() - started:.1f}s")
                status, wallet = call(base, "/my/wallet", token=token)
                check(status == 200, "Paper wallet (/my/wallet)", f"HTTP {status}")

    failed = [r for r in RESULTS if not r[0]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
