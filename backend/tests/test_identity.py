"""Cognito sign-in: tokens are verified properly, staff get admin rights, customers
see only their own bags, and the public board hides passenger surnames."""
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

POOL, CLIENT = "ap-south-1_TESTPOOL", "testclient123"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(sub="u-1", email="asha@example.com", name="Asha Rao", groups=None, key=KEY, aud=CLIENT,
          use="id", exp_in=3600, iss=None):
    now = int(time.time())
    claims = {"sub": sub, "email": email, "name": name, "aud": aud, "token_use": use, "iat": now, "exp": now + exp_in,
              "iss": iss or f"https://cognito-idp.ap-south-1.amazonaws.com/{POOL}"}
    if groups:
        claims["cognito:groups"] = groups
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


def bearer(t):
    return {"Authorization": f"Bearer {t}"}


@pytest.fixture
def app(monkeypatch):
    from app import auth, config as C, identity, simulator, store as S
    monkeypatch.setattr(C, "COGNITO_POOL_ID", POOL)
    monkeypatch.setattr(C, "COGNITO_CLIENT_ID", CLIENT)
    monkeypatch.setattr(C, "COGNITO_REGION", "ap-south-1")
    monkeypatch.setattr(identity, "_signing_key", lambda t: KEY.public_key())
    monkeypatch.setenv("ADMIN_KEY", "adm")
    monkeypatch.setenv("INGEST_KEY", "ing")
    monkeypatch.setattr(auth, "_cache", {})
    monkeypatch.setattr(S, "_store", S.MemoryStore())
    simulator.reset(running=True)
    from app.api import app as fastapi_app
    return TestClient(fastapi_app)


STAFF = token(sub="s-1", email="ops@example.com", name="Ops Lead", groups=["staff"])
CUST = token()
CUST2 = token(sub="u-2", email="ravi@example.com", name="Ravi Menon")


def test_bad_tokens_are_refused(app):
    bad = [token(key=OTHER_KEY), token(aud="someone-else"), token(use="access"), token(exp_in=-120),
           token(iss="https://evil.example.com/pool"), "not-a-jwt", ""]
    for t in bad:
        assert app.get("/api/me", headers=bearer(t)).status_code == 401
    assert app.get("/api/me").status_code == 401


def test_staff_token_has_admin_rights_customer_does_not(app):
    assert app.post("/api/admin/check", headers=bearer(STAFF)).status_code == 200
    assert app.post("/api/sim/step", headers=bearer(STAFF)).status_code == 200
    assert app.post("/api/admin/check", headers=bearer(CUST)).status_code == 401
    assert app.post("/api/sim/reset", headers=bearer(CUST)).status_code == 401
    assert app.post("/api/admin/check", headers={"X-Admin-Key": "adm"}).status_code == 200  # automation still works


def test_config_tells_the_browser_how_to_sign_in(app):
    body = app.get("/api/config").json()
    assert body["cognito"] == {"region": "ap-south-1", "userPoolId": POOL, "clientId": CLIENT}


def test_customer_books_a_trip_and_sees_only_their_own_bag(app):
    me = app.get("/api/me", headers=bearer(CUST)).json()
    assert me["role"] == "customer" and me["bags"] == [] and me["bookable"]
    fid = me["bookable"][0]["flight_id"]
    r = app.post("/api/me/trip", json={"flight_id": fid}, headers=bearer(CUST)).json()
    assert r["ok"] and r["flight_id"] == fid
    me = app.get("/api/me", headers=bearer(CUST)).json()
    assert [b["tag_id"] for b in me["bags"]] == [r["tag_id"]]
    bag = me["bags"][0]
    assert bag["passenger_name"] == "Asha Rao" and bag["stage"] == 0 and bag["steps"][-1] == "AIRCRAFT"
    # another customer sees nothing of it
    assert app.get("/api/me", headers=bearer(CUST2)).json()["bags"] == []
    # and cannot claim it, even with the right surname
    c = app.post("/api/me/claim", json={"tag_id": r["tag_id"], "surname": "Rao"}, headers=bearer(CUST2)).json()
    assert c["ok"] is False and "another account" in c["reason"]


def test_claim_needs_the_right_surname(app):
    for _ in range(12):
        app.post("/api/sim/step", headers=bearer(STAFF))
    bag = app.get("/api/dashboard", headers=bearer(STAFF)).json()["bags"][0]
    surname = bag["passenger_name"].split()[-1]
    wrong = app.post("/api/me/claim", json={"tag_id": bag["tag_id"], "surname": "Nobody"}, headers=bearer(CUST2)).json()
    assert wrong["ok"] is False
    ok = app.post("/api/me/claim", json={"tag_id": bag["tag_id"], "surname": surname.lower()}, headers=bearer(CUST2)).json()
    assert ok["ok"] is True
    assert [b["tag_id"] for b in app.get("/api/me", headers=bearer(CUST2)).json()["bags"]] == [bag["tag_id"]]


def test_trip_rejected_for_closed_or_unknown_flight(app):
    assert app.post("/api/me/trip", json={"flight_id": "ZZ-1"}, headers=bearer(CUST)).json()["ok"] is False
    fid = app.get("/api/dashboard").json()["flights"][0]["flight_id"]
    app.post(f"/api/flights/{fid}/close", headers=bearer(STAFF))
    r = app.post("/api/me/trip", json={"flight_id": fid}, headers=bearer(CUST)).json()
    assert r["ok"] is False and "closed" in r["reason"]
    assert app.post("/api/me/trip", json={"flight_id": "bad id"}, headers=bearer(CUST)).status_code == 422
    assert app.post("/api/me/trip", json={"flight_id": fid, "x": 1}, headers=bearer(CUST)).status_code == 422


def test_public_board_hides_surnames_staff_sees_them(app):
    for _ in range(12):
        app.post("/api/sim/step", headers=bearer(STAFF))
    staff_names = {b["passenger_name"] for b in app.get("/api/dashboard", headers=bearer(STAFF)).json()["bags"]}
    public_names = {b["passenger_name"] for b in app.get("/api/dashboard").json()["bags"]}
    assert any(len(n.split()[-1]) > 2 for n in staff_names)
    assert public_names and all(n.endswith(".") for n in public_names)
    cust_names = {b["passenger_name"] for b in app.get("/api/dashboard", headers=bearer(CUST)).json()["bags"]}
    assert all(n.endswith(".") for n in cust_names)  # a customer token is not staff


def test_email_alerts_switch_locally(app):
    r = app.post("/api/me/alerts", json={"enabled": True}, headers=bearer(CUST)).json()
    assert r["alerts_email"] is True
    assert app.get("/api/me", headers=bearer(CUST)).json()["alerts_email"] is True
    assert app.post("/api/me/alerts", json={"enabled": False}, headers=bearer(CUST)).json()["alerts_email"] is False


def test_accounts_survive_a_new_day(app):
    app.post("/api/me/alerts", json={"enabled": True}, headers=bearer(CUST))
    app.post("/api/sim/reset", headers=bearer(STAFF))
    assert app.get("/api/me", headers=bearer(CUST)).json()["alerts_email"] is True


class FakeIdp:
    def __init__(self):
        self.added, self.removed = [], []

    def admin_add_user_to_group(self, UserPoolId, Username, GroupName):
        self.added.append((Username, GroupName))

    def admin_remove_user_from_group(self, UserPoolId, Username, GroupName):
        self.removed.append((Username, GroupName))


@pytest.fixture
def idp(app, monkeypatch):
    from app import identity
    fake = FakeIdp()
    monkeypatch.setattr(identity, "_idp", lambda: fake)
    monkeypatch.setattr(identity, "_joined", set())
    monkeypatch.setenv("STAFF_CODE", "JOIN2026CODE")
    return fake


def test_staff_code_check_before_sign_up(app, idp):
    assert app.post("/api/staff/verify-code", json={"code": "JOIN2026CODE"}).json() == {"ok": True}
    assert app.post("/api/staff/verify-code", json={"code": "wrong-code"}).json() == {"ok": False}
    assert app.post("/api/staff/verify-code", json={"code": "x"}).status_code == 422


def test_join_staff_needs_sign_in_and_the_right_code(app, idp):
    new = token(sub="n-1", email="new@example.com", name="New Staff")
    assert app.post("/api/staff/join", json={"code": "JOIN2026CODE"}).status_code == 401
    assert app.post("/api/staff/join", json={"code": "nope-nope"}, headers=bearer(new)).status_code == 403
    assert idp.added == []
    r = app.post("/api/staff/join", json={"code": " JOIN2026CODE "}, headers=bearer(new))
    assert r.status_code == 200 and r.json()["ok"]
    assert idp.added == [("n-1", "staff")] and idp.removed == [("n-1", "passengers")]


def test_no_staff_code_configured_means_nobody_can_join(app, idp, monkeypatch):
    monkeypatch.delenv("STAFF_CODE")
    assert app.post("/api/staff/verify-code", json={"code": "anything1"}).json() == {"ok": False}


def test_passengers_are_put_in_the_passengers_group_once(app, idp, monkeypatch):
    from app import config as C
    monkeypatch.setattr(C, "MODE", "aws")
    from app import store as S
    monkeypatch.setattr(S, "_store", S.MemoryStore())
    from app import customers
    monkeypatch.setattr(customers, "view", lambda user: {"ok": True})
    app.get("/api/me", headers=bearer(CUST))
    app.get("/api/me", headers=bearer(CUST))
    assert idp.added == [("u-1", "passengers")]          # once, not on every refresh
    app.get("/api/me", headers=bearer(STAFF))
    assert ("s-1", "passengers") not in idp.added          # staff are never put there
