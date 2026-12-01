"""Outbound messaging: email (SMTP), SMS and WhatsApp (Twilio).

If a channel is not configured, messages are recorded with status `not_configured` —
we never report a message as sent unless the provider accepted it.
"""
import logging
import re
import smtplib
import ssl
import time
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Clinic, MessageLog, MessageTemplate, Patient
from app.models.base import utcnow
from app.services.clinic import clinic_settings

log = logging.getLogger("tcms.messaging")

EVENTS = {
    "appointment_confirmation": "Appointment confirmation",
    "appointment_reminder": "Appointment reminder",
    "appointment_rescheduled": "Appointment rescheduled",
    "appointment_cancelled": "Appointment cancelled",
    "follow_up_reminder": "Follow-up reminder",
    "payment_reminder": "Payment reminder",
}
CHANNELS = ("email", "sms", "whatsapp")

DEFAULT_TEMPLATES: dict[str, dict[str, str]] = {
    "appointment_confirmation": {
        "subject": "Your appointment at {{clinic_name}} is booked",
        "body": "Hello {{patient_name}}, your appointment with {{doctor_name}} is scheduled for {{date}} at {{time}}. "
                "Please arrive 10 minutes early. — {{clinic_name}} ({{clinic_phone}})",
    },
    "appointment_reminder": {
        "subject": "Reminder: appointment on {{date}} at {{time}}",
        "body": "Hello {{patient_name}}, this is a reminder of your appointment with {{doctor_name}} on {{date}} at {{time}}. — {{clinic_name}}",
    },
    "appointment_rescheduled": {
        "subject": "Your appointment has been rescheduled",
        "body": "Hello {{patient_name}}, your appointment with {{doctor_name}} has been moved to {{date}} at {{time}}. — {{clinic_name}}",
    },
    "appointment_cancelled": {
        "subject": "Your appointment has been cancelled",
        "body": "Hello {{patient_name}}, your appointment with {{doctor_name}} on {{date}} at {{time}} has been cancelled. "
                "Call {{clinic_phone}} to rebook. — {{clinic_name}}",
    },
    "follow_up_reminder": {
        "subject": "Time for your follow-up at {{clinic_name}}",
        "body": "Hello {{patient_name}}, it has been a while since your visit with {{doctor_name}}. "
                "If a follow-up was recommended, please call {{clinic_phone}} to book. — {{clinic_name}}",
    },
    "payment_reminder": {
        "subject": "Payment reminder for invoice {{invoice_number}}",
        "body": "Hello {{patient_name}}, invoice {{invoice_number}} has an outstanding balance of {{amount_due}}. "
                "Please contact {{clinic_name}} at {{clinic_phone}}. Thank you.",
    },
}


class ChannelNotConfigured(Exception):
    pass


@dataclass
class SendResult:
    ok: bool
    provider_id: str = ""
    error: str = ""
    not_configured: bool = False


def render(template: str, ctx: dict) -> str:
    return re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: str(ctx.get(m.group(1), "")), template)


def channel_status() -> dict[str, bool]:
    return {"email": settings.email_configured, "sms": settings.sms_configured, "whatsapp": settings.whatsapp_configured}


# ------------------------------------------------------------------ transports

# After the SMTP server rejects our login, stop retrying for a while: hammering Gmail with a wrong password only floods
# the log and gets the account temporarily blocked (Gmail then answers 454 "too many login attempts").
EMAIL_AUTH_PAUSE_SECONDS = 15 * 60
_email_auth_block: dict = {"until": 0.0, "error": ""}


def send_email(to: str, subject: str, body: str) -> SendResult:
    if not settings.email_configured:
        return SendResult(False, error="Email (SMTP) is not configured. Set SMTP_* variables in the backend .env.", not_configured=True)
    if time.monotonic() < _email_auth_block["until"]:
        return SendResult(False, error=_email_auth_block["error"])
    msg = EmailMessage()
    msg["From"] = settings.SMTP_FROM
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    # Gmail App Passwords are shown with spaces ("abcd efgh ijkl mnop"); the spaces are not part of the password.
    password = settings.SMTP_PASSWORD.replace(" ", "").strip("\"'")
    try:
        ctx = ssl.create_default_context()
        if settings.SMTP_PORT == 465:
            server = smtplib.SMTP_SSL(settings.SMTP_HOST, 465, timeout=20, context=ctx)
        else:
            server = smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=20)
        with server as s:
            s.ehlo()
            if settings.SMTP_TLS and settings.SMTP_PORT != 465:
                s.starttls(context=ctx)
                s.ehlo()
            if settings.SMTP_USER:
                # AUTH LOGIN returns Gmail's real error (e.g. 535 bad credentials) instead of a dropped connection.
                s.user, s.password = settings.SMTP_USER, password
                code, resp = s.auth("LOGIN", s.auth_login, initial_response_ok=False)
            s.send_message(msg)
        return SendResult(True)
    except smtplib.SMTPAuthenticationError as exc:
        hint = (" For Gmail, SMTP_PASSWORD must be a 16-character App Password from https://myaccount.google.com/apppasswords "
                "created for the same Gmail account as SMTP_USER (2-Step Verification must be on), not your normal password."
                if "gmail" in settings.SMTP_HOST else "")
        error = f"Email login rejected ({exc.smtp_code}): username or password not accepted.{hint}"
        _email_auth_block.update(until=time.monotonic() + EMAIL_AUTH_PAUSE_SECONDS, error=error)
        log.warning("Email login rejected by SMTP server (%s); pausing email for %s min",
                    exc.smtp_code, EMAIL_AUTH_PAUSE_SECONDS // 60)
        return SendResult(False, error=error)
    except Exception as exc:  # noqa: BLE001
        log.warning("Email send failed: %s", type(exc).__name__)
        return SendResult(False, error=f"Email delivery failed: {type(exc).__name__}: {str(exc)[:200]}")


def _twilio_send(to: str, from_: str, body: str) -> SendResult:
    url = f"https://api.twilio.com/2010-04-01/Accounts/{settings.TWILIO_ACCOUNT_SID}/Messages.json"
    try:
        r = httpx.post(url, data={"To": to, "From": from_, "Body": body},
                       auth=(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN), timeout=20)
        if r.status_code in (200, 201):
            return SendResult(True, provider_id=r.json().get("sid", ""))
        return SendResult(False, error=f"Provider error {r.status_code}: {r.text[:200]}")
    except httpx.HTTPError as exc:
        return SendResult(False, error=f"Network error: {type(exc).__name__}")


def send_sms(to: str, body: str) -> SendResult:
    if not settings.sms_configured:
        return SendResult(False, error="SMS is not configured. Set TWILIO_* variables in the backend .env.", not_configured=True)
    return _twilio_send(to, settings.TWILIO_SMS_FROM, body)


def wa_number(phone: str) -> str:
    """Normalise to international digits without '+', e.g. '0300 1234567' -> '923001234567'."""
    d = re.sub(r"\D", "", phone or "")
    if d.startswith("00"):
        d = d[2:]
    elif d.startswith("0"):
        d = settings.DEFAULT_COUNTRY_CODE + d[1:]
    return d


def _meta_whatsapp_send(to: str, body: str) -> SendResult:
    """Meta WhatsApp Cloud API (graph.facebook.com). 'sent' means Meta accepted the message for delivery."""
    url = f"https://graph.facebook.com/{settings.META_WA_API_VERSION}/{settings.META_WA_PHONE_NUMBER_ID}/messages"
    number = wa_number(to)
    if len(number) < 10:
        return SendResult(False, error=f"Invalid WhatsApp number: {to}")
    if settings.META_WA_TEMPLATE_NAME:
        # Business-initiated messages (reminders) need an approved template. The template must have one body
        # variable {{1}}; template parameters cannot contain new lines, tabs or more than 4 consecutive spaces.
        text = re.sub(r"\s*\n+\s*", " · ", body).replace("\t", " ")
        text = re.sub(r" {2,}", " ", text)[:1000]
        payload = {"messaging_product": "whatsapp", "to": number, "type": "template",
                   "template": {"name": settings.META_WA_TEMPLATE_NAME, "language": {"code": settings.META_WA_TEMPLATE_LANG},
                                "components": [{"type": "body", "parameters": [{"type": "text", "text": text}]}]}}
    else:
        payload = {"messaging_product": "whatsapp", "to": number, "type": "text", "text": {"preview_url": False, "body": body[:4096]}}
    try:
        r = httpx.post(url, json=payload, headers={"Authorization": f"Bearer {settings.META_WA_ACCESS_TOKEN}"}, timeout=20)
    except httpx.HTTPError as exc:
        return SendResult(False, error=f"Network error contacting WhatsApp: {type(exc).__name__}")
    data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code == 200 and data.get("messages"):
        return SendResult(True, provider_id=data["messages"][0].get("id", ""))
    err = data.get("error", {})
    code = err.get("code")
    msg = err.get("error_data", {}).get("details") or err.get("message") or r.text[:200]
    hint = ""
    if code in (190, 401) or r.status_code == 401:
        hint = " The access token is invalid or expired: create a permanent System User token in Meta Business settings."
    elif code == 131047 or "24 hours" in str(msg) or "re-engagement" in str(msg).lower():
        hint = " Free-form messages only work within 24 h of the patient's last message. Set META_WA_TEMPLATE_NAME to an approved template."
    elif code in (131030, 131026):
        hint = " The number isn't on WhatsApp, or (test mode) isn't in your allowed recipient list."
    return SendResult(False, error=f"WhatsApp error {code or r.status_code}: {msg}.{hint}"[:500])


def send_whatsapp(to: str, body: str) -> SendResult:
    if not settings.whatsapp_configured:
        need = ("META_WA_ACCESS_TOKEN and META_WA_PHONE_NUMBER_ID" if settings.whatsapp_provider == "meta"
                else "TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_WHATSAPP_FROM")
        return SendResult(False, error=f"WhatsApp is not configured. Set {need} in the backend .env.", not_configured=True)
    if settings.whatsapp_provider == "meta":
        return _meta_whatsapp_send(to, body)
    return _twilio_send(f"whatsapp:{to}", f"whatsapp:{settings.TWILIO_WHATSAPP_FROM}", body)


def deliver(log_row: MessageLog) -> None:
    log_row.attempts += 1
    if log_row.channel == "email":
        res = send_email(log_row.recipient, log_row.subject, log_row.body)
    elif log_row.channel == "sms":
        res = send_sms(log_row.recipient, log_row.body)
    else:
        res = send_whatsapp(log_row.recipient, log_row.body)
    if res.ok:
        log_row.status, log_row.sent_at, log_row.provider_id, log_row.error = "sent", utcnow(), res.provider_id, ""
    elif res.not_configured:
        log_row.status, log_row.error = "not_configured", res.error
    else:
        log_row.status, log_row.error = ("failed" if log_row.attempts >= 3 else "queued"), res.error


# ------------------------------------------------------------------ templates & queue

def ensure_default_templates(db: Session, clinic_id: int) -> None:
    existing = {(t.event, t.channel) for t in db.execute(select(MessageTemplate).where(MessageTemplate.clinic_id == clinic_id)).scalars()}
    for event, tpl in DEFAULT_TEMPLATES.items():
        for ch in CHANNELS:
            if (event, ch) not in existing:
                db.add(MessageTemplate(clinic_id=clinic_id, event=event, channel=ch,
                                       subject=tpl["subject"] if ch == "email" else "", body=tpl["body"]))


def base_context(clinic: Clinic) -> dict:
    return {"clinic_name": clinic.name, "clinic_phone": clinic.phone or "", "clinic_address": clinic.address or ""}


def queue_patient_message(
    db: Session, clinic: Clinic, patient: Patient, event: str, ctx: dict,
    appointment_id: int | None = None, invoice_id: int | None = None, scheduled_for: datetime | None = None,
) -> list[MessageLog]:
    """Create MessageLog rows for every enabled channel the patient can be reached on."""
    if not patient.communication_opt_in:
        return []
    cfg = clinic_settings(clinic)["notifications"]
    templates = {
        t.channel: t for t in db.execute(
            select(MessageTemplate).where(MessageTemplate.clinic_id == clinic.id, MessageTemplate.event == event,
                                          MessageTemplate.is_active.is_(True))
        ).scalars()
    }
    full_ctx = {**base_context(clinic), "patient_name": patient.full_name, **ctx}
    out: list[MessageLog] = []
    targets = [
        ("email", cfg.get("email_enabled"), patient.email),
        ("sms", cfg.get("sms_enabled"), patient.phone),
        ("whatsapp", cfg.get("whatsapp_enabled"), patient.phone),
    ]
    for channel, enabled, recipient in targets:
        tpl = templates.get(channel)
        if not enabled or not recipient or not tpl:
            continue
        row = MessageLog(
            clinic_id=clinic.id, patient_id=patient.id, appointment_id=appointment_id, invoice_id=invoice_id,
            event=event, channel=channel, recipient=recipient,
            subject=render(tpl.subject, full_ctx), body=render(tpl.body, full_ctx),
            scheduled_for=scheduled_for or utcnow(),
        )
        db.add(row)
        out.append(row)
    return out


def process_queue(db: Session, limit: int = 100) -> int:
    rows = db.execute(
        select(MessageLog).where(MessageLog.status == "queued", MessageLog.scheduled_for <= utcnow())
        .order_by(MessageLog.scheduled_for).limit(limit)
    ).scalars().all()
    for row in rows:
        deliver(row)
    db.commit()
    return len(rows)


def send_system_email(to: str, subject: str, body: str) -> str:
    """Account emails (verification, reset, invite). Returns 'sent' | 'not_configured' | 'failed'."""
    res = send_email(to, subject, body)
    if res.ok:
        return "sent"
    return "not_configured" if res.not_configured else "failed"
