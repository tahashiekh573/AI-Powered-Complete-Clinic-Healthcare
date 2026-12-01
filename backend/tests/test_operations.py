from tests.conftest import future_slot, make_doctor, make_patient, register


def book(client, h, p, doc, d, t, **kw):
    return client.post("/api/appointments", headers=h, json={"patient_id": p["id"], "doctor_id": doc["id"], "date": d, "time": t,
                                                             "duration_minutes": 30, **kw})


def test_patient_crud_search_and_duplicates(client):
    h, _ = register(client)
    p = make_patient(client, h)
    assert p["patient_code"] == "PT-000001"
    r = client.post("/api/patients", headers=h, json={"first_name": "Ahmed", "phone": "+923331112222"})
    assert r.status_code == 409  # duplicate detection
    r = client.post("/api/patients", headers=h, json={"first_name": "Ahmed", "phone": "+923331112222", "allow_duplicate": True})
    assert r.status_code == 201
    make_patient(client, h, "Sara", "+923009998888")
    res = client.get("/api/patients", headers=h, params={"search": "ahm"}).json()
    assert res["total"] == 2
    assert client.post("/api/patients", headers=h, json={"first_name": "X", "phone": "abc"}).status_code == 422
    assert client.post(f"/api/patients/{p['id']}/archive", headers=h).json()["status"] == "archived"
    assert client.get("/api/patients", headers=h, params={"status": "archived"}).json()["total"] == 1


def test_double_booking_prevented(client):
    h, _ = register(client)
    doc = make_doctor(client, h)
    p1, p2 = make_patient(client, h), make_patient(client, h, "Sara", "+923009998888")
    d, t = future_slot(hh=10)
    assert book(client, h, p1, doc, d, t).status_code == 201
    r = book(client, h, p2, doc, d, "10:15")
    assert r.status_code == 409 and "Double booking" in r.json()["detail"]
    assert book(client, h, p2, doc, d, "10:30").status_code == 201


def test_booking_outside_hours_and_past(client):
    h, _ = register(client)
    r = client.post("/api/doctors", headers=h, json={"full_name": "Dr. Nine", "schedules": [
        {"weekday": d, "start_time": "09:00", "end_time": "12:00"} for d in range(7)]})
    doc = r.json()
    p = make_patient(client, h)
    d, _ = future_slot()
    r = book(client, h, p, doc, d, "13:00")
    assert r.status_code == 409 and "not available" in r.json()["detail"]
    r = book(client, h, p, doc, "2020-01-01", "10:00")
    assert r.status_code == 422


def test_time_off_blocks_booking_and_slots(client):
    h, _ = register(client)
    doc = make_doctor(client, h)
    p = make_patient(client, h)
    d, _ = future_slot()
    client.post(f"/api/doctors/{doc['id']}/time-off", headers=h, json={"starts_at": f"{d}T09:00", "ends_at": f"{d}T12:00", "reason": "Conference"})
    r = book(client, h, p, doc, d, "10:00")
    assert r.status_code == 409 and "Conference" in r.json()["detail"]
    slots = client.get(f"/api/doctors/{doc['id']}/slots", headers=h, params={"day": d}).json()["slots"]
    assert any(s["reason"] == "time_off" for s in slots)
    assert any(s["available"] for s in slots)


def test_status_transitions_and_reschedule(client):
    h, _ = register(client)
    doc = make_doctor(client, h)
    p = make_patient(client, h)
    d, t = future_slot(hh=11)
    a = book(client, h, p, doc, d, t).json()
    assert client.post(f"/api/appointments/{a['id']}/status", headers=h, json={"status": "completed"}).status_code == 409
    assert client.post(f"/api/appointments/{a['id']}/status", headers=h, json={"status": "cancelled"}).status_code == 422  # reason required
    r = client.post(f"/api/appointments/{a['id']}/status", headers=h, json={"status": "confirmed"})
    assert r.json()["status"] == "confirmed"
    r = client.post(f"/api/appointments/{a['id']}/reschedule", headers=h, json={"date": d, "time": "15:00"})
    assert r.status_code == 200 and r.json()["starts_at"].endswith("15:00:00")
    assert any(e["event"] == "rescheduled" for e in r.json()["history"])
    r = client.post(f"/api/appointments/{a['id']}/status", headers=h, json={"status": "cancelled", "reason": "Patient travelling"})
    assert r.json()["status"] == "cancelled"
    # A cancelled slot is free again.
    p2 = make_patient(client, h, "Sara", "+923009998888")
    assert book(client, h, p2, doc, d, "15:00").status_code == 201


def test_walk_in_queue(client):
    h, _ = register(client)
    doc = make_doctor(client, h)
    r = client.post("/api/reception/walk-in", headers=h, json={"doctor_id": doc["id"], "new_patient": {"first_name": "Walk", "phone": "+923001110000"}})
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["status"] == "checked_in" and a["queue_number"] == 1
    q = client.get("/api/reception/queue", headers=h).json()
    assert q["stats"]["waiting"] == 1
    assert client.post(f"/api/reception/queue/{a['id']}/start", headers=h).json()["status"] == "in_progress"
    assert client.post(f"/api/reception/queue/{a['id']}/complete", headers=h).json()["status"] == "completed"


def test_billing_partial_payment_refund_and_pdf(client):
    h, _ = register(client)
    p = make_patient(client, h)
    r = client.post("/api/billing/invoices", headers=h, json={
        "patient_id": p["id"], "items": [{"description": "Consultation", "unit_price": 100, "quantity": 1},
                                         {"description": "ECG", "unit_price": 50, "quantity": 2}],
        "discount_type": "percent", "discount_value": 10, "tax_rate": 5})
    assert r.status_code == 201, r.text
    inv = r.json()
    assert inv["subtotal"] == 200 and inv["discount_amount"] == 20 and inv["tax_amount"] == 9 and inv["total"] == 189
    r = client.post(f"/api/billing/invoices/{inv['id']}/payments", headers=h, json={"amount": 500, "method": "cash"})
    assert r.status_code == 422  # more than balance
    r = client.post(f"/api/billing/invoices/{inv['id']}/payments", headers=h, json={"amount": 89, "method": "card", "reference": "4242424242424242"})
    assert r.status_code == 422  # full card number rejected
    r = client.post(f"/api/billing/invoices/{inv['id']}/payments", headers=h, json={"amount": 89, "method": "card", "reference": "last4 4242"})
    assert r.json()["invoice"]["status"] == "partially_paid" and r.json()["invoice"]["balance"] == 100
    r = client.post(f"/api/billing/invoices/{inv['id']}/payments", headers=h, json={"amount": 100, "method": "cash"})
    assert r.json()["invoice"]["status"] == "paid"
    assert client.put(f"/api/billing/invoices/{inv['id']}", headers=h, json={"patient_id": p["id"], "items": [{"description": "x", "unit_price": 1}]}).status_code == 409
    r = client.post(f"/api/billing/invoices/{inv['id']}/refunds", headers=h, json={"amount": 189, "method": "cash", "reason": "Duplicate"})
    assert r.json()["invoice"]["status"] == "refunded"
    s = client.get("/api/billing/summary", headers=h).json()
    assert s["total_revenue"] == 0 and s["paid_amount"] == 189
    pdf = client.get(f"/api/billing/invoices/{inv['id']}/pdf", headers=h)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


def test_dashboard_and_reports(client):
    h, _ = register(client)
    doc = make_doctor(client, h)
    p = make_patient(client, h)
    d, t = future_slot()
    book(client, h, p, doc, d, t)
    dash = client.get("/api/dashboard", headers=h, params={"range": "30d"}).json()
    assert dash["stats"]["total_patients"] == 1 and dash["stats"]["upcoming_appointments"] == 1
    assert client.get("/api/dashboard", headers=h, params={"range": "custom"}).status_code == 422
    for rtype in ["appointments", "patients", "doctor_performance", "revenue", "payments", "cancellations", "no_shows", "service_usage", "inventory"]:
        r = client.get(f"/api/reports/{rtype}", headers=h, params={"range": "month"})
        assert r.status_code == 200, (rtype, r.text)
    csv = client.get("/api/reports/patients", headers=h, params={"range": "month", "format": "csv"})
    assert csv.status_code == 200 and "Patient ID" in csv.text
    pdf = client.get("/api/reports/appointments", headers=h, params={"range": "30d", "format": "pdf"})
    assert pdf.content.startswith(b"%PDF")


def test_ai_reports_not_configured_honestly(client):
    h, _ = register(client)
    st = client.get("/api/ai/status", headers=h, params={"page": "/patients"}).json()
    assert st["configured"] is False and st["setup_message"]
    r = client.post("/api/ai/chat", headers=h, json={"message": "Show me today's appointments"})
    assert r.status_code == 503 and "OPENAI_API_KEY" in r.json()["detail"]
    assert client.get("/api/ai/conversations", headers=h).json() == []  # nothing fake stored


def test_notifications_not_configured_tracked(client):
    h, _ = register(client)
    doc = make_doctor(client, h)
    r = client.post("/api/patients", headers=h, json={"first_name": "Mail", "phone": "+923331112222", "email": "mail@mailbox.com"})
    d, t = future_slot()
    book(client, h, r.json(), doc, d, t)
    from app.core.database import SessionLocal
    from app.services.messaging import process_queue
    with SessionLocal() as db:
        process_queue(db)
    logs = client.get("/api/notifications/deliveries", headers=h).json()
    assert logs["total"] >= 1
    assert all(m["status"] == "not_configured" for m in logs["items"])  # never reported as sent


def test_plan_limits(client):
    h, _ = register(client)
    for i in range(3):
        make_doctor(client, h, f"Dr. {i}", all_week=False)
    r = client.post("/api/doctors", headers=h, json={"full_name": "Dr. Four"})
    assert r.status_code == 402 and "plan" in r.json()["detail"]
    up = client.post("/api/subscription/upgrade", headers=h, json={"plan": "professional"})
    assert up.status_code == 503 and "no charge" in up.json()["detail"]


def test_inventory_and_tasks(client):
    h, _ = register(client)
    it = client.post("/api/inventory/items", headers=h, json={"name": "Gloves", "reorder_level": 5, "initial_quantity": 10, "unit_cost": 2}).json()
    r = client.post(f"/api/inventory/items/{it['id']}/movements", headers=h, json={"movement_type": "usage", "quantity": 20})
    assert r.status_code == 422
    r = client.post(f"/api/inventory/items/{it['id']}/movements", headers=h, json={"movement_type": "usage", "quantity": 6})
    assert r.json()["item"]["is_low"] is True
    from app.services.scheduler import tick
    tick()
    assert any("Low stock" in n["title"] for n in client.get("/api/notifications", headers=h).json()["items"])
    t = client.post("/api/tasks", headers=h, json={"title": "Call supplier", "priority": "high"}).json()
    r = client.post(f"/api/tasks/{t['id']}/status", headers=h, json={"status": "done"})
    assert r.json()["status"] == "done" and len(r.json()["history"]) == 2


def test_settings_update_and_export(client):
    h, _ = register(client)
    r = client.put("/api/settings/billing", headers=h, json={"tax_rate": 17, "tax_label": "GST", "invoice_prefix": "TCM",
                                                              "payment_methods": ["cash", "Card"], "invoice_footer": "Thanks"})
    assert r.status_code == 200 and r.json()["billing"]["payment_methods"] == ["cash", "card"]
    r = client.put("/api/settings/business_hours", headers=h, json={d: {"open": True, "start": "18:00", "end": "09:00"} for d in
                                                                     ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]})
    assert r.status_code == 422
    exp = client.get("/api/settings/export", headers=h)
    assert exp.status_code == 200 and "password_hash" not in exp.text


def test_dashboard_every_range(client):
    h, _ = register(client)
    for rng in ["today", "yesterday", "7d", "30d", "month", "last_month", "year"]:
        r = client.get("/api/dashboard", headers=h, params={"range": rng})
        assert r.status_code == 200, (rng, r.text)
    r = client.get("/api/reports/appointments", headers=h, params={"range": "today"})
    assert r.status_code == 200


def test_gemini_provider_setup_message(client, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "AI_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    h, _ = register(client)
    st = client.get("/api/ai/status", headers=h).json()
    assert st["configured"] is False and st["provider"] == "Google Gemini" and "GEMINI_API_KEY" in st["setup_message"]
    r = client.post("/api/ai/chat", headers=h, json={"message": "hi"})
    assert r.status_code == 503 and "GEMINI_API_KEY" in r.json()["detail"]
    assert settings.ai_base_url and "generativelanguage.googleapis.com" in settings.ai_base_url


def test_pakistani_wallet_payment_methods(client):
    h, _ = register(client)
    me = client.get("/api/auth/me", headers=h).json()
    for m in ["cash", "card", "bank_transfer", "jazzcash", "easypaisa", "sadapay", "nayapay"]:
        assert m in me["clinic"]["payment_methods"]
    client.put("/api/settings/billing", headers=h, json={"tax_rate": 0, "tax_label": "GST", "invoice_prefix": "INV",
               "payment_methods": ["cash", "jazzcash", "easypaisa", "sadapay", "nayapay"], "payment_instructions": "JazzCash: 0300-1234567"})
    p = make_patient(client, h)
    inv = client.post("/api/billing/invoices", headers=h, json={"patient_id": p["id"], "items": [{"description": "Consultation", "unit_price": 4000}]}).json()
    for m, amt in [("jazzcash", 1000), ("easypaisa", 1000), ("sadapay", 1000), ("nayapay", 1000)]:
        r = client.post(f"/api/billing/invoices/{inv['id']}/payments", headers=h, json={"amount": amt, "method": m, "reference": "TID 0123456789"})
        assert r.status_code == 201, r.text
    assert r.json()["invoice"]["status"] == "paid"
    assert client.post(f"/api/billing/invoices/{inv['id']}/payments", headers=h, json={"amount": 1, "method": "bitcoin"}).status_code in (409, 422)
    rec = client.get(f"/api/billing/payments/{r.json()['payment']['id']}/receipt", headers=h)
    assert rec.content.startswith(b"%PDF")
    rep = client.get("/api/reports/payments", headers=h, params={"range": "today"}).json()
    assert any("NayaPay" in str(row) for row in rep["rows"])
