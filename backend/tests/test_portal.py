"""Patient portal: sign-up, directory, doctor profile, booking, isolation between patients and documents."""
from datetime import date, timedelta

from tests.conftest import PASSWORD, make_doctor, register

TOMORROW = (date.today() + timedelta(days=1)).isoformat()


def portal_signup(client, email="ali@patient.pk", name="Ali Raza"):
    r = client.post("/api/portal/auth/register", json={"full_name": name, "email": email, "phone": "03001234567",
                                                       "password": PASSWORD, "gender": "male", "city": "Lahore"})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_signup_login_and_token_separation(client):
    staff, _ = register(client)
    pt = portal_signup(client)
    assert client.post("/api/portal/auth/register", json={"full_name": "X Y", "email": "ali@patient.pk", "phone": "03001234567",
                                                          "password": PASSWORD}).status_code == 409
    assert client.post("/api/portal/auth/register", json={"full_name": "X Y", "email": "weak@patient.pk", "phone": "03001234567",
                                                          "password": "password"}).status_code == 422
    assert client.post("/api/portal/auth/login", json={"email": "ali@patient.pk", "password": "wrong-pass1"}).status_code == 401
    r = client.post("/api/portal/auth/login", json={"email": "ALI@patient.pk", "password": PASSWORD})
    assert r.status_code == 200 and r.json()["account"]["full_name"] == "Ali Raza"
    # a patient token never works on staff endpoints, and a staff token never works on the portal
    assert client.get("/api/patients", headers=pt).status_code == 401
    assert client.get("/api/portal/clinics", headers=staff).status_code == 401
    client.cookies.clear()
    assert client.get("/api/portal/auth/session").json() == {"authenticated": False, "account": None}


def test_directory_profile_booking_and_staff_view(client):
    staff, _ = register(client)
    doc = make_doctor(client, staff, name="Dr. Amna Iqbal")
    pt = portal_signup(client)

    clinics = client.get("/api/portal/clinics", headers=pt).json()["clinics"]
    assert [c["name"] for c in clinics] == ["Alpha Clinic"] and clinics[0]["doctors_count"] == 1
    slug = clinics[0]["slug"]
    detail = client.get(f"/api/portal/clinics/{slug}", headers=pt).json()
    assert detail["doctors"][0]["full_name"] == "Dr. Amna Iqbal"
    assert "email" not in detail["doctors"][0] and "phone" not in detail["doctors"][0]  # private contact details stay private

    prof = client.get(f"/api/portal/doctors/{doc['id']}", headers=pt).json()
    assert prof["schedule"] and prof["next_available"] and prof["clinic"]["slug"] == slug
    slots = client.get(f"/api/portal/doctors/{doc['id']}/slots", headers=pt, params={"day": TOMORROW}).json()["slots"]
    assert any(s["start"] == "10:00" and s["available"] for s in slots)

    r = client.post("/api/portal/appointments", headers=pt, json={"doctor_id": doc["id"], "date": TOMORROW, "start": "10:00",
                                                                   "reason": "Fever"})
    assert r.status_code == 201, r.text
    appt = r.json()
    assert appt["status"] == "pending" and appt["source"] == "portal" and appt["can_cancel"] and appt["reference"].startswith("APT-")

    # same slot again -> double booking prevented
    again = client.post("/api/portal/appointments", headers=pt, json={"doctor_id": doc["id"], "date": TOMORROW, "start": "10:00"})
    assert again.status_code == 409

    # the clinic sees the booking (with a patient record created for the portal account) and gets notified
    rows = client.get("/api/appointments", headers=staff).json()["items"]
    assert rows[0]["source"] == "portal" and rows[0]["patient_name"] == "Ali Raza"
    assert client.get("/api/notifications", headers=staff).json()["unread"] >= 1

    # second booking reuses the same clinic patient record
    client.post("/api/portal/appointments", headers=pt, json={"doctor_id": doc["id"], "date": TOMORROW, "start": "11:00"})
    pats = client.get("/api/patients", headers=staff, params={"q": "Ali"}).json()["items"]
    assert len(pats) == 1

    mine = client.get("/api/portal/appointments", headers=pt).json()
    assert len(mine["upcoming"]) == 2
    slip = client.get(f"/api/portal/appointments/{appt['id']}/slip", headers=pt)
    assert slip.status_code == 200 and slip.content.startswith(b"%PDF")

    r = client.post(f"/api/portal/appointments/{appt['id']}/cancel", headers=pt, json={"reason": "Feeling better"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert client.post(f"/api/portal/appointments/{appt['id']}/cancel", headers=pt, json={"reason": "again"}).status_code == 409


def test_patients_cannot_see_each_other(client):
    staff, _ = register(client)
    doc = make_doctor(client, staff)
    ali = portal_signup(client)
    sara = portal_signup(client, email="sara@patient.pk", name="Sara Khan")
    appt = client.post("/api/portal/appointments", headers=ali, json={"doctor_id": doc["id"], "date": TOMORROW, "start": "09:00"}).json()
    assert client.get("/api/portal/appointments", headers=sara).json() == {"upcoming": [], "past": []}
    assert client.get(f"/api/portal/appointments/{appt['id']}/slip", headers=sara).status_code == 404
    assert client.post(f"/api/portal/appointments/{appt['id']}/cancel", headers=sara, json={"reason": "hack"}).status_code == 404

    # bills: the clinic invoices Ali; only Ali sees it and can download the receipt
    pid = client.get("/api/patients", headers=staff, params={"q": "Ali"}).json()["items"][0]["id"]
    inv = client.post("/api/billing/invoices", headers=staff, json={"patient_id": pid, "items": [{"description": "Consultation",
                                                                                                  "unit_price": 4500}]}).json()
    pay = client.post(f"/api/billing/invoices/{inv['id']}/payments", headers=staff,
                      json={"amount": 4500, "method": "jazzcash", "reference": "TID 998877"}).json()["payment"]
    bills = client.get("/api/portal/invoices", headers=ali).json()
    assert bills["invoices"][0]["status"] == "paid" and bills["invoices"][0]["payments"][0]["method"] == "JazzCash"
    assert client.get("/api/portal/invoices", headers=sara).json()["invoices"] == []
    rec = client.get(f"/api/portal/payments/{pay['id']}/receipt", headers=ali)
    assert rec.status_code == 200 and rec.content.startswith(b"%PDF")
    assert client.get(f"/api/portal/payments/{pay['id']}/receipt", headers=sara).status_code == 404
    assert client.get(f"/api/portal/invoices/{inv['id']}/pdf", headers=sara).status_code == 404


def test_clinic_can_hide_from_portal_or_stop_online_booking(client):
    staff, _ = register(client)
    doc = make_doctor(client, staff)
    pt = portal_signup(client)
    cfg = {"listed": True, "online_booking": False, "about": "Family clinic"}
    assert client.put("/api/settings/portal", headers=staff, json=cfg).status_code == 200
    r = client.post("/api/portal/appointments", headers=pt, json={"doctor_id": doc["id"], "date": TOMORROW, "start": "10:00"})
    assert r.status_code == 409 and "online bookings" in r.json()["detail"]
    assert client.put("/api/settings/portal", headers=staff, json={**cfg, "listed": False}).status_code == 200
    assert client.get("/api/portal/clinics", headers=pt).json()["clinics"] == []
    assert client.get(f"/api/portal/doctors/{doc['id']}", headers=pt).status_code == 404


def test_amount_in_words():
    from app.services.pdf import amount_in_words
    assert amount_in_words(4500, "PKR") == "Rupees Four Thousand Five Hundred Only"
    assert amount_in_words(1250.5, "USD") == "US Dollars One Thousand Two Hundred Fifty and Fifty Cents Only"
