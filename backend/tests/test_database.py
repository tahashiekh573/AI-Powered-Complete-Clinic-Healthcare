"""Database explorer: owners see every table of their own clinic only, secrets are masked, others are refused."""
from tests.conftest import invite_and_accept, make_patient, register


def test_owner_browses_all_tables_scoped_and_masked(client):
    a, _ = register(client)
    b, _ = register(client, email="owner@beta-clinic.com", clinic="Beta Clinic")
    make_patient(client, a, first="Alpha")
    make_patient(client, b, first="Beta", phone="+923339998888")

    r = client.get("/api/database/tables", headers=a)
    assert r.status_code == 200, r.text
    tables = {t["name"]: t for t in r.json()["tables"]}
    assert {"patients", "users", "clinics", "appointments", "invoices", "invoice_items"} <= set(tables)
    assert tables["patients"]["rows"] == 1 and tables["clinics"]["rows"] == 1

    r = client.get("/api/database/tables/patients", headers=a)
    names = [p["first_name"] for p in r.json()["items"]]
    assert names == ["Alpha"]  # never Beta Clinic's patient

    r = client.get("/api/database/tables/patients?q=Beta", headers=a)
    assert r.json()["total"] == 0

    users = client.get("/api/database/tables/users", headers=a).json()
    assert all(u["password_hash"] == "••••••" for u in users["items"])
    assert next(c for c in users["columns"] if c["name"] == "password_hash")["masked"]

    csv = client.get("/api/database/tables/users/export.csv", headers=a)
    assert csv.status_code == 200 and "$2b$" not in csv.text and "owner@alpha-clinic.com" in csv.text

    assert client.get("/api/database/tables/nope", headers=a).status_code == 404


def test_staff_cannot_browse_database(client):
    owner, _ = register(client)
    admin = invite_and_accept(client, owner, "admin@alpha-clinic.com", "admin")
    doctor = invite_and_accept(client, owner, "doc@alpha-clinic.com", "doctor")
    for h in (admin, doctor):
        assert client.get("/api/database/tables", headers=h).status_code == 403
