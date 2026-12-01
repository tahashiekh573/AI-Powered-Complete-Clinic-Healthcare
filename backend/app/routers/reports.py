"""Reports & analytics with JSON (charts + tables), CSV and PDF export. Permission-aware."""
import csv
import io
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUser, require
from app.models import Appointment, Doctor, InventoryItem, Invoice, InvoiceItem, Patient, Payment
from app.services.audit import audit
from app.services.clinic import method_label
from app.services.dates import resolve_range
from app.services.pdf import table_report_pdf

router = APIRouter(prefix="/reports", tags=["Reports"])

REPORTS = {
    "appointments": ("Appointments Report", "reports.view"),
    "patients": ("Patient Registrations", "reports.view"),
    "doctor_performance": ("Doctor Performance", "reports.view"),
    "revenue": ("Revenue Report", "reports.financial"),
    "payments": ("Payments Report", "reports.financial"),
    "cancellations": ("Cancelled Appointments", "reports.view"),
    "no_shows": ("No-Show Report", "reports.view"),
    "service_usage": ("Service Usage", "reports.view"),
    "inventory": ("Inventory Report", "inventory.view"),
}


def _bucket(d: date, group: str) -> str:
    if group == "week":
        start = d - timedelta(days=d.weekday())
        return start.isoformat()
    if group == "month":
        return d.strftime("%Y-%m")
    return d.isoformat()


def _bucket_label(key: str, group: str) -> str:
    if group == "month":
        return datetime.strptime(key, "%Y-%m").strftime("%b %Y")
    d = date.fromisoformat(key)
    return f"Week of {d:%d %b}" if group == "week" else d.strftime("%d %b %Y")


def _appts(db, cid, S, E, doctor_id=None, statuses=None):
    stmt = select(Appointment).where(Appointment.clinic_id == cid, Appointment.starts_at >= S, Appointment.starts_at <= E)
    if doctor_id:
        stmt = stmt.where(Appointment.doctor_id == doctor_id)
    if statuses:
        stmt = stmt.where(Appointment.status.in_(statuses))
    return db.execute(stmt.order_by(Appointment.starts_at)).scalars().all()


def build(db: Session, cu: CurrentUser, rtype: str, s: date, e: date, group: str, doctor_id: int | None) -> dict:
    cid, cur = cu.clinic_id, cu.clinic.currency
    S, E = datetime.combine(s, time.min), datetime.combine(e, time.max)

    if rtype == "appointments":
        rows = _appts(db, cid, S, E, doctor_id)
        g: dict[str, dict] = defaultdict(lambda: defaultdict(int))
        for a in rows:
            g[_bucket(a.starts_at.date(), group)][a.status] += 1
        chart = [{"label": _bucket_label(k, group), "total": sum(v.values()), "completed": v["completed"], "cancelled": v["cancelled"],
                  "no_show": v["no_show"], "upcoming": v["pending"] + v["confirmed"]} for k, v in sorted(g.items())]
        total = len(rows)
        done = sum(1 for a in rows if a.status == "completed")
        return {"columns": ["Date", "Time", "Patient", "Doctor", "Type", "Status", "Reason"],
                "rows": [[f"{a.starts_at:%Y-%m-%d}", f"{a.starts_at:%H:%M}", a.patient.full_name, a.doctor.full_name,
                          a.appointment_type.replace("_", " "), a.status.replace("_", " "), a.reason] for a in rows],
                "chart": chart, "chart_type": "bar", "chart_keys": ["completed", "upcoming", "cancelled", "no_show"],
                "summary": {"Total appointments": total, "Completed": done,
                            "Cancelled": sum(1 for a in rows if a.status == "cancelled"),
                            "No-shows": sum(1 for a in rows if a.status == "no_show"),
                            "Completion rate": f"{round(100 * done / total, 1) if total else 0}%"}}

    if rtype == "patients":
        rows = db.execute(select(Patient).where(Patient.clinic_id == cid, Patient.registered_at >= s, Patient.registered_at <= e)
                          .order_by(Patient.registered_at)).scalars().all()
        g = defaultdict(int)
        gender = defaultdict(int)
        for p in rows:
            g[_bucket(p.registered_at, group)] += 1
            gender[p.gender or "unspecified"] += 1
        return {"columns": ["Patient ID", "Name", "Gender", "Date of birth", "Phone", "Registered", "Walk-in"],
                "rows": [[p.patient_code, p.full_name, p.gender, p.date_of_birth or "", p.phone, p.registered_at,
                          "Yes" if p.is_walk_in else "No"] for p in rows],
                "chart": [{"label": _bucket_label(k, group), "registrations": v} for k, v in sorted(g.items())],
                "chart_type": "line", "chart_keys": ["registrations"],
                "summary": {"New patients": len(rows), "Walk-ins": sum(1 for p in rows if p.is_walk_in),
                            **{f"{k.title()}": v for k, v in gender.items()}}}

    if rtype == "doctor_performance":
        rows = _appts(db, cid, S, E, doctor_id)
        stats: dict[int, dict] = defaultdict(lambda: defaultdict(int))
        pats: dict[int, set] = defaultdict(set)
        for a in rows:
            stats[a.doctor_id]["total"] += 1
            stats[a.doctor_id][a.status] += 1
            pats[a.doctor_id].add(a.patient_id)
        fin = cu.has("reports.financial")
        rev = {}
        if fin:
            for did, amt, kind in db.execute(select(Invoice.doctor_id, Payment.amount, Payment.kind).join(Payment, Payment.invoice_id == Invoice.id)
                                             .where(Invoice.clinic_id == cid, Payment.paid_at >= S, Payment.paid_at <= E)).all():
                rev[did] = rev.get(did, 0) + float(amt) * (-1 if kind == "refund" else 1)
        docs = db.execute(select(Doctor).where(Doctor.clinic_id == cid).order_by(Doctor.full_name)).scalars().all()
        table, chart = [], []
        for d in docs:
            st = stats.get(d.id, {})
            t = st.get("total", 0)
            if not t and not d.is_active:
                continue
            row = [d.full_name, d.specialization, t, st.get("completed", 0), st.get("cancelled", 0), st.get("no_show", 0),
                   len(pats.get(d.id, ())), f"{round(100 * st.get('completed', 0) / t, 1) if t else 0}%"]
            if fin:
                row.append(f"{rev.get(d.id, 0):,.2f}")
            table.append(row)
            chart.append({"label": d.full_name, "appointments": t, "completed": st.get("completed", 0),
                          **({"revenue": round(rev.get(d.id, 0), 2)} if fin else {})})
        cols = ["Doctor", "Specialization", "Appointments", "Completed", "Cancelled", "No-show", "Unique patients", "Completion rate"]
        if fin:
            cols.append(f"Revenue ({cur})")
        return {"columns": cols, "rows": table, "chart": chart, "chart_type": "bar", "chart_keys": ["appointments", "completed"],
                "summary": {"Doctors": len(table), "Appointments": len(rows)}}

    if rtype in ("revenue", "payments"):
        pays = db.execute(select(Payment).where(Payment.clinic_id == cid, Payment.paid_at >= S, Payment.paid_at <= E)
                          .order_by(Payment.paid_at)).scalars().all()
        received = sum(float(p.amount) for p in pays if p.kind == "payment")
        refunded = sum(float(p.amount) for p in pays if p.kind == "refund")
        by_method = defaultdict(float)
        g = defaultdict(lambda: {"received": 0.0, "refunded": 0.0})
        for p in pays:
            g[_bucket(p.paid_at.date(), group)]["received" if p.kind == "payment" else "refunded"] += float(p.amount)
            if p.kind == "payment":
                by_method[p.method] += float(p.amount)
        billed = sum(float(i.total) for i in db.execute(select(Invoice).where(
            Invoice.clinic_id == cid, Invoice.issue_date >= s, Invoice.issue_date <= e, Invoice.status.notin_(["void", "draft"]))).scalars())
        summary = {"Billed": f"{cur} {billed:,.2f}", "Received": f"{cur} {received:,.2f}", "Refunded": f"{cur} {refunded:,.2f}",
                   "Net revenue": f"{cur} {received - refunded:,.2f}",
                   **{f"Via {method_label(m)}": f"{cur} {v:,.2f}" for m, v in by_method.items()}}
        chart = [{"label": _bucket_label(k, group), "revenue": round(v["received"] - v["refunded"], 2),
                  "received": round(v["received"], 2), "refunded": round(v["refunded"], 2)} for k, v in sorted(g.items())]
        if rtype == "revenue":
            return {"columns": ["Period", f"Received ({cur})", f"Refunded ({cur})", f"Net ({cur})"],
                    "rows": [[c["label"], f"{c['received']:,.2f}", f"{c['refunded']:,.2f}", f"{c['revenue']:,.2f}"] for c in chart],
                    "chart": chart, "chart_type": "area", "chart_keys": ["revenue"], "summary": summary}
        return {"columns": ["Date", "Invoice", "Patient", "Type", "Method", "Reference", f"Amount ({cur})", "Recorded by"],
                "rows": [[f"{p.paid_at:%Y-%m-%d %H:%M}", p.invoice.invoice_number, p.invoice.patient.full_name, p.kind, method_label(p.method),
                          p.reference, f"{float(p.amount):,.2f}", p.recorded_by.full_name if p.recorded_by else ""] for p in pays],
                "chart": [{"label": method_label(m), "amount": round(v, 2)} for m, v in by_method.items()],
                "chart_type": "pie", "chart_keys": ["amount"], "summary": summary}

    if rtype in ("cancellations", "no_shows"):
        status = "cancelled" if rtype == "cancellations" else "no_show"
        rows = _appts(db, cid, S, E, doctor_id, [status])
        all_count = len(_appts(db, cid, S, E, doctor_id))
        by_doc = defaultdict(int)
        for a in rows:
            by_doc[a.doctor.full_name] += 1
        cols = ["Date", "Time", "Patient", "Phone", "Doctor", "Type"] + (["Reason"] if status == "cancelled" else [])
        return {"columns": cols,
                "rows": [[f"{a.starts_at:%Y-%m-%d}", f"{a.starts_at:%H:%M}", a.patient.full_name, a.patient.phone, a.doctor.full_name,
                          a.appointment_type.replace("_", " ")] + ([a.cancellation_reason] if status == "cancelled" else []) for a in rows],
                "chart": [{"label": k, "count": v} for k, v in sorted(by_doc.items(), key=lambda x: -x[1])],
                "chart_type": "bar", "chart_keys": ["count"],
                "summary": {"Total": len(rows), "Rate": f"{round(100 * len(rows) / all_count, 1) if all_count else 0}% of {all_count} appointments"}}

    if rtype == "service_usage":
        appts = _appts(db, cid, S, E, doctor_id)
        usage: dict[str, dict] = defaultdict(lambda: {"appointments": 0, "billed_qty": 0.0, "billed_amount": 0.0})
        for a in appts:
            usage[a.service.name if a.service else a.appointment_type.replace("_", " ").title()]["appointments"] += 1
        fin = cu.has("reports.financial")
        items = db.execute(select(InvoiceItem).join(Invoice).where(Invoice.clinic_id == cid, Invoice.issue_date >= s,
                                                                   Invoice.issue_date <= e, Invoice.status != "void")).scalars().all()
        for it in items:
            key = it.description.split(" — ")[0] if it.item_type == "consultation" else it.description
            usage[key]["billed_qty"] += float(it.quantity)
            usage[key]["billed_amount"] += float(it.amount)
        ordered = sorted(usage.items(), key=lambda x: -(x[1]["appointments"] + x[1]["billed_qty"]))
        cols = ["Service / type", "Appointments", "Times billed"] + ([f"Billed amount ({cur})"] if fin else [])
        return {"columns": cols,
                "rows": [[k, v["appointments"], f"{v['billed_qty']:g}"] + ([f"{v['billed_amount']:,.2f}"] if fin else []) for k, v in ordered],
                "chart": [{"label": k, "appointments": v["appointments"], "billed": v["billed_qty"]} for k, v in ordered[:12]],
                "chart_type": "bar", "chart_keys": ["appointments", "billed"],
                "summary": {"Services used": len(ordered), "Appointments": len(appts)}}

    if rtype == "inventory":
        items = db.execute(select(InventoryItem).where(InventoryItem.clinic_id == cid, InventoryItem.is_active.is_(True))
                           .order_by(InventoryItem.name)).scalars().all()
        value = sum(float(i.quantity) * float(i.unit_cost) for i in items)
        low = [i for i in items if float(i.reorder_level) > 0 and float(i.quantity) <= float(i.reorder_level)]
        by_cat = defaultdict(float)
        for i in items:
            by_cat[i.category] += float(i.quantity) * float(i.unit_cost)
        return {"columns": ["Item", "SKU", "Category", "Quantity", "Unit", "Reorder level", f"Unit cost ({cur})", f"Value ({cur})", "Status"],
                "rows": [[i.name, i.sku, i.category, f"{float(i.quantity):g}", i.unit, f"{float(i.reorder_level):g}", f"{float(i.unit_cost):,.2f}",
                          f"{float(i.quantity) * float(i.unit_cost):,.2f}", "LOW" if i in low else "OK"] for i in items],
                "chart": [{"label": k.title(), "value": round(v, 2)} for k, v in by_cat.items()],
                "chart_type": "pie", "chart_keys": ["value"],
                "summary": {"Items": len(items), "Low stock": len(low), "Stock value": f"{cur} {value:,.2f}"}}

    raise HTTPException(404, "Unknown report.")


def _csv_safe(v) -> str:
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@") else s


@router.get("")
def list_reports(cu: CurrentUser = Depends(require("reports.view"))):
    return [{"key": k, "title": t, "available": cu.has(p)} for k, (t, p) in REPORTS.items()]


@router.get("/{report_type}")
def report(
    report_type: str, range_key: str = Query("30d", alias="range"), start: date | None = None, end: date | None = None,
    group_by: str = Query("day", pattern="^(day|week|month)$"), doctor_id: int | None = None,
    format: str = Query("json", pattern="^(json|csv|pdf)$"),
    cu: CurrentUser = Depends(require("reports.view")), db: Session = Depends(get_db),
):
    if report_type not in REPORTS:
        raise HTTPException(404, "Unknown report.")
    title, perm = REPORTS[report_type]
    if not cu.has(perm):
        raise HTTPException(403, f"You do not have permission to view the {title.lower()} ({perm}).")
    s, e, label = resolve_range(cu.clinic, range_key, start, end)
    data = build(db, cu, report_type, s, e, group_by, doctor_id)
    period = f"{label} ({s:%d %b %Y} – {e:%d %b %Y})"
    fname = f"{report_type}_{s:%Y%m%d}_{e:%Y%m%d}"
    if format != "json":
        audit(db, cu, "report.exported", "report", None, {"report": report_type, "format": format})
        db.commit()
    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow([f"{title} — {cu.clinic.name}", period])
        w.writerow([])
        w.writerow(data["columns"])
        for r in data["rows"]:
            w.writerow([_csv_safe(c) for c in r])
        return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{fname}.csv"'})
    if format == "pdf":
        pdf = table_report_pdf(cu.clinic, title, period, data["columns"], data["rows"], data.get("summary"))
        return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{fname}.pdf"'})
    return {"key": report_type, "title": title, "period": period, "start": s, "end": e, "group_by": group_by, **data}
