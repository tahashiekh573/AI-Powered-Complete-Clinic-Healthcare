"""Demo seed data — creates a clearly-labelled DEMO clinic (is_demo=True) plus a platform super admin.

Usage:
    python seed.py            # create demo data if missing
    python seed.py --reset    # delete the demo clinic and recreate it

All demo accounts use the password printed at the end. Never run this against a production database
with real patients unless you intend to add a demo tenant.
"""
import random
import sys
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import select

from app.core.database import SessionLocal
from app.core.permissions import Role
from app.core.security import hash_password
from app.models import (
    ActivityLog, Appointment, AppointmentEvent, Clinic, Department, Doctor, DoctorSchedule, InventoryItem, Invoice, InvoiceItem,
    MedicalRecord, Notification, Patient, PatientAccount, PatientNote, Payment, Service, StockMovement, Supplier, Task, User,
)
from app.models.base import utcnow
from app.services.clinic import clinic_now, new_trial_subscription
from app.services.messaging import ensure_default_templates
from app.services.scheduling import available_slots

DEMO_SLUG = "taha-demo-clinic"
PASSWORD = "Demo@12345"
SUPER_ADMIN_EMAIL = "superadmin@tahaclinic.demo"
PATIENT_EMAIL = "patient@demo.clinic"

# Extra fictional demo clinics so the patient portal directory has more than one choice.
EXTRA_CLINICS = [
    {"slug": "green-valley-family-hospital-demo", "name": "Green Valley Family Hospital", "type": "hospital", "city": "Islamabad",
     "address": "Plot 12, Street 7, F-8 Markaz", "phone": "+92 51 2200 4455", "email": "care@greenvalley.demo",
     "about": "A family hospital offering general medicine, women's health and children's care under one roof. (Demo clinic)",
     "doctors": [("Dr. Mehreen Aslam", "Gynecology", "Gynecologist", "MBBS, FCPS (Obs & Gynae)", 14, 3500, "female", "English, Urdu"),
                 ("Dr. Kashif Nawaz", "General Medicine", "Family Physician", "MBBS, MRCGP", 11, 2000, "male", "English, Urdu, Punjabi"),
                 ("Dr. Sobia Hashmi", "Pediatrics", "Child Specialist", "MBBS, FCPS (Paeds)", 7, 2500, "female", "English, Urdu"),
                 ("Dr. Hamid Farooq", "Cardiology", "Consultant Cardiologist", "MBBS, FCPS, FACC", 20, 5000, "male", "English, Urdu")]},
    {"slug": "sea-breeze-medical-centre-demo", "name": "Sea Breeze Medical Centre", "type": "multi_specialty", "city": "Karachi",
     "address": "Shop 4, Block 5, Clifton", "phone": "+92 21 3580 7788", "email": "hello@seabreeze.demo",
     "about": "Walk-in friendly medical centre for skin, teeth and bone & joint care. (Demo clinic)",
     "doctors": [("Dr. Rida Siddiqui", "Dermatology", "Consultant Dermatologist", "MBBS, FCPS (Derm)", 9, 3000, "female", "English, Urdu, Sindhi"),
                 ("Dr. Imran Baig", "Dentistry", "Dental Surgeon", "BDS, MSc (Orthodontics)", 12, 2500, "male", "English, Urdu"),
                 ("Dr. Junaid Abbasi", "Orthopedics", "Orthopedic Surgeon", "MBBS, FCPS (Ortho)", 16, 4000, "male", "English, Urdu")]},
]
rng = random.Random(42)

FIRST_M = ["Ahmed", "Ali", "Hassan", "Usman", "Bilal", "Hamza", "Omar", "Faisal", "Imran", "Kamran", "Zain", "Saad", "Tariq", "Junaid",
           "Danish", "Asad", "Fahad", "Shoaib", "Adnan", "Rizwan", "James", "Daniel", "Ibrahim", "Yusuf"]
FIRST_F = ["Ayesha", "Fatima", "Zainab", "Maryam", "Sana", "Hira", "Amna", "Mehwish", "Nida", "Sadia", "Rabia", "Iqra", "Komal", "Saba",
           "Anum", "Farah", "Sarah", "Emily", "Khadija", "Aliya"]
LAST = ["Khan", "Ahmed", "Ali", "Hussain", "Malik", "Sheikh", "Qureshi", "Butt", "Chaudhry", "Raza", "Siddiqui", "Iqbal", "Javed",
        "Aslam", "Mirza", "Abbasi", "Baig", "Farooq", "Hashmi", "Nawaz"]
CITIES = ["Lahore", "Karachi", "Islamabad", "Rawalpindi", "Faisalabad"]
REASONS = ["Fever and sore throat", "Routine check-up", "Follow-up visit", "Back pain", "Skin rash", "Chest discomfort review",
           "Blood pressure monitoring", "Tooth pain", "Child vaccination visit", "Knee pain", "Headache", "Diabetes review",
           "Seasonal allergies", "Annual physical", "Lab results discussion", "Prenatal check-up"]

DEPARTMENTS = [
    ("General Medicine", "Primary care and general consultations", "#0ea5e9",
     [("General Consultation", 2000, 20, True), ("Blood Pressure Check", 500, 10, False), ("ECG", 1500, 15, False)]),
    ("Cardiology", "Heart and vascular care", "#ef4444",
     [("Cardiology Consultation", 4500, 30, True), ("Echocardiogram", 6500, 30, False), ("Stress Test", 8000, 45, False)]),
    ("Dermatology", "Skin, hair and nail care", "#a855f7",
     [("Dermatology Consultation", 3500, 20, True), ("Skin Biopsy", 5000, 30, False), ("Chemical Peel", 7000, 45, False)]),
    ("Dentistry", "Dental and oral health", "#14b8a6",
     [("Dental Check-up", 2500, 30, True), ("Scaling & Polishing", 4000, 45, False), ("Tooth Filling", 5000, 45, False)]),
    ("Pediatrics", "Care for infants, children and adolescents", "#f59e0b",
     [("Pediatric Consultation", 3000, 20, True), ("Vaccination", 1500, 10, False)]),
    ("Orthopedics", "Bones, joints and muscles", "#22c55e",
     [("Orthopedic Consultation", 4000, 30, True), ("Physiotherapy Session", 3000, 45, False), ("Plaster Cast", 3500, 30, False)]),
    ("Gynecology", "Women's health", "#ec4899",
     [("Gynecology Consultation", 4000, 30, True), ("Ultrasound", 4500, 30, False)]),
]

DOCTORS = [
    ("Dr. Sara Ali", "General Medicine", "General Physician", "MBBS, FCPS (Medicine)", 12, 2500, "#0ea5e9", True, "sara.ali"),
    ("Dr. Usman Tariq", "Cardiology", "Cardiologist", "MBBS, FCPS (Cardiology)", 15, 4500, "#ef4444", True, "usman.tariq"),
    ("Dr. Hina Shah", "Dermatology", "Dermatologist", "MBBS, MCPS (Dermatology)", 8, 3500, "#a855f7", False, None),
    ("Dr. Bilal Khan", "Dentistry", "Dental Surgeon", "BDS, FCPS (Operative Dentistry)", 10, 2500, "#14b8a6", False, None),
    ("Dr. Ayesha Raza", "Pediatrics", "Pediatrician", "MBBS, DCH, FCPS (Paeds)", 9, 3000, "#f59e0b", False, None),
    ("Dr. Faisal Mirza", "Orthopedics", "Orthopedic Surgeon", "MBBS, FRCS (Ortho)", 18, 4000, "#22c55e", False, None),
]


def reset(db):
    from sqlalchemy import delete
    # Every tenant table has ON DELETE CASCADE on clinic_id, so a single core DELETE removes a tenant.
    slugs = [DEMO_SLUG] + [x["slug"] for x in EXTRA_CLINICS]
    ids = [c.id for c in db.execute(select(Clinic).where(Clinic.slug.in_(slugs))).scalars()]
    if ids:
        db.execute(delete(Clinic).where(Clinic.id.in_(ids)))
        print(f"Deleted {len(ids)} existing demo clinic(s).")
    db.execute(delete(PatientAccount).where(PatientAccount.email == PATIENT_EMAIL))
    db.commit()


def seed():
    db = SessionLocal()
    if "--reset" in sys.argv:
        reset(db)
    if db.execute(select(Clinic).where(Clinic.slug == DEMO_SLUG)).first():
        print("Demo clinic already exists. Use --reset to recreate it.")
        return

    if not db.execute(select(User).where(User.email == SUPER_ADMIN_EMAIL)).first():
        db.add(User(clinic_id=None, email=SUPER_ADMIN_EMAIL, full_name="Platform Super Admin", role=Role.SUPER_ADMIN.value,
                    password_hash=hash_password(PASSWORD), status="active", email_verified=True))

    clinic = Clinic(name="Taha Demo Clinic", slug=DEMO_SLUG, clinic_type="multi_specialty", email="hello@tahademoclinic.demo",
                    phone="+92 42 3500 1234", address="45-B Main Boulevard, Gulberg III", city="Lahore", country="Pakistan",
                    timezone="Asia/Karachi", currency="PKR", is_demo=True,
                    settings={"billing": {"tax_rate": 0.0, "tax_label": "GST", "invoice_prefix": "INV",
                                          "payment_methods": ["cash", "card", "bank_transfer", "jazzcash", "easypaisa", "sadapay", "nayapay"],
                                          "payment_instructions": "JazzCash / EasyPaisa: 0300-0000000 (Taha Demo Clinic)\n"
                                                                  "Bank: Demo Bank, IBAN PK00DEMO0000000000000000 (demo details, do not pay)",
                                          "invoice_footer": "Thank you for choosing Taha Demo Clinic. This is demo data."}})
    db.add(clinic)
    db.flush()
    sub = new_trial_subscription(clinic.id)
    sub.plan, sub.status = "professional", "active"
    sub.current_period_end = utcnow() + timedelta(days=30)
    db.add(sub)
    ensure_default_templates(db, clinic.id)
    pw = hash_password(PASSWORD)

    def mk_user(email, name, role, title="", dept=None):
        u = User(clinic_id=clinic.id, email=email, full_name=name, role=role, password_hash=pw, status="active", email_verified=True,
                 job_title=title, department_id=dept.id if dept else None, phone=f"+92 300 {rng.randint(1000000, 9999999)}",
                 last_login_at=utcnow() - timedelta(hours=rng.randint(1, 72)))
        db.add(u)
        db.flush()
        return u

    owner = mk_user("owner@demo.clinic", "Muhammad Taha", Role.OWNER.value, "Clinic Owner")
    admin = mk_user("admin@demo.clinic", "Nadia Hussain", Role.ADMIN.value, "Clinic Administrator")
    reception = mk_user("reception@demo.clinic", "Kiran Javed", Role.RECEPTIONIST.value, "Front Desk")
    nurse = mk_user("nurse@demo.clinic", "Rubina Akhtar", Role.NURSE.value, "Head Nurse")
    accountant = mk_user("accounts@demo.clinic", "Waqas Ahmed", Role.ACCOUNTANT.value, "Accountant")

    depts: dict[str, Department] = {}
    services: dict[str, list[Service]] = {}
    for name, desc, color, svcs in DEPARTMENTS:
        d = Department(clinic_id=clinic.id, name=name, description=desc, color=color)
        db.add(d)
        db.flush()
        depts[name] = d
        services[name] = []
        for sname, price, dur, consult in svcs:
            s = Service(clinic_id=clinic.id, department_id=d.id, name=sname, price=Decimal(price), duration_minutes=dur,
                        is_consultation=consult, code=sname[:3].upper() + str(rng.randint(10, 99)))
            db.add(s)
            services[name].append(s)
    nurse.department_id = depts["General Medicine"].id
    db.flush()

    doctors: list[Doctor] = []
    for name, dept, spec, qual, exp, fee, color, has_login, handle in DOCTORS:
        user = mk_user(f"{handle}@demo.clinic", name, Role.DOCTOR.value, spec, depts[dept]) if has_login else None
        d = Doctor(clinic_id=clinic.id, user_id=user.id if user else None, department_id=depts[dept].id, full_name=name,
                   email=f"{handle}@demo.clinic" if handle else "", phone=f"+92 321 {rng.randint(1000000, 9999999)}",
                   specialization=spec, qualifications=qual, experience_years=exp, consultation_fee=Decimal(fee), color=color,
                   slot_duration=30 if dept in ("Cardiology", "Orthopedics", "Gynecology", "Dentistry") else 20,
                   bio=f"{name} is a {spec.lower()} with {exp} years of experience. (Demo profile)", license_number=f"PMDC-{rng.randint(10000, 99999)}")
        days = [0, 1, 2, 3, 4, 5] if dept == "General Medicine" else rng.sample([0, 1, 2, 3, 4, 5], 4)
        for wd in sorted(days):
            if wd == 5:
                d.schedules.append(DoctorSchedule(weekday=wd, start_time=time(10), end_time=time(14)))
            else:
                d.schedules.append(DoctorSchedule(weekday=wd, start_time=time(9), end_time=time(13)))
                d.schedules.append(DoctorSchedule(weekday=wd, start_time=time(14), end_time=time(17)))
        db.add(d)
        doctors.append(d)
    db.flush()

    now_local = clinic_now(clinic)
    today = now_local.date()

    patients: list[Patient] = []
    names_used = set()
    for i in range(180):
        female = rng.random() < 0.48
        first = rng.choice(FIRST_F if female else FIRST_M)
        last = rng.choice(LAST)
        if (first, last) in names_used:
            last = rng.choice(LAST)
        names_used.add((first, last))
        age = rng.choice([rng.randint(1, 12), rng.randint(18, 45), rng.randint(46, 80)])
        dob = date(today.year - age, rng.randint(1, 12), rng.randint(1, 28))
        reg = today - timedelta(days=rng.choice([rng.randint(0, 60), rng.randint(60, 365)]))
        p = Patient(clinic_id=clinic.id, patient_code=f"PT-{i + 1:06d}", first_name=first, last_name=last, date_of_birth=dob,
                    gender="female" if female else "male", phone=f"+92 3{rng.randint(0, 4)}{rng.randint(0, 9)} {rng.randint(1000000, 9999999)}",
                    email=f"{first.lower()}.{last.lower()}{i}@example.com" if rng.random() < 0.7 else "",
                    address=f"House {rng.randint(1, 300)}, Street {rng.randint(1, 40)}", city=rng.choice(CITIES),
                    blood_group=rng.choice(["A+", "B+", "O+", "AB+", "A-", "O-", "B-", ""]),
                    emergency_contact_name=f"{rng.choice(FIRST_M + FIRST_F)} {last}", emergency_contact_phone=f"+92 300 {rng.randint(1000000, 9999999)}",
                    emergency_contact_relation=rng.choice(["Spouse", "Parent", "Sibling", "Child"]),
                    assigned_doctor_id=rng.choice(doctors).id if rng.random() < 0.6 else None, registered_at=reg,
                    allergies=rng.choice(["", "", "Penicillin", "Peanuts", "Dust", ""]),
                    chronic_conditions=rng.choice(["", "", "Hypertension", "Type 2 diabetes", "Asthma", ""]))
        p.created_at = datetime.combine(reg, time(rng.randint(9, 17), rng.randint(0, 59)))
        db.add(p)
        patients.append(p)
    clinic.patient_seq = len(patients)
    db.flush()

    # --- appointments: past 60 days (completed/cancelled/no-show), today (mixed live statuses), next 14 days (pending/confirmed)
    appts: list[Appointment] = []
    patient_busy: dict[int, list[tuple[datetime, datetime]]] = {}
    for d in doctors:
        dept_name = next(k for k, v in depts.items() if v.id == d.department_id)
        consult = next((s for s in services[dept_name] if s.is_consultation), None)
        for offset in range(-60, 15):
            day = today + timedelta(days=offset)
            windows = [(datetime.combine(day, s.start_time), datetime.combine(day, s.end_time)) for s in d.schedules if s.weekday == day.weekday()]
            if not windows:
                continue
            density = 0.4 if offset < 0 else (0.6 if offset == 0 else 0.3)
            for ws, we in windows:
                t = ws
                while t + timedelta(minutes=d.slot_duration) <= we:
                    end = t + timedelta(minutes=d.slot_duration)
                    if rng.random() < density:
                        p = rng.choice(patients)
                        if p.registered_at > day or any(a < end and b > t for a, b in patient_busy.get(p.id, [])):
                            t = end
                            continue
                        if offset < 0:
                            status = rng.choices(["completed", "cancelled", "no_show"], [0.82, 0.11, 0.07])[0]
                        elif offset == 0:
                            if end <= now_local - timedelta(minutes=30):
                                status = rng.choices(["completed", "no_show", "cancelled"], [0.85, 0.1, 0.05])[0]
                            elif t <= now_local:
                                status = rng.choice(["checked_in", "in_progress", "completed", "checked_in"])
                            else:
                                status = rng.choice(["confirmed", "pending", "confirmed"])
                        else:
                            status = rng.choices(["confirmed", "pending", "cancelled"], [0.55, 0.4, 0.05])[0]
                        svc = rng.choice(services[dept_name]) if rng.random() < 0.35 else consult
                        a = Appointment(clinic_id=clinic.id, patient_id=p.id, doctor_id=d.id, department_id=d.department_id,
                                        service_id=svc.id if svc else None, starts_at=t, ends_at=end, duration_minutes=d.slot_duration,
                                        appointment_type=rng.choices(["consultation", "follow_up", "check_up", "procedure"], [0.55, 0.25, 0.12, 0.08])[0],
                                        status=status, reason=rng.choice(REASONS), created_by_id=reception.id,
                                        cancellation_reason="Patient requested to cancel" if status == "cancelled" else "")
                        a.patient, a.doctor = p, d
                        a.created_at = datetime.combine(day - timedelta(days=rng.randint(0, 10)), time(10))
                        if status in ("checked_in", "in_progress", "completed") and offset == 0:
                            a.checked_in_at = utcnow() - timedelta(minutes=rng.randint(5, 50))
                        if status == "in_progress":
                            a.started_at = utcnow() - timedelta(minutes=rng.randint(1, 10))
                        if status == "completed":
                            a.completed_at = datetime.combine(day, end.time()) - timedelta(hours=5)
                        a.history.append(AppointmentEvent(user_id=reception.id, event="created", to_status="pending",
                                                          details=f"Booked for {t:%d %b %Y %H:%M}"))
                        db.add(a)
                        appts.append(a)
                        patient_busy.setdefault(p.id, []).append((t, end))
                    t = end
    db.flush()
    # Queue numbers for today's checked-in visits, ordered by check-in time.
    todays = sorted([a for a in appts if a.starts_at.date() == today and a.checked_in_at], key=lambda a: a.checked_in_at)
    for n, a in enumerate(todays, 1):
        a.queue_number = n
    # Only one in-progress consultation per doctor.
    seen = set()
    for a in [a for a in appts if a.status == "in_progress"]:
        if a.doctor_id in seen:
            a.status, a.started_at = "checked_in", None
        seen.add(a.doctor_id)

    # --- invoices & payments for completed visits
    inv_n = 0
    for a in [a for a in appts if a.status == "completed"]:
        inv_n += 1
        fee = Decimal(str(a.doctor.consultation_fee))
        inv = Invoice(clinic_id=clinic.id, invoice_number=f"INV-{a.starts_at.year}-{inv_n:05d}", patient_id=a.patient_id,
                      appointment_id=a.id, doctor_id=a.doctor_id, issue_date=a.starts_at.date(),
                      due_date=a.starts_at.date() + timedelta(days=7), status="unpaid", created_by_id=accountant.id, tax_rate=Decimal(0))
        inv.items.append(InvoiceItem(item_type="consultation", description=f"Consultation — {a.doctor.full_name}", quantity=Decimal(1),
                                     unit_price=fee, amount=fee))
        if a.service and not a.service.is_consultation:
            inv.items.append(InvoiceItem(item_type="service", service_id=a.service_id, description=a.service.name, quantity=Decimal(1),
                                         unit_price=Decimal(str(a.service.price)), amount=Decimal(str(a.service.price))))
        subtotal = sum(Decimal(str(i.amount)) for i in inv.items)
        disc = Decimal(0)
        if rng.random() < 0.12:
            inv.discount_type, inv.discount_value = "percent", Decimal(10)
            disc = (subtotal * Decimal("0.10")).quantize(Decimal("0.01"))
        inv.subtotal, inv.discount_amount, inv.tax_amount, inv.total = subtotal, disc, Decimal(0), subtotal - disc
        inv.created_at = datetime.combine(a.starts_at.date(), time(12))
        roll = rng.random()
        paid = Decimal(0)
        paid_at = datetime.combine(a.starts_at.date(), a.ends_at.time()) - timedelta(hours=5)
        if roll < 0.78:
            paid = inv.total
        elif roll < 0.9:
            paid = (inv.total / 2).quantize(Decimal("1"))
        if paid:
            inv.payments.append(Payment(clinic_id=clinic.id, kind="payment", amount=paid,
                                        method=rng.choices(["cash", "card", "bank_transfer", "jazzcash", "easypaisa", "sadapay", "nayapay"], [0.42, 0.2, 0.1, 0.1, 0.1, 0.04, 0.04])[0],
                                        reference="" if rng.random() < 0.6 else f"TXN{rng.randint(100000, 999999)}", paid_at=paid_at,
                                        recorded_by_id=reception.id))
        inv.amount_paid, inv.amount_refunded = paid, Decimal(0)
        inv.balance = inv.total - paid
        inv.status = "paid" if inv.balance <= 0 else ("partially_paid" if paid else "unpaid")
        inv.patient = a.patient
        db.add(inv)
    clinic.invoice_seq = inv_n
    db.flush()
    # One refunded invoice for realism.
    paid_invs = db.execute(select(Invoice).where(Invoice.clinic_id == clinic.id, Invoice.status == "paid")).scalars().all()
    if paid_invs:
        r = paid_invs[3]
        amt = Decimal(str(r.total))
        r.payments.append(Payment(clinic_id=clinic.id, kind="refund", amount=amt, method="cash", notes="Duplicate charge — demo refund",
                                  paid_at=utcnow() - timedelta(days=2), recorded_by_id=owner.id, authorized_by_id=owner.id))
        r.amount_refunded, r.status = amt, "refunded"

    # --- medical records for a subset of completed visits
    for a in [a for a in appts if a.status == "completed"][:60]:
        if rng.random() < 0.6:
            db.add(MedicalRecord(clinic_id=clinic.id, patient_id=a.patient_id, doctor_id=a.doctor_id, appointment_id=a.id,
                                 author_id=a.doctor.user_id or nurse.id, record_type="visit_note", visit_date=a.starts_at.date(),
                                 title=f"{a.appointment_type.replace('_', ' ').title()} — {a.reason}", chief_complaint=a.reason,
                                 observations="Patient alert and oriented. Demo clinical note for training purposes only.",
                                 assessment="(Demo) Clinician assessment recorded here.", plan="(Demo) Follow-up as advised by the doctor.",
                                 vitals={"blood_pressure": f"{rng.randint(110, 140)}/{rng.randint(70, 90)}", "pulse": rng.randint(62, 96),
                                         "temperature": round(rng.uniform(36.4, 38.2), 1), "weight": rng.randint(12, 95)},
                                 is_confidential=rng.random() < 0.05))
    for p in rng.sample(patients, 15):
        db.add(PatientNote(clinic_id=clinic.id, patient_id=p.id, author_id=reception.id,
                           body=rng.choice(["Prefers morning appointments.", "Requested SMS reminders only.", "Insurance card copy pending.",
                                            "Speaks Urdu and English.", "Called to confirm lab results timing."])))

    # --- inventory
    sup1 = Supplier(clinic_id=clinic.id, name="MediSupply Pvt Ltd", contact_person="Arif Hameed", phone="+92 42 111 222 333", email="orders@medisupply.demo")
    sup2 = Supplier(clinic_id=clinic.id, name="DentalCare Distributors", contact_person="Saima Noor", phone="+92 21 3456 7890", email="sales@dentalcare.demo")
    db.add_all([sup1, sup2])
    db.flush()
    stock = [("Disposable Syringes 5ml", "SYR-05", "consumable", "box", 18, 10, 850, sup1), ("Nitrile Gloves (M)", "GLV-M", "consumable", "box", 6, 10, 1200, sup1),
             ("Paracetamol 500mg", "MED-PCM", "medicine", "strip", 140, 50, 35, sup1), ("Surgical Masks", "MSK-01", "consumable", "box", 25, 15, 600, sup1),
             ("Alcohol Swabs", "SWB-01", "consumable", "box", 4, 8, 400, sup1), ("Digital Thermometer", "EQP-THM", "equipment", "unit", 7, 3, 1500, sup1),
             ("Dental Composite Kit", "DEN-CMP", "supply", "kit", 3, 4, 9500, sup2), ("Fluoride Varnish", "DEN-FLV", "supply", "tube", 12, 5, 2200, sup2),
             ("Bandage Rolls", "BND-01", "consumable", "roll", 60, 20, 90, sup1), ("Amoxicillin 500mg", "MED-AMX", "medicine", "strip", 35, 30, 120, sup1)]
    for name, sku, cat, unit, qty, reorder, cost, sup in stock:
        it = InventoryItem(clinic_id=clinic.id, name=name, sku=sku, category=cat, unit=unit, quantity=Decimal(qty), reorder_level=Decimal(reorder),
                           unit_cost=Decimal(cost), supplier_id=sup.id, location="Store room A",
                           expiry_date=today + timedelta(days=rng.choice([20, 90, 200, 400])) if cat == "medicine" else None,
                           low_stock_alerted=qty <= reorder)
        db.add(it)
        db.flush()
        db.add(StockMovement(clinic_id=clinic.id, item_id=it.id, supplier_id=sup.id, movement_type="purchase", quantity_change=Decimal(qty + 10),
                             quantity_after=Decimal(qty + 10), unit_cost=Decimal(cost), reference=f"PO-{rng.randint(1000, 9999)}", user_id=nurse.id,
                             created_at=utcnow() - timedelta(days=20)))
        db.add(StockMovement(clinic_id=clinic.id, item_id=it.id, movement_type="usage", quantity_change=Decimal(-10), quantity_after=Decimal(qty),
                             unit_cost=Decimal(cost), note="Clinic usage", user_id=nurse.id, created_at=utcnow() - timedelta(days=5)))

    # --- tasks, notifications, activity
    tasks = [("Call patients with unpaid invoices", reception, "high", 1), ("Reorder nitrile gloves", nurse, "urgent", 0),
             ("Prepare monthly revenue summary", accountant, "medium", 5), ("Update Dr. Hina's Saturday schedule", admin, "low", 3),
             ("Confirm tomorrow's appointments", reception, "high", 1), ("Calibrate BP monitors", nurse, "medium", 7)]
    for title, who, prio, due in tasks:
        db.add(Task(clinic_id=clinic.id, title=title, assignee_id=who.id, created_by_id=owner.id, priority=prio,
                    due_at=datetime.combine(today + timedelta(days=due), time(17)), status="todo",
                    description="Demo task."))
    for u, title, body, cat, link in [
        (owner, "Low stock: Nitrile Gloves (M)", "Only 6 box left (reorder level 10).", "inventory", "/inventory"),
        (owner, "Welcome to the demo clinic", "This tenant contains demo data only. Explore freely.", "general", "/dashboard"),
        (reception, "3 appointments need confirmation", "Tomorrow's pending appointments are waiting for confirmation.", "appointment", "/appointments?status=pending"),
    ]:
        db.add(Notification(clinic_id=clinic.id, user_id=u.id, title=title, body=body, category=cat, link=link))
    for a in sorted(appts, key=lambda x: x.created_at)[-15:]:
        db.add(ActivityLog(clinic_id=clinic.id, user_id=reception.id, action="appointment.created",
                           message=f"Appointment booked for {a.patient.full_name} with {a.doctor.full_name} on {a.starts_at:%d %b %H:%M}",
                           entity_type="appointment", entity_id=a.id, created_at=a.created_at))
    for p in sorted(patients, key=lambda x: x.created_at)[-8:]:
        db.add(ActivityLog(clinic_id=clinic.id, user_id=reception.id, action="patient.added",
                           message=f"Patient {p.full_name} ({p.patient_code}) registered", entity_type="patient", entity_id=p.id, created_at=p.created_at))

    db.commit()
    seed_portal(db, clinic, patients, pw)
    print("\nDemo data created (clinics are flagged as DEMO).")
    print(f"  Appointments: {len(appts)}  Patients: {len(patients)}  Doctors: {len(doctors)}  Invoices: {inv_n}")
    print(f"\n  Password for all demo accounts: {PASSWORD}")
    for email, role in [("owner@demo.clinic", "Clinic Owner"), ("admin@demo.clinic", "Administrator"), ("sara.ali@demo.clinic", "Doctor"),
                        ("reception@demo.clinic", "Receptionist"), ("nurse@demo.clinic", "Nurse"), ("accounts@demo.clinic", "Accountant"),
                        (SUPER_ADMIN_EMAIL, "Platform Super Admin")]:
        print(f"    {role:<22} {email}")
    print(f"\n  Patient portal (http://localhost:3000/portal/login): {PATIENT_EMAIL}")
    db.close()


def _weekly(d: Doctor, days: list[int], morning=True, evening=True) -> None:
    for wd in days:
        if wd == 5:
            d.schedules.append(DoctorSchedule(weekday=wd, start_time=time(10), end_time=time(14)))
            continue
        if morning:
            d.schedules.append(DoctorSchedule(weekday=wd, start_time=time(9), end_time=time(13)))
        if evening:
            d.schedules.append(DoctorSchedule(weekday=wd, start_time=time(17), end_time=time(21)))


def seed_portal(db, main_clinic: Clinic, patients: list[Patient], pw: str) -> None:
    """Extra demo clinics for the directory + one demo patient account linked to a patient with real history."""
    for spec in EXTRA_CLINICS:
        c = Clinic(name=spec["name"], slug=spec["slug"], clinic_type=spec["type"], email=spec["email"], phone=spec["phone"],
                   address=spec["address"], city=spec["city"], country="Pakistan", timezone="Asia/Karachi", currency="PKR", is_demo=True,
                   settings={"portal": {"listed": True, "online_booking": True, "about": spec["about"]},
                             "billing": {"tax_label": "GST", "invoice_footer": f"Thank you for choosing {spec['name']}. This is demo data."}})
        db.add(c)
        db.flush()
        sub = new_trial_subscription(c.id)
        sub.plan, sub.status = "professional", "active"
        sub.current_period_end = utcnow() + timedelta(days=30)
        db.add(sub)
        ensure_default_templates(db, c.id)
        db.add(User(clinic_id=c.id, email=f"owner@{spec['slug'].split('-')[0]}.demo", full_name=f"{spec['name']} Admin",
                    role=Role.OWNER.value, password_hash=pw, status="active", email_verified=True, job_title="Clinic Owner"))
        made = {}
        for name, dept, title, qual, exp, fee, gender, langs in spec["doctors"]:
            src = next(x for x in DEPARTMENTS if x[0] == dept)
            if dept not in made:
                made[dept] = Department(clinic_id=c.id, name=dept, description=src[1], color=src[2])
                db.add(made[dept])
                db.flush()
                for sname, price, dur, consult in src[3]:
                    db.add(Service(clinic_id=c.id, department_id=made[dept].id, name=sname, price=Decimal(price), duration_minutes=dur,
                                   is_consultation=consult, code=sname[:3].upper() + str(rng.randint(10, 99))))
            d = Doctor(clinic_id=c.id, department_id=made[dept].id, full_name=name, specialization=title, qualifications=qual,
                       experience_years=exp, consultation_fee=Decimal(fee), gender=gender, languages=langs, color=src[2],
                       slot_duration=20,
                       bio=f"{name} is a {title.lower()} with {exp} years of clinical experience, known for clear explanations "
                           f"and patient-friendly care. (Demo profile)", license_number=f"PMDC-{rng.randint(10000, 99999)}")
            _weekly(d, sorted(rng.sample([0, 1, 2, 3, 4, 5], 4)), morning=rng.random() < 0.7, evening=True)
            db.add(d)
    main_clinic.settings = {**(main_clinic.settings or {}), "portal": {
        "listed": True, "online_booking": True,
        "about": "Multi-specialty clinic in Gulberg with seven departments, on-site ECG and same-day appointments. (Demo clinic)"}}
    for d in db.execute(select(Doctor).where(Doctor.clinic_id == main_clinic.id)).scalars():
        d.gender = "female" if d.full_name.split()[1] in ("Sara", "Hina", "Ayesha") else "male"
        d.languages = "English, Urdu"

    # Demo patient: link the portal account to a demo patient who has visits and a paid bill, so every page has data.
    paid = db.execute(select(Invoice).where(Invoice.clinic_id == main_clinic.id, Invoice.status == "paid")
                      .order_by(Invoice.id.desc())).scalars().first()
    p = db.get(Patient, paid.patient_id) if paid else patients[0]
    acct = PatientAccount(email=PATIENT_EMAIL, password_hash=pw, full_name=p.full_name, phone=p.phone, gender=p.gender,
                          date_of_birth=p.date_of_birth, city=p.city or "Lahore", address=p.address)
    db.add(acct)
    db.flush()
    p.portal_account_id = acct.id
    # one upcoming online booking waiting for the clinic to confirm
    doc = db.execute(select(Doctor).where(Doctor.clinic_id == main_clinic.id).order_by(Doctor.id)).scalars().first()
    day = clinic_now(main_clinic).date()
    for i in range(2, 12):
        slot = next((x for x in available_slots(db, main_clinic, doc, day + timedelta(days=i)) if x["available"]), None)
        if slot:
            start = datetime.combine(day + timedelta(days=i), time.fromisoformat(slot["start"]))
            a = Appointment(clinic_id=main_clinic.id, patient_id=p.id, doctor_id=doc.id, department_id=doc.department_id,
                            starts_at=start, ends_at=start + timedelta(minutes=doc.slot_duration), duration_minutes=doc.slot_duration,
                            appointment_type="follow_up", status="pending", reason="Follow-up on previous visit", source="portal")
            a.history.append(AppointmentEvent(event="created", to_status="pending", details="Booked online by the patient"))
            db.add(a)
            break
    db.commit()
    print(f"Portal demo: {len(EXTRA_CLINICS)} extra demo clinics; patient account {PATIENT_EMAIL} linked to {p.full_name} ({p.patient_code}).")


if __name__ == "__main__":
    seed()
