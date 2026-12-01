"""PDF generation with ReportLab: invoices, payment receipts and appointment slips styled like real printed
clinic stationery (letterhead, numbered document box, amount in words, status stamp, QR verification code and
signature block), plus tabular reports."""
from datetime import datetime, timezone
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Flowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.models import Appointment, Clinic, Invoice, Payment
from app.services import storage
from app.services.clinic import clinic_now, clinic_settings, clinic_tz, method_label

BRAND = colors.HexColor("#0369a1")
BRAND_DARK = colors.HexColor("#0c4a6e")
TEAL = colors.HexColor("#0d9488")
INK = colors.HexColor("#0f172a")
MUTED = colors.HexColor("#64748b")
LINE = colors.HexColor("#cbd5e1")
SOFT = colors.HexColor("#f1f5f9")
GREEN = colors.HexColor("#15803d")
RED = colors.HexColor("#b91c1c")
AMBER = colors.HexColor("#b45309")

PAGE_W, PAGE_H = A4
MARGIN = 16 * mm
CONTENT_W = PAGE_W - 2 * MARGIN
HEADER_H = 46 * mm

styles = getSampleStyleSheet()
H1 = ParagraphStyle("h1", parent=styles["Heading1"], textColor=BRAND, fontSize=18, spaceAfter=2)
SMALL = ParagraphStyle("small", parent=styles["Normal"], fontSize=8.5, textColor=MUTED, leading=11)
NORMAL = ParagraphStyle("n", parent=styles["Normal"], fontSize=9.5, leading=13, textColor=INK)
LABEL = ParagraphStyle("lbl", parent=NORMAL, fontSize=7.5, textColor=MUTED, leading=10, fontName="Helvetica-Bold")
BIG = ParagraphStyle("big", parent=NORMAL, fontSize=11, leading=16)
RIGHT = ParagraphStyle("r", parent=NORMAL, alignment=2)

CURRENCY_WORDS = {
    "PKR": ("Rupees", "Paisa"), "INR": ("Rupees", "Paise"), "USD": ("US Dollars", "Cents"), "EUR": ("Euros", "Cents"),
    "GBP": ("Pounds", "Pence"), "AED": ("Dirhams", "Fils"), "SAR": ("Riyals", "Halalas"), "BDT": ("Taka", "Poisha"),
}
_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve", "Thirteen",
         "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return (_TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else "")).strip()
    if n < 1000:
        return _ONES[n // 100] + " Hundred" + (" " + _words(n % 100) if n % 100 else "")
    for size, name in ((1_000_000_000, "Billion"), (1_000_000, "Million"), (1000, "Thousand")):
        if n >= size:
            return _words(n // size) + f" {name}" + (" " + _words(n % size) if n % size else "")
    return ""


def amount_in_words(amount, currency: str) -> str:
    """e.g. 4500.5 PKR -> 'Rupees Four Thousand Five Hundred and Fifty Paisa Only'."""
    major_name, minor_name = CURRENCY_WORDS.get((currency or "").upper(), (currency or "", "Cents"))
    cents = int(round(float(amount or 0) * 100))
    major, minor = divmod(abs(cents), 100)
    text = f"{major_name} {_words(major) or 'Zero'}"
    if minor:
        text += f" and {_words(minor)} {minor_name}"
    return text + " Only"


def _fmt(clinic: Clinic, v) -> str:
    return f"{clinic.currency} {float(v or 0):,.2f}"


def _p(text: str, style=NORMAL) -> Paragraph:
    return Paragraph(text, style)


def _e(text) -> str:
    return escape(str(text or ""))


def _initials(name: str) -> str:
    parts = [w for w in name.replace("-", " ").split() if w[:1].isalpha()]
    return "".join(w[0] for w in parts[:2]).upper() or "C"


# ------------------------------------------------------------------------------------------- page decoration
class _Stationery:
    """Draws the letterhead, document box, watermark, stamp and footer on every page."""

    def __init__(self, clinic: Clinic, title: str, number: str, date_text: str):
        self.clinic, self.title, self.number, self.date_text = clinic, title, number, date_text

    def __call__(self, c, doc):
        cl = self.clinic
        c.saveState()
        # top colour band
        c.setFillColor(BRAND_DARK)
        c.rect(0, PAGE_H - 7 * mm, PAGE_W, 7 * mm, stroke=0, fill=1)
        c.setFillColor(TEAL)
        c.rect(PAGE_W * 0.62, PAGE_H - 7 * mm, PAGE_W * 0.38, 7 * mm, stroke=0, fill=1)

        # logo (uploaded image or an initials seal)
        top = PAGE_H - 13 * mm
        x = MARGIN
        drawn = False
        if cl.logo_path:
            try:
                c.drawImage(str(storage.resolve(cl.logo_path)), x, top - 20 * mm, 20 * mm, 20 * mm,
                            preserveAspectRatio=True, mask="auto")
                drawn = True
            except Exception:  # noqa: BLE001
                drawn = False
        if not drawn:
            c.setFillColor(BRAND)
            c.circle(x + 10 * mm, top - 10 * mm, 10 * mm, stroke=0, fill=1)
            c.setStrokeColor(colors.white)
            c.setLineWidth(1.2)
            c.circle(x + 10 * mm, top - 10 * mm, 8.6 * mm, stroke=1, fill=0)
            c.setFillColor(colors.white)
            c.setFont("Helvetica-Bold", 15)
            c.drawCentredString(x + 10 * mm, top - 12.3 * mm, _initials(cl.name))

        # clinic identity
        tx = x + 25 * mm
        c.setFillColor(BRAND_DARK)
        c.setFont("Helvetica-Bold", 16)
        c.drawString(tx, top - 6 * mm, cl.name[:48])
        c.setFillColor(MUTED)
        c.setFont("Helvetica", 8.5)
        addr = ", ".join(p for p in [(cl.address or "").replace("\n", ", "), cl.city, cl.country] if p)
        c.drawString(tx, top - 11.5 * mm, addr[:80])
        contact = "   ".join(p for p in [f"Tel: {cl.phone}" if cl.phone else "", cl.email, cl.website] if p)
        c.drawString(tx, top - 16 * mm, contact[:95])

        # document box (title, number, date)
        bw, bh = 58 * mm, 24 * mm
        bx, by = PAGE_W - MARGIN - bw, top - bh + 2 * mm
        c.setFillColor(SOFT)
        c.setStrokeColor(LINE)
        c.roundRect(bx, by, bw, bh, 2.5 * mm, stroke=1, fill=1)
        c.setFillColor(BRAND)
        c.roundRect(bx, by + bh - 8 * mm, bw, 8 * mm, 2.5 * mm, stroke=0, fill=1)
        c.rect(bx, by + bh - 8 * mm, bw, 3 * mm, stroke=0, fill=1)
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 10.5)
        c.drawCentredString(bx + bw / 2, by + bh - 5.6 * mm, self.title)
        c.setFillColor(MUTED)
        c.setFont("Helvetica", 7.5)
        c.drawString(bx + 4 * mm, by + 10 * mm, "No.")
        c.drawString(bx + 4 * mm, by + 4 * mm, "Date")
        c.setFillColor(INK)
        c.setFont("Helvetica-Bold", 9.5)
        c.drawRightString(bx + bw - 4 * mm, by + 10 * mm, self.number)
        c.setFont("Helvetica", 9)
        c.drawRightString(bx + bw - 4 * mm, by + 4 * mm, self.date_text)

        # divider under the letterhead
        c.setStrokeColor(BRAND)
        c.setLineWidth(1.4)
        c.line(MARGIN, PAGE_H - HEADER_H + 4 * mm, PAGE_W - MARGIN, PAGE_H - HEADER_H + 4 * mm)
        c.setStrokeColor(TEAL)
        c.setLineWidth(0.6)
        c.line(MARGIN, PAGE_H - HEADER_H + 3 * mm, PAGE_W - MARGIN, PAGE_H - HEADER_H + 3 * mm)

        # demo watermark: demo clinics must never produce documents that look genuine
        if cl.is_demo:
            c.saveState()
            c.setFillColor(colors.Color(0.8, 0.1, 0.1, alpha=0.07))
            c.setFont("Helvetica-Bold", 64)
            c.translate(PAGE_W / 2, PAGE_H / 2 - 20 * mm)
            c.rotate(32)
            c.drawCentredString(0, 0, "DEMO · SAMPLE")
            c.restoreState()

        # footer
        c.setStrokeColor(LINE)
        c.setLineWidth(0.5)
        c.line(MARGIN, 15 * mm, PAGE_W - MARGIN, 15 * mm)
        c.setFillColor(MUTED)
        c.setFont("Helvetica", 7.2)
        c.drawString(MARGIN, 10.5 * mm, "This is a computer-generated document and is valid without a physical signature.")
        c.drawRightString(PAGE_W - MARGIN, 10.5 * mm, f"Page {doc.page}")
        c.setFont("Helvetica", 6.8)
        c.drawString(MARGIN, 7 * mm, f"Printed {clinic_now(cl):%d %b %Y %H:%M} · Taha Clinic Management System")
        c.setFillColor(BRAND_DARK)
        c.rect(0, 0, PAGE_W, 2.5 * mm, stroke=0, fill=1)
        c.restoreState()


class Stamp(Flowable):
    """A rubber-stamp style status mark (PAID, UNPAID, CONFIRMED...) drawn inline, so it never covers text."""

    def __init__(self, text: str, color: colors.Color):
        super().__init__()
        self.text, self.color = text, color
        self.w = max(36 * mm, len(text) * 3.6 * mm + 10 * mm)
        self.width, self.height = self.w + 8 * mm, 26 * mm

    def draw(self):
        c = self.canv
        c.saveState()
        c.translate(self.width / 2, self.height / 2)
        c.rotate(12)
        c.setStrokeColor(self.color)
        c.setFillColor(self.color)
        c.setLineWidth(2.2)
        c.roundRect(-self.w / 2, -6.5 * mm, self.w, 13 * mm, 2 * mm, stroke=1, fill=0)
        c.setLineWidth(0.7)
        c.roundRect(-self.w / 2 + 1.3 * mm, -5.2 * mm, self.w - 2.6 * mm, 10.4 * mm, 1.5 * mm, stroke=1, fill=0)
        c.setFont("Helvetica-Bold", 16 if len(self.text) < 14 else 13)
        c.drawCentredString(0, -2.1 * mm, self.text)
        c.restoreState()


def _local(clinic: Clinic, utc_naive: datetime) -> datetime:
    """Stored timestamps are naive UTC; documents show the clinic's local time."""
    return utc_naive.replace(tzinfo=timezone.utc).astimezone(clinic_tz(clinic))


def _doc(buf, title: str) -> SimpleDocTemplate:
    return SimpleDocTemplate(buf, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=HEADER_H,
                             bottomMargin=22 * mm, title=title, author="Taha Clinic Management System")


def _qr(payload: str, size: float = 26 * mm) -> Drawing:
    w = QrCodeWidget(payload)
    b = w.getBounds()
    d = Drawing(size, size, transform=[size / (b[2] - b[0]), 0, 0, size / (b[3] - b[1]), 0, 0])
    d.add(w)
    return d


def _boxes(left_title: str, left_html: str, right_title: str, right_html: str) -> Table:
    t = Table([[_p(left_title, LABEL), _p(right_title, LABEL)], [_p(left_html), _p(right_html)]],
              colWidths=[CONTENT_W / 2 - 2 * mm, CONTENT_W / 2 - 2 * mm], hAlign="LEFT")
    t.setStyle(TableStyle([
        ("BOX", (0, 0), (0, -1), 0.6, LINE), ("BOX", (1, 0), (1, -1), 0.6, LINE),
        ("BACKGROUND", (0, 0), (-1, 0), SOFT), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
    ]))
    return t


def _kv(rows: list[tuple[str, str]]) -> str:
    return "<br/>".join(f"<font color='#64748b'>{k}:</font> {v}" for k, v in rows if v)


def _items_table(clinic: Clinic, inv: Invoice) -> Table:
    rows = [["#", "Description", "Qty", "Rate", "Amount"]]
    for i, it in enumerate(inv.items, 1):
        rows.append([str(i), _p(_e(it.description)), f"{float(it.quantity):g}", f"{float(it.unit_price):,.2f}", f"{float(it.amount):,.2f}"])
    t = Table(rows, colWidths=[9 * mm, CONTENT_W - 9 * mm - 16 * mm - 30 * mm - 32 * mm, 16 * mm, 30 * mm, 32 * mm], repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), BRAND), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("ALIGN", (2, 0), (-1, -1), "RIGHT"), ("ALIGN", (0, 0), (0, -1), "CENTER"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, LINE), ("BOX", (0, 0), (-1, -1), 0.6, LINE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return t


def _totals(rows: list[tuple[str, str]], bold_last: bool = True) -> Table:
    t = Table([[_p(k, RIGHT), _p(v, RIGHT)] for k, v in rows], colWidths=[48 * mm, 38 * mm], hAlign="RIGHT")
    style = [("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
             ("LINEBELOW", (0, 0), (-1, -2), 0.3, LINE)]
    if bold_last:
        style += [("BACKGROUND", (0, -1), (-1, -1), BRAND), ("TEXTCOLOR", (0, -1), (-1, -1), colors.white)]
    t.setStyle(TableStyle(style))
    if bold_last:
        last = rows[-1]
        t._cellvalues[-1] = [_p(f"<b><font color='white'>{last[0]}</font></b>", RIGHT),
                             _p(f"<b><font color='white'>{last[1]}</font></b>", RIGHT)]
    return t


def _signature_row(qr_payload: str, qr_caption: str, signer: str, signer_role: str,
                   stamp: tuple[str, colors.Color] | None = None) -> Table:
    qr = Table([[_qr(qr_payload)], [_p(qr_caption, ParagraphStyle("qc", parent=SMALL, fontSize=7, alignment=1))]],
               colWidths=[34 * mm])
    qr.setStyle(TableStyle([("ALIGN", (0, 0), (-1, -1), "CENTER"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    sign = Table([[""], [_p(f"<b>{_e(signer)}</b>", ParagraphStyle("sg", parent=NORMAL, alignment=1))],
                  [_p(signer_role, ParagraphStyle("sr", parent=SMALL, alignment=1))]], colWidths=[62 * mm], rowHeights=[16 * mm, None, None])
    sign.setStyle(TableStyle([("LINEBELOW", (0, 0), (0, 0), 0.8, INK), ("ALIGN", (0, 0), (-1, -1), "CENTER")]))
    t = Table([[qr, Stamp(*stamp) if stamp else "", sign]], colWidths=[36 * mm, CONTENT_W - 36 * mm - 64 * mm, 64 * mm])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "BOTTOM"), ("ALIGN", (1, 0), (1, 0), "CENTER")]))
    return t


def _invoice_stamp(inv: Invoice) -> tuple[str, colors.Color]:
    return {"paid": ("PAID", GREEN), "partially_paid": ("PARTIALLY PAID", AMBER), "void": ("VOID", MUTED),
            "refunded": ("REFUNDED", RED), "draft": ("DRAFT", MUTED)}.get(inv.status, ("UNPAID", RED))


# ------------------------------------------------------------------------------------------------ invoice
def invoice_pdf(clinic: Clinic, inv: Invoice) -> bytes:
    buf = BytesIO()
    doc = _doc(buf, f"Invoice {inv.invoice_number}")
    cfg = clinic_settings(clinic)["billing"]
    p = inv.patient
    deco = _Stationery(clinic, "INVOICE", inv.invoice_number, f"{inv.issue_date:%d %b %Y}")
    els = [
        _boxes("BILL TO", f"<b>{_e(p.full_name)}</b><br/>" + _kv([("Patient ID", p.patient_code), ("Phone", _e(p.phone)),
                                                                     ("Email", _e(p.email)), ("Address", _e(p.address))]),
               "INVOICE DETAILS", _kv([("Invoice no.", inv.invoice_number), ("Issue date", f"{inv.issue_date:%d %b %Y}"),
                                       ("Due date", inv.due_date.strftime("%d %b %Y") if inv.due_date else "On receipt"),
                                       ("Consultant", _e(inv.doctor.full_name) if inv.doctor else ""),
                                       ("Status", inv.status.replace("_", " ").title())])),
        Spacer(1, 9), _items_table(clinic, inv), Spacer(1, 6),
    ]
    totals = [("Subtotal", _fmt(clinic, inv.subtotal))]
    if float(inv.discount_amount):
        label = f"Discount ({float(inv.discount_value):g}%)" if inv.discount_type == "percent" else "Discount"
        totals.append((label, "- " + _fmt(clinic, inv.discount_amount)))
    if float(inv.tax_amount):
        totals.append((f"{_e(cfg.get('tax_label', 'Tax'))} ({float(inv.tax_rate):g}%)", _fmt(clinic, inv.tax_amount)))
    totals.append(("Total", _fmt(clinic, inv.total)))
    totals.append(("Paid", _fmt(clinic, inv.amount_paid)))
    if float(inv.amount_refunded):
        totals.append(("Refunded", _fmt(clinic, inv.amount_refunded)))
    totals.append(("Balance due", _fmt(clinic, inv.balance)))
    words = Table([[_p(f"<font color='#64748b' size='7.5'><b>AMOUNT IN WORDS</b></font><br/>"
                       f"<b>{amount_in_words(inv.total, clinic.currency)}</b>")]], colWidths=[CONTENT_W - 92 * mm])
    words.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, LINE), ("BACKGROUND", (0, 0), (-1, -1), SOFT),
                               ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    row = Table([[words, _totals(totals)]], colWidths=[CONTENT_W - 88 * mm, 88 * mm])
    row.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    els.append(row)

    payments = [x for x in inv.payments]
    if payments:
        els += [Spacer(1, 10), _p("<b>Payment history</b>"), Spacer(1, 3)]
        prow = [["Receipt", "Date", "Type", "Method", "Reference", "Amount"]] + [
            [f"R-{x.id:06d}", f"{_local(clinic, x.paid_at):%d %b %Y}", x.kind.title(), method_label(x.method), _p(_e(x.reference or "—"), SMALL),
             _fmt(clinic, x.amount)] for x in payments]
        pt = Table(prow, colWidths=[22 * mm, 24 * mm, 18 * mm, 30 * mm, CONTENT_W - 22 * mm - 24 * mm - 18 * mm - 30 * mm - 32 * mm, 32 * mm])
        pt.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8.5), ("TEXTCOLOR", (0, 0), (-1, 0), MUTED),
                                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                                ("LINEBELOW", (0, 0), (-1, -1), 0.3, LINE), ("ALIGN", (-1, 0), (-1, -1), "RIGHT")]))
        els.append(pt)
    if inv.notes:
        els += [Spacer(1, 8), _p(f"<b>Notes:</b> {_e(inv.notes)}", SMALL)]
    if cfg.get("payment_instructions") and float(inv.balance or 0) > 0:
        els += [Spacer(1, 8), _p("<b>How to pay</b>"), _p(_e(cfg["payment_instructions"]).replace("\n", "<br/>"), SMALL)]
    signer = inv.payments[-1].recorded_by.full_name if inv.payments and inv.payments[-1].recorded_by else clinic.name
    els += [Spacer(1, 14), _signature_row(
        f"{clinic.name} | Invoice {inv.invoice_number} | {inv.issue_date:%Y-%m-%d} | Total {_fmt(clinic, inv.total)} | Status {inv.status}",
        "Scan to verify", signer, "Authorized signature", _invoice_stamp(inv))]
    if cfg.get("invoice_footer"):
        els += [Spacer(1, 8), _p(_e(cfg["invoice_footer"]), ParagraphStyle("ft", parent=SMALL, alignment=1))]
    doc.build(els, onFirstPage=deco, onLaterPages=deco)
    return buf.getvalue()


# ------------------------------------------------------------------------------------------------ receipt
def receipt_pdf(clinic: Clinic, pay: Payment) -> bytes:
    buf = BytesIO()
    doc = _doc(buf, f"Receipt R-{pay.id:06d}")
    inv = pay.invoice
    p = inv.patient
    refund = pay.kind == "refund"
    stamp = ("REFUNDED", RED) if refund else (("PAID", GREEN) if float(inv.balance or 0) <= 0 else ("RECEIVED", BRAND))
    paid_local = _local(clinic, pay.paid_at)
    deco = _Stationery(clinic, "REFUND VOUCHER" if refund else "PAYMENT RECEIPT", f"R-{pay.id:06d}", f"{paid_local:%d %b %Y}")
    received_by = pay.recorded_by.full_name if pay.recorded_by else "Accounts"
    els = [
        _boxes("RECEIVED FROM" if not refund else "REFUNDED TO",
               f"<b>{_e(p.full_name)}</b><br/>" + _kv([("Patient ID", p.patient_code), ("Phone", _e(p.phone)), ("Email", _e(p.email))]),
               "PAYMENT DETAILS",
               _kv([("Against invoice", inv.invoice_number), ("Payment mode", method_label(pay.method)),
                    ("Transaction ref.", _e(pay.reference)), ("Date & time", f"{paid_local:%d %b %Y, %I:%M %p}"),
                    ("Received by" if not refund else "Authorized by",
                     _e(pay.authorized_by.full_name if refund and pay.authorized_by else received_by))])),
        Spacer(1, 10),
    ]
    sentence = (f"Received with thanks from <b>{_e(p.full_name)}</b> the sum of <b>{amount_in_words(pay.amount, clinic.currency)}</b> "
                f"by {method_label(pay.method)} against invoice <b>{inv.invoice_number}</b>.") if not refund else (
                f"Refunded to <b>{_e(p.full_name)}</b> the sum of <b>{amount_in_words(pay.amount, clinic.currency)}</b> "
                f"by {method_label(pay.method)} against invoice <b>{inv.invoice_number}</b>.")
    amount_box = Table([[_p("<font size='7.5' color='white'><b>AMOUNT</b></font>", ParagraphStyle("ab", parent=NORMAL, alignment=1))],
                        [_p(f"<font size='15' color='white'><b>{_fmt(clinic, pay.amount)}</b></font>",
                            ParagraphStyle("av", parent=NORMAL, alignment=1, leading=19))]], colWidths=[52 * mm])
    amount_box.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), RED if refund else GREEN),
                                    ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    line = Table([[_p(sentence, BIG), amount_box]], colWidths=[CONTENT_W - 56 * mm, 56 * mm])
    line.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("BOX", (0, 0), (-1, -1), 0.6, LINE),
                              ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    els += [line, Spacer(1, 10), _p("<b>Invoice particulars</b>"), Spacer(1, 3), _items_table(clinic, inv), Spacer(1, 6)]
    summary = []
    if float(inv.discount_amount) or float(inv.tax_amount):
        summary.append(("Subtotal", _fmt(clinic, inv.subtotal)))
    if float(inv.discount_amount):
        summary.append(("Discount", "- " + _fmt(clinic, inv.discount_amount)))
    if float(inv.tax_amount):
        summary.append((_e(clinic_settings(clinic)["billing"].get("tax_label", "Tax")), _fmt(clinic, inv.tax_amount)))
    summary += [("Invoice total", _fmt(clinic, inv.total)), ("Total paid to date", _fmt(clinic, inv.amount_paid))]
    if float(inv.amount_refunded):
        summary.append(("Refunded", _fmt(clinic, inv.amount_refunded)))
    summary.append(("Balance outstanding", _fmt(clinic, inv.balance)))
    els.append(_totals(summary))
    if pay.notes:
        els += [Spacer(1, 6), _p(f"<b>Remarks:</b> {_e(pay.notes)}", SMALL)]
    els += [Spacer(1, 16), _signature_row(
        f"{clinic.name} | Receipt R-{pay.id:06d} | {pay.paid_at:%Y-%m-%d %H:%M} | {pay.kind} {_fmt(clinic, pay.amount)} | "
        f"Invoice {inv.invoice_number} | Patient {p.patient_code}",
        "Scan to verify this receipt", received_by, "Cashier / Authorized signature", stamp),
        Spacer(1, 8), _p("Please keep this receipt for your records. Payments are non-transferable.",
                         ParagraphStyle("tk", parent=SMALL, alignment=1))]
    doc.build(els, onFirstPage=deco, onLaterPages=deco)
    return buf.getvalue()


# ------------------------------------------------------------------------------------------ appointment slip
SLIP_STAMP = {"pending": ("AWAITING CONFIRMATION", AMBER), "confirmed": ("CONFIRMED", GREEN), "checked_in": ("CHECKED IN", GREEN),
              "in_progress": ("IN PROGRESS", BRAND), "completed": ("COMPLETED", GREEN), "cancelled": ("CANCELLED", RED),
              "no_show": ("MISSED", RED)}


def appointment_slip_pdf(clinic: Clinic, a: Appointment) -> bytes:
    buf = BytesIO()
    doc = _doc(buf, f"Appointment APT-{a.id:06d}")
    p, d = a.patient, a.doctor
    deco = _Stationery(clinic, "APPOINTMENT SLIP", f"APT-{a.id:06d}", f"{_local(clinic, a.created_at):%d %b %Y}")
    cells = [
        [_p("DATE", LABEL), _p("TIME", LABEL), _p("TOKEN / QUEUE", LABEL)],
        [_p(f"<font size='13'><b>{a.starts_at:%a, %d %b %Y}</b></font>", ParagraphStyle("x", parent=NORMAL, leading=17)),
         _p(f"<font size='13'><b>{a.starts_at:%I:%M %p} – {a.ends_at:%I:%M %p}</b></font>", ParagraphStyle("y", parent=NORMAL, leading=17)),
         _p(f"<font size='13'><b>{'#' + str(a.queue_number) if a.queue_number else 'At check-in'}</b></font>",
            ParagraphStyle("z", parent=NORMAL, leading=17))],
    ]
    big = Table(cells, colWidths=[CONTENT_W * 0.36, CONTENT_W * 0.36, CONTENT_W * 0.28])
    big.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 1, BRAND), ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f0f9ff")),
                             ("LINEAFTER", (0, 0), (1, -1), 0.5, LINE), ("TOPPADDING", (0, 0), (-1, -1), 6),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 8), ("LEFTPADDING", (0, 0), (-1, -1), 8)]))
    fee = float(d.consultation_fee or 0) if d else 0
    els = [
        _boxes("PATIENT", f"<b>{_e(p.full_name)}</b><br/>" + _kv([("Patient ID", p.patient_code), ("Phone", _e(p.phone)),
                                                                   ("Gender", (p.gender or "").title()),
                                                                   ("Date of birth", p.date_of_birth.strftime("%d %b %Y") if p.date_of_birth else "")]),
               "CONSULTANT", f"<b>{_e(d.full_name) if d else '—'}</b><br/>" + _kv([
                   ("Speciality", _e(d.specialization) if d else ""), ("Qualifications", _e(d.qualifications) if d else ""),
                   ("Department", _e(a.department.name) if a.department else ""),
                   ("Visit type", a.appointment_type.replace("_", " ").title())])),
        Spacer(1, 10), big, Spacer(1, 10),
    ]
    details = [("Booking reference", f"APT-{a.id:06d}"), ("Booked via", "Patient portal" if a.source == "portal" else "Clinic front desk"),
               ("Reason for visit", _e(a.reason) or "—"), ("Status", SLIP_STAMP.get(a.status, (a.status,))[0].title())]
    if fee:
        details.append(("Consultation fee", f"{_fmt(clinic, fee)} <font color='#64748b'>(payable at the clinic)</font>"))
    if a.status == "cancelled" and a.cancellation_reason:
        details.append(("Cancellation reason", _e(a.cancellation_reason)))
    dt = Table([[_p(k, LABEL), _p(v)] for k, v in details], colWidths=[42 * mm, CONTENT_W - 42 * mm])
    dt.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.3, LINE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                            ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    els += [dt, Spacer(1, 10), _p("<b>Important instructions</b>"), Spacer(1, 2)]
    for tip in ["Please arrive 15 minutes before your appointment time and show this slip at the reception.",
                "Bring your previous prescriptions, reports and a valid ID card.",
                "Online bookings are confirmed by the clinic; you will see the status change in your patient portal.",
                f"To cancel or reschedule, use the patient portal or call {_e(clinic.phone) or 'the clinic'}."]:
        els.append(_p(f"•&nbsp;&nbsp;{tip}", ParagraphStyle("tip", parent=NORMAL, fontSize=9, leftIndent=4, leading=13)))
    els += [Spacer(1, 14), _signature_row(
        f"{clinic.name} | APT-{a.id:06d} | {a.starts_at:%Y-%m-%d %H:%M} | {d.full_name if d else ''} | Patient {p.patient_code}",
        "Show at reception", "Reception desk", clinic.name, SLIP_STAMP.get(a.status, (a.status.upper(), BRAND)))]
    doc.build(els, onFirstPage=deco, onLaterPages=deco)
    return buf.getvalue()


# ------------------------------------------------------------------------------------------------ reports
def _report_footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(MUTED)
    canvas.drawString(12 * mm, 9 * mm, "Taha Clinic Management System")
    canvas.drawRightString(doc.pagesize[0] - 12 * mm, 9 * mm, f"Page {doc.page}")
    canvas.restoreState()


def _report_header(clinic: Clinic, title: str, subtitle: str, width: float) -> list:
    left = [Paragraph(f"<b>{_e(clinic.name)}</b>", ParagraphStyle("cn", parent=NORMAL, fontSize=13, textColor=BRAND)),
            Paragraph(_e(clinic.address).replace("\n", "<br/>"), SMALL),
            Paragraph(" · ".join(_e(x) for x in [clinic.phone, clinic.email] if x), SMALL)]
    right = [Paragraph(f"<b>{title}</b>", ParagraphStyle("t", parent=H1, alignment=2)),
             Paragraph(subtitle, ParagraphStyle("s", parent=SMALL, alignment=2))]
    t = Table([[left, right]], colWidths=[width * 0.58, width * 0.42])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, 0), 1.2, BRAND),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    return [t, Spacer(1, 8)]


def table_report_pdf(clinic: Clinic, title: str, period: str, columns: list[str], rows: list[list], summary: dict | None = None) -> bytes:
    buf = BytesIO()
    wide = len(columns) > 6
    size = landscape(A4) if wide else A4
    width = size[0] - 24 * mm
    doc = SimpleDocTemplate(buf, pagesize=size, leftMargin=12 * mm, rightMargin=12 * mm, topMargin=14 * mm, bottomMargin=16 * mm, title=title)
    els = _report_header(clinic, title.upper(), f"{period}<br/>Generated {clinic_now(clinic):%d %b %Y %H:%M}", width)
    if summary:
        items = list(summary.items())
        cells = [[Paragraph(f"<font size=8 color='#64748b'>{k}</font><br/><b>{v}</b>", NORMAL) for k, v in items[i:i + 4]]
                 for i in range(0, len(items), 4)]
        for c in cells:
            c += [""] * (4 - len(c))
        st = Table(cells, colWidths=[width / 4] * 4)
        st.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, LINE), ("INNERGRID", (0, 0), (-1, -1), 0.5, LINE),
                                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")), ("TOPPADDING", (0, 0), (-1, -1), 6)]))
        els += [st, Spacer(1, 10)]
    data = [columns] + [[Paragraph(_e(c), ParagraphStyle("c", parent=NORMAL, fontSize=8)) for c in r] for r in rows]
    if len(data) == 1:
        data.append(["No data for this period"] + [""] * (len(columns) - 1))
    t = Table(data, repeatRows=1, colWidths=[width / len(columns)] * len(columns))
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), BRAND), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                           ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8),
                           ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                           ("LINEBELOW", (0, 0), (-1, -1), 0.3, LINE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    els.append(t)
    doc.build(els, onFirstPage=_report_footer, onLaterPages=_report_footer)
    return buf.getvalue()


__all__ = ["amount_in_words", "appointment_slip_pdf", "invoice_pdf", "receipt_pdf", "table_report_pdf"]
