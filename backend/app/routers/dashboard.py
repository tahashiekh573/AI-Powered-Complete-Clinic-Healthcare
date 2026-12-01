"""Dashboard statistics and widgets — all computed from live database records."""
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.database import get_db
from app.core.deps import CurrentUser, require
from app.models import ActivityLog, Appointment, Doctor, DoctorTimeOff, Invoice, Notification, Patient, Payment, Task
from app.schemas.common import money
from app.services.appointments import appt_out
from app.services.clinic import clinic_now
from app.services.dates import days_between, resolve_range
from app.services.scheduling import working_windows

router = APIRouter(prefix="/dashboard", tags=["Dashboard"])


def _dt(d: date, end: bool = False) -> datetime:
    return datetime.combine(d, time.max if end else time.min)


def net_revenue(db: Session, clinic_id: int, s: datetime, e: datetime) -> float:
    rows = db.execute(select(Payment.kind, func.coalesce(func.sum(Payment.amount), 0)).where(
        Payment.clinic_id == clinic_id, Payment.paid_at >= s, Payment.paid_at <= e).group_by(Payment.kind)).all()
    d = {k: float(v) for k, v in rows}
    return money(d.get("payment", 0) - d.get("refund", 0))


@router.get("")
def dashboard(
    range_key: str = Query("7d", alias="range"), start: date | None = None, end: date | None = None,
    cu: CurrentUser = Depends(require("dashboard.view")), db: Session = Depends(get_db),
):
    clinic = cu.clinic
    cid = cu.clinic_id
    s, e, label = resolve_range(clinic, range_key, start, end)
    S, E = _dt(s), _dt(e, True)
    now = clinic_now(clinic)
    today = now.date()
    T0, T1 = _dt(today), _dt(today, True)
    show_money = cu.has("billing.view")

    appts_range = db.execute(select(Appointment.status, Appointment.starts_at, Appointment.doctor_id).where(
        Appointment.clinic_id == cid, Appointment.starts_at >= S, Appointment.starts_at <= E)).all()
    status_counts: dict[str, int] = defaultdict(int)
    for st, _, _ in appts_range:
        status_counts[st] += 1

    today_rows = db.execute(select(Appointment.status).where(
        Appointment.clinic_id == cid, Appointment.starts_at >= T0, Appointment.starts_at <= T1)).scalars().all()
    upcoming_count = db.scalar(select(func.count(Appointment.id)).where(
        Appointment.clinic_id == cid, Appointment.starts_at > now, Appointment.status.in_(["pending", "confirmed"]))) or 0

    # Doctors available today: active, scheduled to work today and not on full-day leave.
    docs = db.execute(select(Doctor).where(Doctor.clinic_id == cid, Doctor.is_active.is_(True))
                      .options(selectinload(Doctor.schedules))).scalars().all()
    available = 0
    for d in docs:
        windows = working_windows(d, today)
        if not windows:
            continue
        off = db.execute(select(DoctorTimeOff.id).where(DoctorTimeOff.doctor_id == d.id, DoctorTimeOff.starts_at <= windows[0][0],
                                                        DoctorTimeOff.ends_at >= windows[-1][1])).first()
        if not off:
            available += 1

    stats = {
        "total_patients": db.scalar(select(func.count(Patient.id)).where(Patient.clinic_id == cid, Patient.status == "active")) or 0,
        "new_patients": db.scalar(select(func.count(Patient.id)).where(Patient.clinic_id == cid, Patient.registered_at >= s,
                                                                       Patient.registered_at <= e)) or 0,
        "todays_appointments": len([x for x in today_rows if x not in ("cancelled",)]),
        "upcoming_appointments": upcoming_count,
        "range_appointments": len(appts_range),
        "completed_appointments": status_counts["completed"],
        "cancelled_appointments": status_counts["cancelled"],
        "no_show_appointments": status_counts["no_show"],
        "waiting_patients": len([x for x in today_rows if x == "checked_in"]),
        "in_consultation": len([x for x in today_rows if x == "in_progress"]),
        "available_doctors": available,
        "total_doctors": len(docs),
    }
    if show_money:
        pend = db.execute(select(func.count(Invoice.id), func.coalesce(func.sum(Invoice.balance), 0)).where(
            Invoice.clinic_id == cid, Invoice.status.in_(["unpaid", "partially_paid"]))).one()
        stats.update({
            "total_revenue": net_revenue(db, cid, S, E),
            "monthly_revenue": net_revenue(db, cid, _dt(today.replace(day=1)), T1),
            "pending_payments": money(pend[1]), "pending_invoices": pend[0] or 0,
        })

    # --- Appointment overview chart (per day in range, or per hour for a single day)
    if s == e:
        buckets = {f"{h:02d}:00": defaultdict(int) for h in range(7, 22)}
        for st, at, _ in appts_range:
            key = f"{at.hour:02d}:00"
            buckets.setdefault(key, defaultdict(int))[st] += 1
        overview = [{"label": k, **{x: v.get(x, 0) for x in ("completed", "cancelled", "no_show", "scheduled")},
                     "scheduled": sum(c for st, c in v.items() if st not in ("completed", "cancelled", "no_show"))}
                    for k, v in sorted(buckets.items())]
    else:
        day_list = days_between(s, e)
        b = {d: defaultdict(int) for d in day_list}
        for st, at, _ in appts_range:
            if at.date() in b:
                b[at.date()][st] += 1
        fmt = "%d %b" if len(day_list) > 7 else "%a"
        overview = [{"label": d.strftime(fmt), "date": d.isoformat(), "completed": v["completed"], "cancelled": v["cancelled"],
                     "no_show": v["no_show"], "scheduled": sum(c for st, c in v.items() if st not in ("completed", "cancelled", "no_show"))}
                    for d, v in b.items()]

    # --- Weekly patient statistics (last 7 days)
    w0 = today - timedelta(days=6)
    new_by_day = dict(db.execute(select(Patient.registered_at, func.count(Patient.id)).where(
        Patient.clinic_id == cid, Patient.registered_at >= w0).group_by(Patient.registered_at)).all())
    visits = db.execute(select(Appointment.starts_at).where(Appointment.clinic_id == cid, Appointment.status == "completed",
                                                            Appointment.starts_at >= _dt(w0))).scalars().all()
    visit_by_day: dict[date, int] = defaultdict(int)
    for v in visits:
        visit_by_day[v.date()] += 1
    weekly = [{"label": d.strftime("%a"), "date": d.isoformat(), "new_patients": new_by_day.get(d, 0), "visits": visit_by_day.get(d, 0)}
              for d in days_between(w0, today)]

    # --- Monthly revenue (last 12 months)
    monthly = []
    if show_money:
        first = (today.replace(day=1) - timedelta(days=330)).replace(day=1)
        pays = db.execute(select(Payment.paid_at, Payment.amount, Payment.kind).where(
            Payment.clinic_id == cid, Payment.paid_at >= _dt(first))).all()
        mb: dict[str, float] = defaultdict(float)
        for at, amt, kind in pays:
            mb[at.strftime("%Y-%m")] += float(amt) * (-1 if kind == "refund" else 1)
        cur = first
        while cur <= today:
            k = cur.strftime("%Y-%m")
            monthly.append({"label": cur.strftime("%b %y"), "month": k, "revenue": round(mb.get(k, 0), 2)})
            cur = (cur.replace(day=28) + timedelta(days=4)).replace(day=1)

    # --- Doctor performance (range)
    per_doc: dict[int, dict] = defaultdict(lambda: {"appointments": 0, "completed": 0, "cancelled": 0, "no_show": 0})
    for st, _, did in appts_range:
        per_doc[did]["appointments"] += 1
        if st in ("completed", "cancelled", "no_show"):
            per_doc[did][st] += 1
    rev_by_doc = {}
    if show_money:
        rev_by_doc = {k: float(v) for k, v in db.execute(select(Invoice.doctor_id, func.sum(Payment.amount)).join(Payment, Payment.invoice_id == Invoice.id)
                      .where(Invoice.clinic_id == cid, Payment.kind == "payment", Payment.paid_at >= S, Payment.paid_at <= E)
                      .group_by(Invoice.doctor_id)).all()}
    doctor_perf = sorted([
        {"doctor_id": d.id, "doctor_name": d.full_name, "color": d.color, "specialization": d.specialization, **per_doc[d.id],
         "completion_rate": round(100 * per_doc[d.id]["completed"] / per_doc[d.id]["appointments"], 1) if per_doc[d.id]["appointments"] else 0,
         **({"revenue": round(rev_by_doc.get(d.id, 0), 2)} if show_money else {})}
        for d in docs], key=lambda x: x["appointments"], reverse=True)

    recent_patients = db.execute(select(Patient).where(Patient.clinic_id == cid).order_by(Patient.created_at.desc()).limit(6)).scalars()
    upcoming = db.execute(select(Appointment).where(Appointment.clinic_id == cid, Appointment.starts_at >= now,
                                                    Appointment.status.in_(["pending", "confirmed"]))
                          .order_by(Appointment.starts_at).limit(6)).scalars()
    activity = db.execute(select(ActivityLog).where(ActivityLog.clinic_id == cid).order_by(ActivityLog.created_at.desc()).limit(10)).scalars()
    tasks = db.execute(select(Task).where(Task.clinic_id == cid, Task.status.in_(["todo", "in_progress"]),
                                          (Task.assignee_id == cu.id) | (Task.assignee_id.is_(None)))
                       .order_by(Task.due_at.is_(None), Task.due_at).limit(6)).scalars()
    notes = db.execute(select(Notification).where(Notification.user_id == cu.id).order_by(Notification.created_at.desc()).limit(6)).scalars()

    return {
        "range": {"key": range_key, "start": s, "end": e, "label": label}, "currency": clinic.currency, "show_financials": show_money,
        "stats": stats,
        "charts": {"appointment_overview": overview, "weekly_patients": weekly, "monthly_revenue": monthly,
                   "status_breakdown": [{"status": k, "count": v} for k, v in status_counts.items()]},
        "doctor_performance": doctor_perf[:8],
        "recent_patients": [{"id": p.id, "full_name": p.full_name, "patient_code": p.patient_code, "phone": p.phone,
                             "registered_at": p.registered_at, "gender": p.gender} for p in recent_patients],
        "upcoming_appointments": [appt_out(a) for a in upcoming],
        "recent_activity": [{"id": a.id, "action": a.action, "message": a.message, "created_at": a.created_at,
                             "user_name": a.user.full_name if a.user else "System"} for a in activity],
        "pending_tasks": [{"id": t.id, "title": t.title, "priority": t.priority, "due_at": t.due_at, "status": t.status} for t in tasks],
        "notifications": [{"id": n.id, "title": n.title, "body": n.body, "is_read": n.is_read, "created_at": n.created_at,
                           "link": n.link, "category": n.category} for n in notes],
    }
