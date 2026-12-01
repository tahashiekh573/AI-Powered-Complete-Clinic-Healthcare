"""Billing: invoices, payments, partial payments, refunds, receipts and PDF export."""
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUser, get_scoped, require
from app.models import Appointment, Doctor, Invoice, InvoiceItem, Patient, Payment, Service
from app.models.base import utcnow
from app.schemas.common import money, page_of, paginate
from app.services.audit import activity, audit
from app.services.clinic import clinic_now, clinic_settings, next_invoice_number
from app.services.messaging import queue_patient_message
from app.services.pdf import invoice_pdf, receipt_pdf

router = APIRouter(prefix="/billing", tags=["Billing"])
D = Decimal
CENT = D("0.01")


class ItemIn(BaseModel):
    service_id: int | None = None
    item_type: str = Field(default="service", pattern="^(consultation|service|product|other)$")
    description: str = Field(min_length=1, max_length=300)
    quantity: float = Field(default=1, gt=0, le=10000)
    unit_price: float = Field(ge=0, le=10_000_000)


class InvoiceIn(BaseModel):
    patient_id: int
    appointment_id: int | None = None
    doctor_id: int | None = None
    items: list[ItemIn] = Field(min_length=1, max_length=100)
    discount_type: str = Field(default="amount", pattern="^(amount|percent)$")
    discount_value: float = Field(default=0, ge=0)
    tax_rate: float | None = Field(default=None, ge=0, le=100)
    issue_date: date | None = None
    due_date: date | None = None
    notes: str = Field(default="", max_length=2000)
    status: str = Field(default="unpaid", pattern="^(draft|unpaid)$")

    @field_validator("discount_value")
    @classmethod
    def _disc(cls, v, info):
        if info.data.get("discount_type") == "percent" and v > 100:
            raise ValueError("Percentage discount cannot exceed 100%")
        return v


class PaymentIn(BaseModel):
    amount: float = Field(gt=0, le=10_000_000)
    method: str = Field(min_length=2, max_length=30)
    reference: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=500)
    paid_at: datetime | None = None

    @field_validator("reference")
    @classmethod
    def _no_card_numbers(cls, v: str) -> str:
        digits = "".join(ch for ch in v if ch.isdigit())
        if len(digits) >= 13:
            raise ValueError("Do not enter full card numbers. Use a transaction ID or the last 4 digits only.")
        return v


class RefundIn(BaseModel):
    amount: float = Field(gt=0, le=10_000_000)
    method: str = Field(min_length=2, max_length=30)
    reason: str = Field(min_length=3, max_length=500)
    reference: str = Field(default="", max_length=120)


def _q(v) -> Decimal:
    return D(str(v or 0)).quantize(CENT, rounding=ROUND_HALF_UP)


def recalc(inv: Invoice) -> None:
    subtotal = sum((_q(i.amount) for i in inv.items), D(0))
    if inv.discount_type == "percent":
        disc = (subtotal * _q(inv.discount_value) / 100).quantize(CENT, rounding=ROUND_HALF_UP)
    else:
        disc = min(_q(inv.discount_value), subtotal)
    taxable = subtotal - disc
    tax = (taxable * D(str(inv.tax_rate or 0)) / 100).quantize(CENT, rounding=ROUND_HALF_UP)
    total = taxable + tax
    paid = sum((_q(p.amount) for p in inv.payments if p.kind == "payment"), D(0))
    refunded = sum((_q(p.amount) for p in inv.payments if p.kind == "refund"), D(0))
    inv.subtotal, inv.discount_amount, inv.tax_amount, inv.total = subtotal, disc, tax, total
    inv.amount_paid, inv.amount_refunded = paid, refunded
    inv.balance = max(total - paid, D(0))
    if inv.status in ("draft", "void"):
        return
    if refunded > 0 and refunded >= paid:
        inv.status = "refunded"
    elif inv.balance <= 0:
        inv.status = "paid"
    elif paid > 0:
        inv.status = "partially_paid"
    else:
        inv.status = "unpaid"


def invoice_out(inv: Invoice, detail: bool = False) -> dict:
    out = {
        "id": inv.id, "invoice_number": inv.invoice_number, "patient_id": inv.patient_id, "patient_name": inv.patient.full_name,
        "patient_code": inv.patient.patient_code, "doctor_id": inv.doctor_id, "doctor_name": inv.doctor.full_name if inv.doctor else None,
        "appointment_id": inv.appointment_id, "issue_date": inv.issue_date, "due_date": inv.due_date, "status": inv.status,
        "subtotal": money(inv.subtotal), "discount_type": inv.discount_type, "discount_value": money(inv.discount_value),
        "discount_amount": money(inv.discount_amount), "tax_rate": float(inv.tax_rate or 0), "tax_amount": money(inv.tax_amount),
        "total": money(inv.total), "amount_paid": money(inv.amount_paid), "amount_refunded": money(inv.amount_refunded),
        "balance": money(inv.balance), "notes": inv.notes, "created_at": inv.created_at,
        "is_overdue": bool(inv.due_date and inv.balance and inv.status in ("unpaid", "partially_paid") and inv.due_date < date.today()),
    }
    if detail:
        out["items"] = [{"id": i.id, "service_id": i.service_id, "item_type": i.item_type, "description": i.description,
                         "quantity": float(i.quantity), "unit_price": money(i.unit_price), "amount": money(i.amount)} for i in inv.items]
        out["payments"] = [payment_out(p) for p in inv.payments]
        out["patient"] = {"id": inv.patient.id, "full_name": inv.patient.full_name, "phone": inv.patient.phone,
                          "email": inv.patient.email, "address": inv.patient.address, "patient_code": inv.patient.patient_code}
    return out


def payment_out(p: Payment) -> dict:
    return {"id": p.id, "invoice_id": p.invoice_id, "invoice_number": p.invoice.invoice_number, "patient_name": p.invoice.patient.full_name,
            "kind": p.kind, "amount": money(p.amount), "method": p.method, "reference": p.reference, "notes": p.notes,
            "paid_at": p.paid_at, "recorded_by": p.recorded_by.full_name if p.recorded_by else None,
            "authorized_by": p.authorized_by.full_name if p.authorized_by else None}


def _methods(cu: CurrentUser) -> list[str]:
    return list(clinic_settings(cu.clinic)["billing"]["payment_methods"]) + ["other"]


def _apply_items(db: Session, cu: CurrentUser, inv: Invoice, items: list[ItemIn]) -> None:
    inv.items.clear()
    for it in items:
        if it.service_id:
            get_scoped(db, Service, it.service_id, cu, "Service")
        amount = (_q(it.unit_price) * D(str(it.quantity))).quantize(CENT, rounding=ROUND_HALF_UP)
        inv.items.append(InvoiceItem(service_id=it.service_id, item_type=it.item_type, description=it.description.strip(),
                                     quantity=D(str(it.quantity)), unit_price=_q(it.unit_price), amount=amount))


# ---------------------------------------------------------------- summary & lists

@router.get("/summary")
def summary(start: date | None = None, end: date | None = None, cu: CurrentUser = Depends(require("billing.view")), db: Session = Depends(get_db)):
    today = clinic_now(cu.clinic).date()
    start = start or today.replace(day=1)
    end = end or today
    s, e = datetime.combine(start, time.min), datetime.combine(end, time.max)
    pay = select(func.coalesce(func.sum(Payment.amount), 0)).where(Payment.clinic_id == cu.clinic_id, Payment.paid_at >= s, Payment.paid_at <= e)
    received = money(db.scalar(pay.where(Payment.kind == "payment")))
    refunded = money(db.scalar(pay.where(Payment.kind == "refund")))
    billed = money(db.scalar(select(func.coalesce(func.sum(Invoice.total), 0)).where(
        Invoice.clinic_id == cu.clinic_id, Invoice.issue_date >= start, Invoice.issue_date <= end, Invoice.status.notin_(["void", "draft"]))))
    outstanding = money(db.scalar(select(func.coalesce(func.sum(Invoice.balance), 0)).where(
        Invoice.clinic_id == cu.clinic_id, Invoice.status.in_(["unpaid", "partially_paid"]))))
    period_unpaid = money(db.scalar(select(func.coalesce(func.sum(Invoice.balance), 0)).where(
        Invoice.clinic_id == cu.clinic_id, Invoice.status.in_(["unpaid", "partially_paid"]), Invoice.issue_date >= start, Invoice.issue_date <= end)))
    overdue = db.scalar(select(func.count(Invoice.id)).where(
        Invoice.clinic_id == cu.clinic_id, Invoice.status.in_(["unpaid", "partially_paid"]), Invoice.due_date < today)) or 0
    by_status = dict(db.execute(select(Invoice.status, func.count(Invoice.id)).where(Invoice.clinic_id == cu.clinic_id)
                                .group_by(Invoice.status)).all())
    by_method = [{"method": m, "amount": money(a)} for m, a in db.execute(
        select(Payment.method, func.sum(Payment.amount)).where(Payment.clinic_id == cu.clinic_id, Payment.kind == "payment",
                                                              Payment.paid_at >= s, Payment.paid_at <= e).group_by(Payment.method)).all()]
    return {"start": start, "end": end, "total_revenue": money(received - refunded), "paid_amount": received, "refunded": refunded,
            "billed": billed, "unpaid_amount": period_unpaid, "outstanding_balance": outstanding, "overdue_invoices": overdue,
            "invoices_by_status": by_status, "revenue_by_method": by_method, "currency": cu.clinic.currency,
            "payment_methods": _methods(cu)}


@router.get("/invoices")
def list_invoices(
    search: str | None = Query(None, max_length=100), status: str | None = None, patient_id: int | None = None,
    start: date | None = None, end: date | None = None, overdue: bool = False,
    sort: str = Query("issue_date", pattern="^(issue_date|total|balance|invoice_number|created_at)$"),
    order: str = Query("desc", pattern="^(asc|desc)$"), page: int = 1, page_size: int = 20,
    cu: CurrentUser = Depends(require("billing.view")), db: Session = Depends(get_db),
):
    stmt = select(Invoice).where(Invoice.clinic_id == cu.clinic_id)
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.join(Patient, Patient.id == Invoice.patient_id).where(or_(
            Invoice.invoice_number.ilike(like), Patient.first_name.ilike(like), Patient.last_name.ilike(like),
            Patient.patient_code.ilike(like), Patient.phone.ilike(like)))
    if status:
        stmt = stmt.where(Invoice.status.in_(status.split(",")))
    if patient_id:
        stmt = stmt.where(Invoice.patient_id == patient_id)
    if start:
        stmt = stmt.where(Invoice.issue_date >= start)
    if end:
        stmt = stmt.where(Invoice.issue_date <= end)
    if overdue:
        stmt = stmt.where(Invoice.status.in_(["unpaid", "partially_paid"]), Invoice.due_date < clinic_now(cu.clinic).date())
    col = getattr(Invoice, sort)
    stmt = stmt.order_by(col.asc() if order == "asc" else col.desc(), Invoice.id.desc())
    rows, total, pages = paginate(db, stmt, page, page_size)
    return page_of([invoice_out(i) for i in rows], total, page, page_size, pages)


@router.get("/payments")
def list_payments(
    start: date | None = None, end: date | None = None, method: str | None = None, kind: str | None = None,
    page: int = 1, page_size: int = 20, cu: CurrentUser = Depends(require("billing.view")), db: Session = Depends(get_db),
):
    stmt = select(Payment).where(Payment.clinic_id == cu.clinic_id).order_by(Payment.paid_at.desc())
    if start:
        stmt = stmt.where(Payment.paid_at >= datetime.combine(start, time.min))
    if end:
        stmt = stmt.where(Payment.paid_at <= datetime.combine(end, time.max))
    if method:
        stmt = stmt.where(Payment.method == method)
    if kind:
        stmt = stmt.where(Payment.kind == kind)
    rows, total, pages = paginate(db, stmt, page, page_size)
    return page_of([payment_out(p) for p in rows], total, page, page_size, pages)


# ---------------------------------------------------------------- invoices

@router.post("/invoices", status_code=201)
def create_invoice(data: InvoiceIn, cu: CurrentUser = Depends(require("billing.manage")), db: Session = Depends(get_db)):
    patient = get_scoped(db, Patient, data.patient_id, cu, "Patient")
    if data.appointment_id:
        appt = get_scoped(db, Appointment, data.appointment_id, cu, "Appointment")
        if appt.patient_id != patient.id:
            raise HTTPException(422, "The selected appointment belongs to a different patient.")
    if data.doctor_id:
        get_scoped(db, Doctor, data.doctor_id, cu, "Doctor")
    today = clinic_now(cu.clinic).date()
    if data.due_date and data.due_date < (data.issue_date or today):
        raise HTTPException(422, "Due date cannot be before the issue date.")
    tax_rate = data.tax_rate if data.tax_rate is not None else float(clinic_settings(cu.clinic)["billing"]["tax_rate"] or 0)
    inv = Invoice(clinic_id=cu.clinic_id, invoice_number=next_invoice_number(db, cu.clinic_id), patient_id=patient.id,
                  appointment_id=data.appointment_id, doctor_id=data.doctor_id, issue_date=data.issue_date or today,
                  due_date=data.due_date, status=data.status, discount_type=data.discount_type,
                  discount_value=_q(data.discount_value), tax_rate=D(str(tax_rate)), notes=data.notes.strip(), created_by_id=cu.id)
    inv.patient = patient
    db.add(inv)
    _apply_items(db, cu, inv, data.items)
    recalc(inv)
    db.flush()
    activity(db, cu, "invoice.created", f"Invoice {inv.invoice_number} created for {patient.full_name} ({money(inv.total):,.2f})", "invoice", inv.id)
    db.commit()
    db.refresh(inv)
    return invoice_out(inv, True)


@router.get("/invoices/from-appointment/{appointment_id}")
def draft_from_appointment(appointment_id: int, cu: CurrentUser = Depends(require("billing.manage")), db: Session = Depends(get_db)):
    """Suggested invoice lines for an appointment (consultation fee + booked service). Nothing is saved."""
    a = get_scoped(db, Appointment, appointment_id, cu, "Appointment")
    existing = db.execute(select(Invoice).where(Invoice.appointment_id == a.id, Invoice.status != "void")).scalars().first()
    items = []
    if float(a.doctor.consultation_fee or 0) > 0:
        items.append({"item_type": "consultation", "description": f"Consultation — {a.doctor.full_name}", "quantity": 1,
                      "unit_price": money(a.doctor.consultation_fee), "service_id": None})
    if a.service and not a.service.is_consultation:
        items.append({"item_type": "service", "description": a.service.name, "quantity": 1, "unit_price": money(a.service.price),
                      "service_id": a.service_id})
    elif a.service and not items:
        items.append({"item_type": "consultation", "description": a.service.name, "quantity": 1,
                      "unit_price": money(a.service.price), "service_id": a.service_id})
    return {"patient_id": a.patient_id, "patient_name": a.patient.full_name, "doctor_id": a.doctor_id, "appointment_id": a.id,
            "items": items, "existing_invoice": {"id": existing.id, "invoice_number": existing.invoice_number} if existing else None}


@router.get("/invoices/{invoice_id}")
def get_invoice(invoice_id: int, cu: CurrentUser = Depends(require("billing.view")), db: Session = Depends(get_db)):
    inv = get_scoped(db, Invoice, invoice_id, cu, "Invoice")
    return invoice_out(inv, True)


@router.put("/invoices/{invoice_id}")
def update_invoice(invoice_id: int, data: InvoiceIn, cu: CurrentUser = Depends(require("billing.manage")), db: Session = Depends(get_db)):
    inv = get_scoped(db, Invoice, invoice_id, cu, "Invoice")
    if inv.status == "void" or inv.payments:
        raise HTTPException(409, "Invoices with recorded payments or void invoices cannot be edited. Record a refund or create a new invoice.")
    if data.patient_id != inv.patient_id:
        raise HTTPException(422, "The patient of an invoice cannot be changed.")
    if data.doctor_id:
        get_scoped(db, Doctor, data.doctor_id, cu, "Doctor")
    inv.doctor_id, inv.discount_type, inv.discount_value = data.doctor_id, data.discount_type, _q(data.discount_value)
    if data.tax_rate is not None:
        inv.tax_rate = D(str(data.tax_rate))
    inv.due_date, inv.notes, inv.status = data.due_date, data.notes.strip(), data.status
    if data.issue_date:
        inv.issue_date = data.issue_date
    _apply_items(db, cu, inv, data.items)
    recalc(inv)
    activity(db, cu, "invoice.updated", f"Invoice {inv.invoice_number} updated", "invoice", inv.id)
    db.commit()
    db.refresh(inv)
    return invoice_out(inv, True)


@router.post("/invoices/{invoice_id}/issue")
def issue_invoice(invoice_id: int, cu: CurrentUser = Depends(require("billing.manage")), db: Session = Depends(get_db)):
    inv = get_scoped(db, Invoice, invoice_id, cu, "Invoice")
    if inv.status != "draft":
        raise HTTPException(409, "Only draft invoices can be issued.")
    inv.status = "unpaid"
    recalc(inv)
    activity(db, cu, "invoice.issued", f"Invoice {inv.invoice_number} issued", "invoice", inv.id)
    db.commit()
    return invoice_out(inv, True)


@router.post("/invoices/{invoice_id}/void")
def void_invoice(invoice_id: int, cu: CurrentUser = Depends(require("billing.manage")), db: Session = Depends(get_db)):
    inv = get_scoped(db, Invoice, invoice_id, cu, "Invoice")
    if float(inv.amount_paid) - float(inv.amount_refunded) > 0:
        raise HTTPException(409, "This invoice has payments. Refund them before voiding the invoice.")
    inv.status, inv.balance = "void", 0
    audit(db, cu, "invoice.voided", "invoice", inv.id)
    activity(db, cu, "invoice.voided", f"Invoice {inv.invoice_number} voided", "invoice", inv.id)
    db.commit()
    return invoice_out(inv, True)


@router.post("/invoices/{invoice_id}/payments", status_code=201)
def record_payment(invoice_id: int, data: PaymentIn, cu: CurrentUser = Depends(require("billing.manage")), db: Session = Depends(get_db)):
    inv = get_scoped(db, Invoice, invoice_id, cu, "Invoice")
    if inv.status in ("void", "draft", "refunded"):
        raise HTTPException(409, f"Payments cannot be recorded on a {inv.status} invoice." + (" Issue it first." if inv.status == "draft" else ""))
    methods = _methods(cu)
    if data.method not in methods:
        raise HTTPException(422, f"Payment method must be one of: {', '.join(methods)}. Configure methods in Settings → Billing.")
    amount = _q(data.amount)
    if amount > _q(inv.balance):
        raise HTTPException(422, f"Amount exceeds the outstanding balance of {money(inv.balance):,.2f}.")
    p = Payment(clinic_id=cu.clinic_id, invoice_id=inv.id, kind="payment", amount=amount, method=data.method,
                reference=data.reference.strip(), notes=data.notes.strip(), paid_at=data.paid_at or utcnow(), recorded_by_id=cu.id)
    inv.payments.append(p)
    recalc(inv)
    db.flush()
    audit(db, cu, "payment.recorded", "payment", p.id, {"invoice_id": inv.id, "amount": float(amount), "method": data.method})
    activity(db, cu, "payment.recorded", f"Payment of {money(amount):,.2f} recorded on {inv.invoice_number} ({data.method.replace('_', ' ')})", "invoice", inv.id)
    db.commit()
    db.refresh(inv)
    return {"payment": payment_out(p), "invoice": invoice_out(inv, True)}


@router.post("/invoices/{invoice_id}/refunds", status_code=201)
def record_refund(invoice_id: int, data: RefundIn, cu: CurrentUser = Depends(require("billing.refund")), db: Session = Depends(get_db)):
    inv = get_scoped(db, Invoice, invoice_id, cu, "Invoice")
    refundable = _q(inv.amount_paid) - _q(inv.amount_refunded)
    amount = _q(data.amount)
    if amount > refundable:
        raise HTTPException(422, f"Refund exceeds the refundable amount of {money(refundable):,.2f}.")
    if data.method not in _methods(cu):
        raise HTTPException(422, "Invalid refund method.")
    p = Payment(clinic_id=cu.clinic_id, invoice_id=inv.id, kind="refund", amount=amount, method=data.method,
                reference=data.reference.strip(), notes=data.reason.strip(), recorded_by_id=cu.id, authorized_by_id=cu.id)
    inv.payments.append(p)
    recalc(inv)
    db.flush()
    audit(db, cu, "refund.authorized", "payment", p.id, {"invoice_id": inv.id, "amount": float(amount)})
    activity(db, cu, "payment.refunded", f"Refund of {money(amount):,.2f} on {inv.invoice_number}", "invoice", inv.id)
    db.commit()
    db.refresh(inv)
    return {"payment": payment_out(p), "invoice": invoice_out(inv, True)}


@router.post("/invoices/{invoice_id}/send-reminder")
def send_reminder(invoice_id: int, cu: CurrentUser = Depends(require("billing.manage")), db: Session = Depends(get_db)):
    inv = get_scoped(db, Invoice, invoice_id, cu, "Invoice")
    if inv.status not in ("unpaid", "partially_paid"):
        raise HTTPException(409, "Only invoices with an outstanding balance can receive a payment reminder.")
    msgs = queue_patient_message(db, cu.clinic, inv.patient, "payment_reminder",
                                 {"invoice_number": inv.invoice_number, "amount_due": f"{cu.clinic.currency} {money(inv.balance):,.2f}"},
                                 invoice_id=inv.id)
    if not msgs:
        raise HTTPException(409, "No reminder could be queued: the patient has no email/phone for an enabled channel, has opted out, "
                                 "or all channels are disabled in Settings → Notifications.")
    inv.last_reminder_at = utcnow()
    db.commit()
    return {"message": f"Payment reminder queued on {', '.join(m.channel for m in msgs)}. Check Notifications → Delivery log for status."}


@router.get("/invoices/{invoice_id}/pdf")
def invoice_pdf_endpoint(invoice_id: int, cu: CurrentUser = Depends(require("billing.view")), db: Session = Depends(get_db)):
    inv = get_scoped(db, Invoice, invoice_id, cu, "Invoice")
    pdf = invoice_pdf(cu.clinic, inv)
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{inv.invoice_number}.pdf"', "Cache-Control": "no-store"})


@router.get("/payments/{payment_id}/receipt")
def receipt(payment_id: int, cu: CurrentUser = Depends(require("billing.view")), db: Session = Depends(get_db)):
    p = get_scoped(db, Payment, payment_id, cu, "Payment")
    return Response(receipt_pdf(cu.clinic, p), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="receipt-{p.id}.pdf"', "Cache-Control": "no-store"})
