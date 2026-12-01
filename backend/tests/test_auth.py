from app.core.ratelimit import limiter
from tests.conftest import PASSWORD, login, register


def test_register_login_me_logout(client):
    h, data = register(client)
    assert data["user"]["role"] == "owner"
    assert data["clinic"]["name"] == "Alpha Clinic"
    assert data["subscription"]["plan"] == "free_trial"
    # Email isn't configured in tests → delivery reported honestly, dev link exposed outside production.
    assert data["verification"]["email_delivery"] == "not_configured"
    assert "dev_link" in data["verification"]

    me = client.get("/api/auth/me", headers=h)
    assert me.status_code == 200
    assert "patients.create" in me.json()["user"]["permissions"]

    assert client.post("/api/auth/logout", headers=h).status_code == 200
    # Session revoked → token no longer valid.
    assert client.get("/api/auth/me", headers=h).status_code == 401


def test_register_validation_and_duplicates(client):
    r = client.post("/api/auth/register", json={"clinic_name": "X", "owner_name": "", "email": "bad", "phone": "1", "address": "", "password": "short"})
    assert r.status_code == 422
    assert r.json()["errors"]
    register(client)
    r = client.post("/api/auth/register", json={"clinic_name": "Other", "clinic_type": "general", "owner_name": "Someone", "email": "owner@alpha-clinic.com",
                                                "phone": "+923001234567", "address": "Somewhere", "password": PASSWORD})
    assert r.status_code == 409


def test_weak_password_rejected(client):
    r = client.post("/api/auth/register", json={"clinic_name": "Clinic", "clinic_type": "general", "owner_name": "Owner", "email": "w@alpha-clinic.com",
                                                "phone": "+923001234567", "address": "Somewhere", "password": "allletters"})
    assert r.status_code == 422
    assert "number" in r.json()["detail"]


def test_wrong_password_and_lockout(client):
    register(client)
    for _ in range(5):
        r = client.post("/api/auth/login", json={"email": "owner@alpha-clinic.com", "password": "Wrong1234"})
        assert r.status_code == 401
    r = client.post("/api/auth/login", json={"email": "owner@alpha-clinic.com", "password": PASSWORD})
    assert r.status_code == 423
    assert "locked" in r.json()["detail"]


def test_refresh_rotates_token(client):
    register(client)
    r = client.post("/api/auth/login", json={"email": "owner@alpha-clinic.com", "password": PASSWORD, "remember_me": True})
    rt = r.json()["refresh_token"]
    r2 = client.post("/api/auth/refresh", json={"refresh_token": rt})
    assert r2.status_code == 200
    assert r2.json()["refresh_token"] != rt
    # Old refresh token is no longer usable.
    assert client.post("/api/auth/refresh", json={"refresh_token": rt}).status_code == 401


def test_forgot_and_reset_password(client):
    register(client)
    r = client.post("/api/auth/forgot-password", json={"email": "owner@alpha-clinic.com"})
    assert r.status_code == 200
    token = r.json()["dev_link"].split("token=")[1]
    # Unknown emails get the same generic response (no account enumeration).
    r_unknown = client.post("/api/auth/forgot-password", json={"email": "nobody@alpha-clinic.com"})
    assert r_unknown.json()["message"] == r.json()["message"]
    assert client.post("/api/auth/reset-password", json={"token": token, "password": "NewPass456"}).status_code == 200
    assert client.post("/api/auth/reset-password", json={"token": token, "password": "NewPass789"}).status_code == 400  # single use
    login(client, "owner@alpha-clinic.com", "NewPass456")


def test_verify_email(client):
    h, data = register(client)
    token = data["verification"]["dev_link"].split("token=")[1]
    assert client.post("/api/auth/verify-email", json={"token": token}).status_code == 200
    assert client.get("/api/auth/me", headers=h).json()["user"]["email_verified"] is True


def test_change_password(client):
    h, _ = register(client)
    r = client.post("/api/auth/change-password", headers=h, json={"current_password": "nope", "new_password": "Another123"})
    assert r.status_code == 400
    r = client.post("/api/auth/change-password", headers=h, json={"current_password": PASSWORD, "new_password": "Another123"})
    assert r.status_code == 200
    login(client, "owner@alpha-clinic.com", "Another123")


def test_csrf_header_required_for_cookie_auth(client):
    register(client)
    client.post("/api/auth/login", json={"email": "owner@alpha-clinic.com", "password": PASSWORD})  # sets cookies on the client
    # A cross-site form/fetch would carry the cookie but not our custom header.
    r = client.post("/api/patients", json={"first_name": "A", "phone": "+923331112222"}, headers={"X-Requested-With": ""})
    assert r.status_code == 403 and "CSRF" in r.json()["detail"]
    r = client.post("/api/patients", json={"first_name": "A", "phone": "+923331112222"}, headers={"X-Requested-With": "tcms"})
    assert r.status_code == 201


def test_login_rate_limit(client):
    limiter.enabled = True
    register(client)
    codes = [client.post("/api/auth/login", json={"email": "x@alpha-clinic.com", "password": "Whatever1"}).status_code for _ in range(12)]
    assert 429 in codes


def test_session_endpoint_never_401(client):
    client.cookies.clear()
    r = client.get("/api/auth/session")
    assert r.status_code == 200 and r.json() == {"authenticated": False, "can_refresh": False}
    h, _ = register(client)
    r = client.get("/api/auth/session", headers=h)
    assert r.status_code == 200 and r.json()["authenticated"] is True and r.json()["user"]["role"] == "owner"
