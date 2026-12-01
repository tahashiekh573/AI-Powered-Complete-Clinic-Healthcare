"""Tenant isolation and role-based access control are enforced by the backend."""
from tests.conftest import future_slot, invite_and_accept, make_doctor, make_patient, register


def test_tenant_isolation(client):
    ha, _ = register(client, "a@alpha-clinic.com", "Alpha")
    hb, _ = register(client, "b@beta-clinic.com", "Beta")
    p = make_patient(client, ha)
    doc = make_doctor(client, ha)
    # Clinic B cannot see, edit, or reference clinic A's data.
    assert client.get(f"/api/patients/{p['id']}", headers=hb).status_code == 404
    assert client.put(f"/api/patients/{p['id']}", headers=hb, json={"first_name": "X", "phone": "+923331112222"}).status_code == 404
    assert client.get(f"/api/doctors/{doc['id']}", headers=hb).status_code == 404
    assert client.get("/api/patients", headers=hb).json()["total"] == 0
    d, t = future_slot()
    r = client.post("/api/appointments", headers=hb, json={"patient_id": p["id"], "doctor_id": doc["id"], "date": d, "time": t})
    assert r.status_code == 404
    pb = make_patient(client, hb, "Bina")
    r = client.post("/api/billing/invoices", headers=ha, json={"patient_id": pb["id"], "items": [{"description": "x", "unit_price": 1}]})
    assert r.status_code == 404


def test_receptionist_cannot_access_medical_records(client):
    owner, _ = register(client)
    rec = invite_and_accept(client, owner, "rec@alpha-clinic.com", "receptionist")
    p = make_patient(client, owner)
    r = client.post("/api/medical-records", headers=owner, json={"patient_id": p["id"], "title": "Visit note", "observations": "x"})
    assert r.status_code == 201
    rid = r.json()["id"]
    assert client.get("/api/medical-records", headers=rec).status_code == 403
    assert client.get(f"/api/medical-records/{rid}", headers=rec).status_code == 403
    # Clinical summary fields are stripped from patient payloads for non-clinical staff.
    body = client.get(f"/api/patients/{p['id']}", headers=rec).json()
    assert "allergies" not in body
    assert "allergies" in client.get(f"/api/patients/{p['id']}", headers=owner).json()


def test_accountant_cannot_register_patients_or_manage_staff(client):
    owner, _ = register(client)
    acc = invite_and_accept(client, owner, "acc@alpha-clinic.com", "accountant")
    assert client.post("/api/patients", headers=acc, json={"first_name": "A", "phone": "+923331112222"}).status_code == 403
    assert client.post("/api/staff/invite", headers=acc, json={"email": "z@alpha-clinic.com", "full_name": "Zed", "role": "nurse"}).status_code == 403
    assert client.get("/api/reports/revenue", headers=acc).status_code == 200


def test_permission_override_and_revocation(client):
    owner, _ = register(client)
    rec = invite_and_accept(client, owner, "rec@alpha-clinic.com", "receptionist")
    staff = client.get("/api/staff", headers=owner).json()["items"]
    rec_id = next(s["id"] for s in staff if s["email"] == "rec@alpha-clinic.com")
    r = client.put(f"/api/staff/{rec_id}/permissions", headers=owner, json={"extra_permissions": ["inventory.view"], "revoked_permissions": ["billing.manage"]})
    assert r.status_code == 200
    assert client.get("/api/inventory/items", headers=rec).status_code == 200
    p = make_patient(client, owner)
    r = client.post("/api/billing/invoices", headers=rec, json={"patient_id": p["id"], "items": [{"description": "x", "unit_price": 1}]})
    assert r.status_code == 403


def test_deactivated_user_is_signed_out(client):
    owner, _ = register(client)
    nurse = invite_and_accept(client, owner, "n@alpha-clinic.com", "nurse")
    nid = next(s["id"] for s in client.get("/api/staff", headers=owner).json()["items"] if s["email"] == "n@alpha-clinic.com")
    assert client.post(f"/api/staff/{nid}/status", headers=owner, json={"status": "inactive"}).status_code == 200
    assert client.get("/api/auth/me", headers=nurse).status_code in (401, 403)


def test_cannot_modify_owner(client):
    owner, data = register(client)
    admin = invite_and_accept(client, owner, "ad@alpha-clinic.com", "admin")
    oid = data["user"]["id"]
    assert client.post(f"/api/staff/{oid}/status", headers=admin, json={"status": "inactive"}).status_code == 403


def test_medical_record_access_is_audited(client):
    owner, _ = register(client)
    p = make_patient(client, owner)
    rid = client.post("/api/medical-records", headers=owner, json={"patient_id": p["id"], "title": "Visit"}).json()["id"]
    client.get(f"/api/medical-records/{rid}", headers=owner)
    actions = [a["action"] for a in client.get("/api/audit-logs", headers=owner).json()["items"]]
    assert "medical_record.viewed" in actions and "medical_record.created" in actions


def test_upload_rejects_disguised_files(client):
    owner, _ = register(client)
    p = make_patient(client, owner)
    r = client.post(f"/api/patients/{p['id']}/documents", headers=owner, data={"title": "ID", "category": "identity"},
                    files={"file": ("evil.pdf", b"<script>alert(1)</script>", "application/pdf")})
    assert r.status_code == 415
    r = client.post(f"/api/patients/{p['id']}/documents", headers=owner, data={"title": "ID", "category": "identity"},
                    files={"file": ("id.pdf", b"%PDF-1.4 test", "application/pdf")})
    assert r.status_code == 201
    dl = client.get(r.json()["download_url"], headers=owner)
    assert dl.status_code == 200 and dl.content.startswith(b"%PDF")
