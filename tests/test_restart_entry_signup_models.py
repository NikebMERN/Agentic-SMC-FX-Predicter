"""Admin restart modes, the "I entered" form, email verification / one trial, model choice."""
import uuid
from datetime import datetime

import pytest

from db.models import ModelVersion, User, UserFeedback, WalletPosition
from db.session import SessionLocal
from tests.helpers import auth, register_and_login
from tests.test_paper_wallet import _review


# ---------------- admin restart ----------------

def _immediate_timer(monkeypatch):
    monkeypatch.setattr("threading.Timer", lambda delay, fn: type("T", (), {"start": lambda self: fn()})())


def test_restart_in_single_service_worker_exits_the_worker(client, admin_token, monkeypatch):
    import os
    import signal

    import services.runtime_monitor as rm

    h = auth(admin_token)
    for var in ("SYSTEM_RESTART_WEBHOOK", "RENDER_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(rm, "_local_restart_handler", None)
    monkeypatch.setattr(rm, "_gunicorn_worker", False)
    assert client.get("/admin/api/system/restart", headers=h).get_json()["available"] is False

    rm.register_gunicorn_worker()
    try:
        cap = client.get("/admin/api/system/restart", headers=h).get_json()
        assert cap["available"] is True and cap["mode"] == "worker"
        kills = []
        monkeypatch.setattr(os, "kill", lambda pid, sig: kills.append((pid, sig)))
        _immediate_timer(monkeypatch)
        res = client.post("/admin/api/system/restart", headers=h, json={"service": "all", "confirmation": "RESTART all"})
        assert res.status_code == 202 and res.get_json()["mode"] == "worker"
        assert kills == [(os.getpid(), signal.SIGTERM)]
    finally:
        rm.register_gunicorn_worker(False)


def test_restart_through_render_api(client, admin_token, monkeypatch):
    import services.runtime_monitor as rm

    monkeypatch.delenv("SYSTEM_RESTART_WEBHOOK", raising=False)
    monkeypatch.setenv("RENDER_API_KEY", "rnd_test")
    monkeypatch.setenv("RENDER_SERVICE_ID", "srv-123")
    calls = []

    class Resp:
        def __init__(self, ok):
            self.ok, self.status_code = ok, 202 if ok else 401

    answers = iter([Resp(True), Resp(False)])
    monkeypatch.setattr(rm.requests, "post", lambda url, **kw: calls.append((url, kw["headers"]["Authorization"])) or next(answers))
    h = auth(admin_token)
    assert client.get("/admin/api/system/restart", headers=h).get_json()["mode"] == "render"
    ok = client.post("/admin/api/system/restart", headers=h, json={"service": "all", "confirmation": "RESTART all"})
    assert ok.status_code == 202 and calls[0] == ("https://api.render.com/v1/services/srv-123/restart", "Bearer rnd_test")
    bad = client.post("/admin/api/system/restart", headers=h, json={"service": "all", "confirmation": "RESTART all"})
    assert bad.status_code == 502 and "RENDER_API_KEY" in bad.get_json()["error"]


# ---------------- "I entered" with own levels and wallet size ----------------

def _wallet_user(client, admin_token, name, balance=1000):
    body = register_and_login(client, admin_token, username=name, email=f"{name}@test.local", password="Passw0rd!xyz")
    client.put("/my/trading-profile", headers=auth(body["token"]), json={"balance": balance, "risk_pct": 1})
    return body["user_id"], body["token"]


def test_entry_plan_suggests_our_lot(client, admin_token):
    uid, token = _wallet_user(client, admin_token, "entryplan")
    rid = _review(uid)
    plan = client.get(f"/my/reviews/{rid}/entry-plan", headers=auth(token)).get_json()
    assert plan["side"] == "BUY" and plan["entry"] == 1.1 and plan["balance"] == 1000
    assert plan["suggested"]["lot_size"] == 0.02 and plan["pip_value_per_lot_usd"] == 10
    _, other = _wallet_user(client, admin_token, "entryother")
    assert client.get(f"/my/reviews/{rid}/entry-plan", headers=auth(other)).status_code == 404


def test_entered_with_own_lot_sl_tp_and_new_wallet_size(client, admin_token):
    uid, token = _wallet_user(client, admin_token, "entryown")
    rid = _review(uid)
    res = client.post(f"/my/reviews/{rid}/feedback", headers=auth(token), json={
        "feedback": "ENTERED", "kind": "trade_entry",
        "entry": {"levels": "own", "balance": 2500, "lot_size": 0.1, "entry": 1.1002, "stop_loss": 1.0982, "take_profit": 1.1062},
    })
    assert res.status_code == 200, res.get_json()
    assert "0.1 lots" in res.get_json()["message"]
    pos = client.get("/my/wallet", headers=auth(token)).get_json()
    assert pos["balance"] == 2500  # the wallet size from the form became the balance
    p = pos["open"][0]
    assert (p["lot_size"], p["entry"], p["stop_loss"], p["take_profit"], p["levels_source"]) == (0.1, 1.1002, 1.0982, 1.1062, "own")
    assert p["risk_amount"] == 20.0 and p["reward_amount"] == 60.0  # 20 pips / 60 pips x $1 per pip at 0.1 lots
    assert p["balance_at_entry"] == 2500


def test_entered_with_our_levels_uses_new_wallet_size(client, admin_token):
    uid, token = _wallet_user(client, admin_token, "entryai")
    rid = _review(uid)
    res = client.post(f"/my/reviews/{rid}/feedback", headers=auth(token), json={
        "feedback": "ENTERED", "kind": "trade_entry", "entry": {"levels": "ai", "balance": 5000},
    })
    assert res.status_code == 200, res.get_json()
    p = client.get("/my/wallet", headers=auth(token)).get_json()["open"][0]
    assert p["levels_source"] == "ai" and p["lot_size"] == 0.1  # 1% of $5000 over a 50-pip stop


@pytest.mark.parametrize("entry,error", [
    ({"levels": "own", "lot_size": 0.1, "entry": 1.1, "stop_loss": 1.12, "take_profit": 1.13}, "below the entry"),
    ({"levels": "own", "lot_size": 0, "entry": 1.1, "stop_loss": 1.09, "take_profit": 1.12}, "positive"),
    ({"levels": "own", "lot_size": 0.1}, "Enter your entry price"),
    ({"levels": "ai", "balance": -5}, "Wallet size"),
    ({"levels": "maybe"}, "levels"),
])
def test_invalid_entry_details_save_nothing(client, admin_token, entry, error):
    uid, token = _wallet_user(client, admin_token, f"entrybad{uuid.uuid4().hex[:4]}")
    rid = _review(uid)
    res = client.post(f"/my/reviews/{rid}/feedback", headers=auth(token),
                      json={"feedback": "ENTERED", "kind": "trade_entry", "entry": entry})
    assert res.status_code == 400 and error in res.get_json()["error"]
    db = SessionLocal()
    try:
        assert db.query(UserFeedback).filter(UserFeedback.prediction_id == rid).count() == 0
        assert db.query(WalletPosition).filter(WalletPosition.prediction_id == rid).count() == 0
    finally:
        db.close()


# ---------------- email verification and one free trial ----------------

@pytest.fixture
def roomy_ip(monkeypatch):
    """All test requests come from 127.0.0.1: lift the per-network cap unless a test sets it."""
    import services.email_verification as ev
    monkeypatch.setattr(ev, "TRIAL_MAX_PER_IP", 10_000)
    return ev


def _register(client, name, email=None, device=None):
    email = email or f"{name}_{uuid.uuid4().hex[:6]}@example.com"
    body = {"username": f"{name}_{uuid.uuid4().hex[:6]}", "email": email, "password": "Passw0rd!xyz"}
    if device:
        body["device_id"] = device
    return client.post("/register", json=body), email


def test_signup_needs_email_code_then_grants_trial(client, roomy_ip):
    res, email = _register(client, "verifyme")
    assert res.status_code == 201, res.get_json()
    body = res.get_json()
    assert body["needs_verification"] is True and body["signals_remaining"] == 0 and len(body["dev_code"]) == 6

    login = client.post("/login", json={"email": email, "password": "Passw0rd!xyz"})
    assert login.status_code == 403 and login.get_json()["status"] == "unverified"

    wrong = "000000" if body["dev_code"] != "000000" else "111111"
    assert client.post("/verify-email", json={"email": email, "code": wrong}).status_code == 400
    ok = client.post("/verify-email", json={"email": email.upper(), "code": body["dev_code"]})
    assert ok.status_code == 200, ok.get_json()
    assert ok.get_json()["trial_granted"] is True and ok.get_json()["signals_remaining"] == 5

    login = client.post("/login", json={"email": email.upper(), "password": "Passw0rd!xyz"})
    assert login.status_code == 200 and login.get_json()["signals_remaining"] == 5
    me = client.get("/me", headers=auth(login.get_json()["token"])).get_json()
    assert me["email_verified"] is True
    # the code cannot be used twice, and verifying again changes nothing
    again = client.post("/verify-email", json={"email": email, "code": body["dev_code"]}).get_json()
    assert "already verified" in again["message"]


def test_code_locks_after_too_many_wrong_attempts(client, roomy_ip):
    res, email = _register(client, "lockme")
    code = res.get_json()["dev_code"]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(roomy_ip.MAX_ATTEMPTS):
        client.post("/verify-email", json={"email": email, "code": wrong})
    locked = client.post("/verify-email", json={"email": email, "code": code})
    assert locked.status_code == 400 and "Too many" in locked.get_json()["error"]


def test_resend_has_a_cooldown_and_hides_unknown_emails(client, roomy_ip):
    res, email = _register(client, "resendme")
    assert res.status_code == 201
    assert client.post("/resend-verification", json={"email": email}).status_code == 429  # just sent
    unknown = client.post("/resend-verification", json={"email": "nobody-here@example.com"})
    assert unknown.status_code == 200 and "dev_code" not in unknown.get_json()


def test_same_mailbox_disguised_and_disposable_emails_are_refused(client, roomy_ip):
    base = f"jane.doe{uuid.uuid4().hex[:5]}"
    first, _ = _register(client, "gm1", email=f"{base}@gmail.com")
    assert first.status_code == 201
    for alias in (f"{base.replace('.', '')}@gmail.com", f"{base}+trial2@gmail.com", f"{base.upper()}@googlemail.com"):
        res, _ = _register(client, "gm2", email=alias)
        assert res.status_code == 400 and "already exists" in res.get_json()["error"], alias
    res, _ = _register(client, "temp", email=f"x{uuid.uuid4().hex[:6]}@mailinator.com")
    assert res.status_code == 400 and "Temporary" in res.get_json()["error"]
    res, _ = _register(client, "bad", email="not-an-email")
    assert res.status_code == 400


def _verify(client, res, email):
    return client.post("/verify-email", json={"email": email, "code": res.get_json()["dev_code"]}).get_json()


def test_second_account_on_same_device_gets_no_trial(client, roomy_ip):
    device = f"device-{uuid.uuid4()}"
    res, email = _register(client, "dev1", device=device)
    assert _verify(client, res, email)["trial_granted"] is True
    res, email = _register(client, "dev2", device=device)
    out = _verify(client, res, email)
    assert out["trial_granted"] is False and out["signals_remaining"] == 0
    login = client.post("/login", json={"email": email, "password": "Passw0rd!xyz"})
    assert login.status_code == 200  # the account works; it just has no free predictions


def test_trials_per_network_are_capped(client, roomy_ip, monkeypatch):
    from datetime import timedelta
    ev = roomy_ip
    res, email = _register(client, "net0")
    db = SessionLocal()
    try:
        ip_hash = db.query(User).filter(User.email == email).one().signup_ip_hash
        assert ip_hash and len(ip_hash) == 64  # stored hashed, never the raw IP
        recent = db.query(User).filter(User.signup_ip_hash == ip_hash, User.trial_granted_at.isnot(None),
                                       User.trial_granted_at >= datetime.utcnow() - timedelta(days=ev.TRIAL_IP_WINDOW_DAYS)).count()
    finally:
        db.close()
    monkeypatch.setattr(ev, "TRIAL_MAX_PER_IP", recent)
    assert _verify(client, res, email)["trial_granted"] is False


def test_production_refuses_signup_without_email_service(client, monkeypatch):
    import app as app_module
    from utils import mailer
    monkeypatch.setattr(app_module, "IS_DEVELOPMENT", False)
    monkeypatch.setattr(mailer, "is_configured", lambda: False)
    res, _ = _register(client, "prodnomail")
    assert res.status_code == 503


def test_verification_can_be_switched_off(client, roomy_ip, monkeypatch):
    monkeypatch.setenv("EMAIL_VERIFICATION_REQUIRED", "false")
    res, email = _register(client, "nocode")
    assert res.status_code == 201 and res.get_json()["needs_verification"] is False
    assert res.get_json()["signals_remaining"] == 5
    assert client.post("/login", json={"email": email, "password": "Passw0rd!xyz"}).status_code == 200


# ---------------- model choice ----------------

def _model(symbol, interval="5min", style="intraday", status="challenger"):
    db = SessionLocal()
    try:
        row = ModelVersion(symbol=symbol, interval=interval, trading_style=style, model_type="RANDOM_FOREST",
                           path="", status=status, training_record_count=120, win_rate=0.55)
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def test_user_can_list_and_pin_models(client, admin_token):
    from services.ml_service import model_choice_for, predict_with_version

    sym = f"T{uuid.uuid4().hex[:5].upper()}"
    old, new = _model(sym, status="retired"), _model(sym, status="champion")
    other = _model(f"{sym}X")
    body = register_and_login(client, admin_token, username="modelpick", email="modelpick@test.local", password="Passw0rd!xyz")
    h, uid = auth(body["token"]), body["user_id"]

    listed = client.get("/my/models", headers=h).get_json()
    group = next(g for g in listed["groups"] if g["key"] == f"{sym}|5min|intraday")
    assert [v["id"] for v in group["versions"]] == [new, old] and group["versions"][0]["is_champion"]
    assert listed["model_mode"] == "latest"

    bad = client.put("/my/preferences", headers=h, json={"model_mode": "pinned", "model_pins": {f"{sym}|5min|intraday": other}})
    assert bad.status_code == 400
    assert client.put("/my/preferences", headers=h, json={"model_mode": "magic"}).status_code == 400
    ok = client.put("/my/preferences", headers=h, json={"model_mode": "pinned", "model_pins": {f"{sym}|5min|intraday": old}})
    assert ok.status_code == 200, ok.get_json()
    assert model_choice_for(uid, sym, "5min", "intraday") == ("pinned", old)
    assert model_choice_for(uid, "EURUSD", "5min", "intraday") == ("latest", None)  # not pinned
    assert predict_with_version(old, {}, "EURUSD", "5min", "intraday") == (None, None)  # wrong pair

    client.put("/my/preferences", headers=h, json={"model_mode": "rules"})
    assert model_choice_for(uid, sym, "5min", "intraday") == ("rules", None)
    assert model_choice_for(None, sym, "5min", "intraday") == ("latest", None)


def test_rules_only_choice_skips_the_model_in_analysis(client, admin_token, monkeypatch):
    import services.ml_service as ml

    body = register_and_login(client, admin_token, username="rulesonly", email="rulesonly@test.local", password="Passw0rd!xyz")
    client.put("/my/preferences", headers=auth(body["token"]), json={"model_mode": "rules"})
    called = []
    monkeypatch.setattr(ml, "predict_meta_quality", lambda *a, **k: called.append(1) or (0.9, 1))
    from engine.pipeline import predict_symbol
    try:
        result = predict_symbol("EURUSD", interval="60min", fetch=False, user_id=body["user_id"])
    except Exception as exc:  # no cached candles in this environment
        pytest.skip(f"no local market data: {exc}")
    assert called == [] and result["ml"]["model_choice"] == "rules"
