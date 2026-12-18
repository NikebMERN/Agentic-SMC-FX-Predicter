# tests/test_registration_no_approval.py
"""Registration needs no admin approval (only the email code); legacy pending accounts
are activated."""


def test_register_then_login_is_active(initialized_db):
    from app import app

    client = app.test_client()
    r = client.post("/register", json={
        "username": "noapprove", "email": "noapprove@test.local", "password": "Str0ng-pass-123",
    })
    assert r.status_code == 201
    code = r.get_json()["dev_code"]
    assert client.post("/verify-email", json={"email": "noapprove@test.local", "code": code}).status_code == 200
    r = client.post("/login", json={"email": "noapprove@test.local", "password": "Str0ng-pass-123"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["status"] == "active"
    assert body["signals_remaining"] > 0


def test_legacy_pending_user_activated_on_login(initialized_db):
    from datetime import datetime
    from db.models import User
    from db.session import SessionLocal
    from services.user_access import DEFAULT_SIGNALS_QUOTA
    from utils.security import hash_password
    from app import app

    db = SessionLocal()
    try:
        db.add(User(
            username="legacypending", email="legacypending@test.local",
            password_hash=hash_password("Str0ng-pass-123"),
            status="pending", is_active=False, signals_remaining=0,
            # migration 014 marks every account that existed before it as verified
            email_verified_at=datetime.utcnow(),
        ))
        db.commit()
    finally:
        db.close()

    r = app.test_client().post(
        "/login", json={"email": "legacypending@test.local", "password": "Str0ng-pass-123"},
    )
    assert r.status_code == 200
    assert r.get_json()["status"] == "active"
    assert r.get_json()["signals_remaining"] == DEFAULT_SIGNALS_QUOTA
