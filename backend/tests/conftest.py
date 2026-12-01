import os
import tempfile
from datetime import time

import pytest

_tmp = tempfile.mkdtemp(prefix="tcms-test-")
os.environ.update({
    "DATABASE_URL": f"sqlite:///{_tmp}/test.db",
    "ENABLE_SCHEDULER": "false",
    "AI_PROVIDER": "openai",
    "OPENAI_API_KEY": "",
    "GEMINI_API_KEY": "",
    "SMTP_HOST": "",
    "UPLOAD_DIR": f"{_tmp}/uploads",
    "APP_ENV": "development",
    "SECRET_KEY": "test-secret-key-for-pytest-only-0123456789",
})

from fastapi.testclient import TestClient  # noqa: E402

from app.core.database import Base, engine  # noqa: E402
from app.core.ratelimit import limiter  # noqa: E402
from app.main import app  # noqa: E402

PASSWORD = "Secret123"


@pytest.fixture(autouse=True)
def fresh_db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    limiter.reset()
    limiter.enabled = False
    yield


@pytest.fixture
def client():
    # Same CSRF header the frontend sends on every request.
    with TestClient(app, headers={"X-Requested-With": "tcms"}) as c:
        yield c


def register(client, email="owner@alpha-clinic.com", clinic="Alpha Clinic"):
    r = client.post("/api/auth/register", json={
        "clinic_name": clinic, "clinic_type": "general", "owner_name": "Owner A", "email": email, "phone": "+923001234567",
        "address": "1 Main St", "password": PASSWORD, "timezone": "UTC", "currency": "USD"})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}, r.json()


def login(client, email, password=PASSWORD):
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def invite_and_accept(client, owner_h, email, role, name="Staff Member"):
    r = client.post("/api/staff/invite", headers=owner_h, json={"email": email, "full_name": name, "role": role})
    assert r.status_code == 201, r.text
    token = r.json()["invitation"]["dev_link"].split("token=")[1]
    r = client.post("/api/auth/accept-invite", json={"token": token, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def make_patient(client, h, first="Ahmed", phone="+923331112222"):
    r = client.post("/api/patients", headers=h, json={"first_name": first, "last_name": "Khan", "phone": phone, "gender": "male"})
    assert r.status_code == 201, r.text
    return r.json()


def make_doctor(client, h, name="Dr. Test", all_week=True):
    sched = [{"weekday": d, "start_time": "08:00", "end_time": "20:00"} for d in range(7)] if all_week else None
    r = client.post("/api/doctors", headers=h, json={"full_name": name, "specialization": "GP", "consultation_fee": 50,
                                                     **({"schedules": sched} if sched else {})})
    assert r.status_code == 201, r.text
    return r.json()


def future_slot(days=1, hh=10, mm=0):
    from datetime import date, timedelta
    d = date.today() + timedelta(days=days)
    return d.isoformat(), time(hh, mm).strftime("%H:%M")
