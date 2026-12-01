"""Background jobs: appointment reminders, follow-ups, payment reminders, low-stock alerts, message delivery.

Runs in a daemon thread inside the API process (single-instance deployments). For multi-instance
deployments run it once as a dedicated worker: `python -m app.services.scheduler`.
"""
import logging
import threading
import time
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.models import Appointment, Clinic, InventoryItem, Invoice, Patient
from app.models.base import utcnow
from app.services.audit import notify_roles
from app.services.clinic import clinic_now, clinic_settings, local_to_utc
from app.services.messaging import process_queue, queue_patient_message

log = logging.getLogger("tcms.scheduler")
_stop = threading.Event()
_thread: threading.Thread | None = None


def appointment_context(appt: Appointment) -> dict:
    return {
        "doctor_name": appt.doctor.full_name if appt.doctor else "",
        "date": appt.starts_at.strftime("%a, %d %b %Y"),
        "time": appt.starts_at.strftime("%I:%M %p").lstrip("0"),
        "appointment_type": appt.appointment_type.replace("_", " "),
    }


def run_reminders(db: Session, clinic: Clinic) -> int:
    cfg = clinic_settings(clinic)["notifications"]
    hours = sorted({int(h) for h in cfg.get("reminder_hours_before", []) if int(h) > 0})
    if not hours:
        return 0
    now = clinic_now(clinic)
    appts = db.execute(
        select(Appointment).where(
            Appointment.clinic_id == clinic.id, Appointment.status.in_(["pending", "confirmed"]),
            Appointment.starts_at > now, Appointment.starts_at <= now + timedelta(hours=max(hours)),
        )
    ).scalars().all()
    n = 0
    for a in appts:
        sent = set(a.reminders_sent or [])
        due = [h for h in hours if h not in sent and a.starts_at - now <= timedelta(hours=h)]
        if not due:
            continue
        queue_patient_message(db, clinic, a.patient, "appointment_reminder", appointment_context(a), appointment_id=a.id)
        a.reminders_sent = sorted(sent | set(due))
        n += 1
    return n


def run_follow_ups(db: Session, clinic: Clinic) -> int:
    days = int(clinic_settings(clinic)["notifications"].get("follow_up_days_after") or 0)
    if days <= 0:
        return 0
    cutoff = clinic_now(clinic) - timedelta(days=days)
    appts = db.execute(
        select(Appointment).where(
            Appointment.clinic_id == clinic.id, Appointment.status == "completed",
            Appointment.follow_up_sent.is_(False), Appointment.starts_at <= cutoff,
            Appointment.starts_at >= cutoff - timedelta(days=30),
        )
    ).scalars().all()
    for a in appts:
        # Skip if the patient already has a later appointment booked.
        later = db.execute(select(Appointment.id).where(
            Appointment.patient_id == a.patient_id, Appointment.starts_at > a.starts_at,
            Appointment.status.notin_(["cancelled", "no_show"]))).first()
        if not later:
            queue_patient_message(db, clinic, a.patient, "follow_up_reminder", appointment_context(a), appointment_id=a.id)
        a.follow_up_sent = True
    return len(appts)


def run_payment_reminders(db: Session, clinic: Clinic) -> int:
    days = int(clinic_settings(clinic)["notifications"].get("payment_reminder_days") or 0)
    if days <= 0:
        return 0
    today = clinic_now(clinic).date()
    rows = db.execute(
        select(Invoice).where(Invoice.clinic_id == clinic.id, Invoice.status.in_(["unpaid", "partially_paid"]),
                              Invoice.balance > 0, Invoice.issue_date <= today - timedelta(days=days))
    ).scalars().all()
    n = 0
    for inv in rows:
        if inv.last_reminder_at and inv.last_reminder_at > utcnow() - timedelta(days=7):
            continue
        patient = db.get(Patient, inv.patient_id)
        queue_patient_message(db, clinic, patient, "payment_reminder",
                              {"invoice_number": inv.invoice_number, "amount_due": f"{clinic.currency} {float(inv.balance):,.2f}"},
                              invoice_id=inv.id)
        inv.last_reminder_at = utcnow()
        n += 1
    return n


def run_low_stock(db: Session, clinic: Clinic) -> int:
    items = db.execute(
        select(InventoryItem).where(InventoryItem.clinic_id == clinic.id, InventoryItem.is_active.is_(True),
                                    InventoryItem.low_stock_alerted.is_(False),
                                    InventoryItem.quantity <= InventoryItem.reorder_level, InventoryItem.reorder_level > 0)
    ).scalars().all()
    for it in items:
        notify_roles(db, clinic.id, ["owner", "admin", "nurse"], f"Low stock: {it.name}",
                     f"Only {float(it.quantity):g} {it.unit} left (reorder level {float(it.reorder_level):g}).",
                     "inventory", "/inventory")
        it.low_stock_alerted = True
    return len(items)


def tick() -> dict:
    stats = {"reminders": 0, "follow_ups": 0, "payment_reminders": 0, "low_stock": 0, "delivered": 0}
    with SessionLocal() as db:
        for clinic in db.execute(select(Clinic).where(Clinic.is_active.is_(True))).scalars().all():
            try:
                stats["reminders"] += run_reminders(db, clinic)
                stats["follow_ups"] += run_follow_ups(db, clinic)
                stats["payment_reminders"] += run_payment_reminders(db, clinic)
                stats["low_stock"] += run_low_stock(db, clinic)
                db.commit()
            except Exception:  # noqa: BLE001
                db.rollback()
                log.exception("Scheduler failed for clinic %s", clinic.id)
        stats["delivered"] = process_queue(db)
    return stats


def _loop() -> None:
    while not _stop.wait(settings.SCHEDULER_INTERVAL_SECONDS):
        try:
            tick()
        except Exception:  # noqa: BLE001
            log.exception("Scheduler tick failed")


def start() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="tcms-scheduler", daemon=True)
    _thread.start()
    log.info("Background scheduler started (every %ss)", settings.SCHEDULER_INTERVAL_SECONDS)


def stop() -> None:
    _stop.set()


__all__ = ["tick", "start", "stop", "appointment_context", "local_to_utc"]

if __name__ == "__main__":  # dedicated worker mode
    logging.basicConfig(level=logging.INFO)
    log.info("Running scheduler worker")
    while True:
        log.info("tick: %s", tick())
        time.sleep(settings.SCHEDULER_INTERVAL_SECONDS)
