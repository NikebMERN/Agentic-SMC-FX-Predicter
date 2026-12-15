# tests/test_quota_requests.py
"""Quota requests: user asks, admin approves/rejects, quota tops up, user is notified."""
from tests.helpers import auth, register_and_login


def test_request_approve_flow(client, admin_token, monkeypatch):
    sent = []
    monkeypatch.setattr("services.notifier.notify_user", lambda uid, text: sent.append((uid, text)) or True)
    u = register_and_login(client, admin_token, username="quotaflow", email="quotaflow@test.local",
                           password="quota-pass-123", quota=3)
    h = auth(u["token"])

    r = client.post("/my/quota-requests", headers=h, json={"amount": 25, "reason": "trial ended"})
    assert r.status_code == 201, r.get_json()
    req_id = r.get_json()["request"]["id"]

    dup = client.post("/my/quota-requests", headers=h, json={"amount": 5})
    assert dup.status_code == 409

    pending = client.get("/admin/api/quota-requests", headers=auth(admin_token)).get_json()["requests"]
    assert any(p["id"] == req_id and p["reason"] == "trial ended" for p in pending)

    ok = client.post(f"/admin/api/quota-requests/{req_id}/approve", headers=auth(admin_token),
                     json={"amount": 10, "note": "enjoy"})
    assert ok.status_code == 200, ok.get_json()
    assert ok.get_json()["request"]["granted_amount"] == 10

    mine = client.get("/my/quota-requests", headers=h).get_json()
    assert mine["signals_remaining"] == 13
    assert mine["requests"][0]["status"] == "approved"
    assert sent and "approved" in sent[-1][1]

    again = client.post(f"/admin/api/quota-requests/{req_id}/reject", headers=auth(admin_token), json={})
    assert again.status_code == 409


def test_request_validation_cancel_and_reject(client, admin_token, monkeypatch):
    monkeypatch.setattr("services.notifier.notify_user", lambda uid, text: True)
    u = register_and_login(client, admin_token, username="quotarej", email="quotarej@test.local",
                           password="quota-pass-123", quota=2)
    h = auth(u["token"])
    assert client.post("/my/quota-requests", headers=h, json={"amount": 0}).status_code == 400
    assert client.post("/my/quota-requests", headers=h, json={"amount": "lots"}).status_code == 400

    rid = client.post("/my/quota-requests", headers=h, json={"amount": 5}).get_json()["request"]["id"]
    assert client.post(f"/my/quota-requests/{rid}/cancel", headers=h).get_json()["request"]["status"] == "cancelled"

    rid = client.post("/my/quota-requests", headers=h, json={"amount": 5}).get_json()["request"]["id"]
    rej = client.post(f"/admin/api/quota-requests/{rid}/reject", headers=auth(admin_token), json={"note": "no"})
    assert rej.get_json()["request"]["status"] == "rejected"
    assert client.get("/my/quota-requests", headers=h).get_json()["signals_remaining"] == 2


def test_user_cannot_reach_admin_endpoints(client, admin_token):
    u = register_and_login(client, admin_token, username="quotanoadm", email="quotanoadm@test.local",
                           password="quota-pass-123")
    r = client.get("/admin/api/quota-requests", headers=auth(u["token"]))
    assert r.status_code in (401, 403)


def test_trading_profile_endpoint(client, admin_token):
    u = register_and_login(client, admin_token, username="tprof", email="tprof@test.local",
                           password="quota-pass-123")
    h = auth(u["token"])
    assert client.put("/my/trading-profile", headers=h, json={"risk_pct": 9}).status_code == 400
    r = client.put("/my/trading-profile", headers=h, json={"balance": 750, "risk_pct": 0.5}).get_json()
    assert r["balance"] == 750 and r["risk_pct"] == 0.5
