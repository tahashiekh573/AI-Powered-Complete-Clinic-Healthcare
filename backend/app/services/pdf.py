"""PDF generation (invoices, receipts, reports) with ReportLab."""
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.models import Clinic, Invoice, Payment
from app.services import storage
from app.services.clinic import clinic_now, clinic_settings, method_label

BRAND = colors.HexColor("#0369a1")
TEAL = colors.HexColor("#0d9488")
MUTED = colors.HexColor("#64748b")
LINE = colors.HexColor("#e2e8f0")

styles = getSampleStyleSheet()
H1 = ParagraphStyle("h1", parent=styles["Heading1"], textColor=BRAND, fontSize=18, spaceAfter=2)
SMALL = ParagraphStyle("small", parent=styles["Normal"], fontSize=8.5, textColor=MUTED, leading=11)
NORMAL = ParagraphStyle("n", parent=styles["Normal"], fontSize=9.5, leading=12)
RIGHT = ParagraphStyle("r", parent=NORMAL, alignment=2)


def _fmt(clinic: Clinic, v) -> str:
    return f"{clinic.currency} {float(v or 0):,.2f}"


def _footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(MUTED)
    canvas.drawString(15 * mm, 10 * mm, "Taha Clinic Management System")
    canvas.drawRightString(doc.pagesize[0] - 15 * mm, 10 * mm, f"Page {doc.page}")
    canvas.restoreState()


def _header(clinic: Clinic, title: str, subtitle: str = "") -> list:
    left = [Paragraph(f"<b>{clinic.name}</b>", ParagraphStyle("cn", parent=NORMAL, fontSize=13, textColor=BRAND)),
            Paragraph(clinic.address.replace("\n", "<br/>") if clinic.address else "", SMALL),
            Paragraph(" · ".join(x for x in [clinic.phone, clinic.email] if x), SMALL)]
    logo = None
    if clinic.logo_path:
        try:
            logo = Image(str(storage.resolve(clinic.logo_path)), width=18 * mm, height=18 * mm, kind="proportional")
        except Exception:  # noqa: BLE001
            logo = None
    right = [Paragraph(f"<b>{title}</b>", ParagraphStyle("t", parent=H1, alignment=2)), Paragraph(subtitle, ParagraphStyle("s", parent=SMALL, alignment=2))]
    cells = [[logo, left, right]] if logo else [[left, right]]
    widths = [22 * mm, 88 * mm, 70 * mm] if logo else [105 * mm, 75 * mm]
    t = Table(cells, colWidths=widths)
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, 0), 1.2, BRAND),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    return [t, Spacer(1, 8)]


def invoice_pdf(clinic: Clinic, inv: Invoice) -> bytes:
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm, bottomMargin=18 * mm,
                            title=f"Invoice {inv.invoice_number}", author="Taha Clinic Management System")
    cfg = clinic_settings(clinic)["billing"]
    p = inv.patient
    els = _header(clinic, "INVOICE", f"{inv.invoice_number}<br/>Status: {inv.status.replace('_', ' ').title()}")
    meta = Table([
        [Paragraph("<b>Billed to</b>", SMALL), Paragraph("<b>Invoice details</b>", SMALL)],
        [Paragraph(f"{p.full_name}<br/>{p.patient_code}<br/>{p.phone}<br/>{p.email or ''}", NORMAL),
         Paragraph(f"Issue date: {inv.issue_date:%d %b %Y}<br/>Due date: {inv.due_date.strftime('%d %b %Y') if inv.due_date else '—'}"
                   f"<br/>Doctor: {inv.doctor.full_name if inv.doctor else '—'}", NORMAL)],
    ], colWidths=[90 * mm, 90 * mm])
    meta.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    els += [meta, Spacer(1, 10)]
    rows = [["#", "Description", "Qty", "Unit price", "Amount"]]
    for i, it in enumerate(inv.items, 1):
        rows.append([str(i), Paragraph(it.description, NORMAL), f"{float(it.quantity):g}", _fmt(clinic, it.unit_price), _fmt(clinic, it.amount)])
    t = Table(rows, colWidths=[10 * mm, 88 * mm, 16 * mm, 33 * mm, 33 * mm], repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), BRAND), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("ALIGN", (2, 0), (-1, -1), "RIGHT"), ("LINEBELOW", (0, 1), (-1, -1), 0.4, LINE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    els += [t, Spacer(1, 8)]
    totals = [["Subtotal", _fmt(clinic, inv.subtotal)]]
    if float(inv.discount_amount):
        label = f"Discount ({float(inv.discount_value):g}%)" if inv.discount_type == "percent" else "Discount"
        totals.append([label, "- " + _fmt(clinic, inv.discount_amount)])
    if float(inv.tax_amount):
        totals.append([f"{cfg.get('tax_label', 'Tax')} ({float(inv.tax_rate):g}%)", _fmt(clinic, inv.tax_amount)])
    totals += [["Total", _fmt(clinic, inv.total)], ["Paid", _fmt(clinic, inv.amount_paid)]]
    if float(inv.amount_refunded):
        totals.append(["Refunded", _fmt(clinic, inv.amount_refunded)])
    totals.append(["Balance due", _fmt(clinic, inv.balance)])
    tt = Table(totals, colWidths=[45 * mm, 35 * mm], hAlign="RIGHT")
    tt.setStyle(TableStyle([("ALIGN", (1, 0), (1, -1), "RIGHT"), ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                            ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"), ("LINEABOVE", (0, -1), (-1, -1), 1, BRAND),
                            ("TEXTCOLOR", (0, -1), (-1, -1), BRAND)]))
    els.append(tt)
    if inv.payments:
        els += [Spacer(1, 12), Paragraph("<b>Payment history</b>", NORMAL), Spacer(1, 4)]
        prow = [["Date", "Type", "Method", "Reference", "Amount"]] + [
            [f"{x.paid_at:%d %b %Y}", x.kind.title(), method_label(x.method), x.reference or "—", _fmt(clinic, x.amount)]
            for x in inv.payments]
        pt = Table(prow, colWidths=[30 * mm, 22 * mm, 35 * mm, 55 * mm, 38 * mm])
        pt.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8.5), ("TEXTCOLOR", (0, 0), (-1, 0), MUTED),
                                ("LINEBELOW", (0, 0), (-1, -1), 0.3, LINE), ("ALIGN", (-1, 0), (-1, -1), "RIGHT")]))
        els.append(pt)
    if inv.notes:
        els += [Spacer(1, 10), Paragraph(f"<b>Notes:</b> {inv.notes}", SMALL)]
    if cfg.get("payment_instructions") and float(inv.balance or 0) > 0:
        els += [Spacer(1, 10), Paragraph("<b>How to pay</b>", NORMAL),
                Paragraph(escape(cfg["payment_instructions"]).replace("\n", "<br/>"), SMALL)]
    els += [Spacer(1, 16), Paragraph(cfg.get("invoice_footer", ""), SMALL)]
    doc.build(els, onFirstPage=_footer, onLaterPages=_footer)
    return buf.getvalue()


def receipt_pdf(clinic: Clinic, pay: Payment) -> bytes:
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm, bottomMargin=18 * mm,
                            title=f"Receipt {pay.id}")
    inv = pay.invoice
    kind = "REFUND RECEIPT" if pay.kind == "refund" else "PAYMENT RECEIPT"
    els = _header(clinic, kind, f"Receipt #R-{pay.id:06d}<br/>{pay.paid_at:%d %b %Y %H:%M} UTC")
    rows = [
        ["Patient", f"{inv.patient.full_name} ({inv.patient.patient_code})"],
        ["Invoice", inv.invoice_number],
        ["Amount " + ("refunded" if pay.kind == "refund" else "received"), _fmt(clinic, pay.amount)],
        ["Payment method", method_label(pay.method)],
        ["Reference", pay.reference or "—"],
        ["Invoice total", _fmt(clinic, inv.total)],
        ["Remaining balance", _fmt(clinic, inv.balance)],
        ["Recorded by", pay.recorded_by.full_name if pay.recorded_by else "—"],
    ]
    if pay.notes:
        rows.append(["Notes", pay.notes])
    t = Table(rows, colWidths=[55 * mm, 120 * mm])
    t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 10), ("TEXTCOLOR", (0, 0), (0, -1), MUTED),
                           ("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE), ("TOPPADDING", (0, 0), (-1, -1), 6),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 6), ("FONTNAME", (1, 2), (1, 2), "Helvetica-Bold")]))
    els += [Spacer(1, 6), t, Spacer(1, 18), Paragraph("Thank you. This receipt was generated electronically.", SMALL)]
    doc.build(els, onFirstPage=_footer, onLaterPages=_footer)
    return buf.getvalue()


def table_report_pdf(clinic: Clinic, title: str, period: str, columns: list[str], rows: list[list], summary: dict | None = None) -> bytes:
    buf = BytesIO()
    wide = len(columns) > 6
    size = landscape(A4) if wide else A4
    doc = SimpleDocTemplate(buf, pagesize=size, leftMargin=12 * mm, rightMargin=12 * mm, topMargin=14 * mm, bottomMargin=16 * mm, title=title)
    els = _header(clinic, title.upper(), f"{period}<br/>Generated {clinic_now(clinic):%d %b %Y %H:%M}")
    if summary:
        items = list(summary.items())
        cells = [[Paragraph(f"<font size=8 color='#64748b'>{k}</font><br/><b>{v}</b>", NORMAL) for k, v in items[i:i + 4]]
                 for i in range(0, len(items), 4)]
        for c in cells:
            c += [""] * (4 - len(c))
        st = Table(cells, colWidths=[(size[0] - 24 * mm) / 4] * 4)
        st.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, LINE), ("INNERGRID", (0, 0), (-1, -1), 0.5, LINE),
                                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")), ("TOPPADDING", (0, 0), (-1, -1), 6)]))
        els += [st, Spacer(1, 10)]
    data = [columns] + [[Paragraph(str(c), ParagraphStyle("c", parent=NORMAL, fontSize=8)) for c in r] for r in rows]
    if len(data) == 1:
        data.append(["No data for this period"] + [""] * (len(columns) - 1))
    t = Table(data, repeatRows=1, colWidths=[(size[0] - 24 * mm) / len(columns)] * len(columns))
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), BRAND), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                           ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8),
                           ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                           ("LINEBELOW", (0, 0), (-1, -1), 0.3, LINE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    els.append(t)
    doc.build(els, onFirstPage=_footer, onLaterPages=_footer)
    return buf.getvalue()
