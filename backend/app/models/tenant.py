from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import TimestampMixin, utcnow

DEFAULT_CLINIC_SETTINGS: dict = {
    "business_hours": {
        "mon": {"open": True, "start": "09:00", "end": "17:00"},
        "tue": {"open": True, "start": "09:00", "end": "17:00"},
        "wed": {"open": True, "start": "09:00", "end": "17:00"},
        "thu": {"open": True, "start": "09:00", "end": "17:00"},
        "fri": {"open": True, "start": "09:00", "end": "17:00"},
        "sat": {"open": True, "start": "10:00", "end": "14:00"},
        "sun": {"open": False, "start": "10:00", "end": "14:00"},
    },
    "appointments": {
        "default_duration": 30,
        "slot_interval": 15,
        "buffer_minutes": 0,
        "allow_overlap": False,
        "min_notice_minutes": 0,
        "max_days_ahead": 90,
    },
    "notifications": {
        "email_enabled": True,
        "sms_enabled": False,
        "whatsapp_enabled": False,
        "reminder_hours_before": [24, 2],
        "follow_up_days_after": 7,
        "payment_reminder_days": 3,
        "notify_doctor_on_check_in": True,
    },
    "billing": {
        "tax_rate": 0.0,
        "tax_label": "Tax",
        "invoice_prefix": "INV",
        "payment_methods": ["cash", "card", "bank_transfer", "jazzcash", "easypaisa", "sadapay", "nayapay"],
        "payment_instructions": "",
        "invoice_footer": "Thank you for choosing our clinic.",
    },
    "security": {
        "session_timeout_minutes": 30,
        "password_min_length": 8,
    },
    "portal": {
        "listed": True,          # show this clinic in the patient portal directory
        "online_booking": True,  # let signed-in portal patients book appointments
        "about": "",
    },
    "ai": {
        "enabled": True,
        "allow_data_queries": True,
    },
    "backup": {
        "enabled": False,
        "frequency": "daily",
        "retention_days": 30,
    },
}


class Clinic(TimestampMixin, Base):
    __tablename__ = "clinics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(220), unique=True, index=True)
    clinic_type: Mapped[str] = mapped_column(String(60), default="general")
    email: Mapped[str] = mapped_column(String(255), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    address: Mapped[str] = mapped_column(Text, default="")
    city: Mapped[str] = mapped_column(String(120), default="")
    country: Mapped[str] = mapped_column(String(120), default="")
    website: Mapped[str] = mapped_column(String(255), default="")
    logo_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    patient_seq: Mapped[int] = mapped_column(Integer, default=0)
    invoice_seq: Mapped[int] = mapped_column(Integer, default=0)

    subscription: Mapped["Subscription"] = relationship(
        back_populates="clinic", uselist=False, cascade="all, delete-orphan", passive_deletes=True
    )


class Subscription(TimestampMixin, Base):
    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    clinic_id: Mapped[int] = mapped_column(ForeignKey("clinics.id", ondelete="CASCADE"), unique=True)
    plan: Mapped[str] = mapped_column(String(30), default="free_trial")
    status: Mapped[str] = mapped_column(String(30), default="trialing")  # trialing|active|past_due|cancelled|expired
    trial_ends_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    pending_plan: Mapped[str | None] = mapped_column(String(30), nullable=True)

    clinic: Mapped[Clinic] = relationship(back_populates="subscription")


class SubscriptionInvoice(Base):
    __tablename__ = "subscription_invoices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    clinic_id: Mapped[int] = mapped_column(ForeignKey("clinics.id", ondelete="CASCADE"), index=True)
    plan: Mapped[str] = mapped_column(String(30))
    amount: Mapped[float] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    status: Mapped[str] = mapped_column(String(20), default="paid")
    period_start: Mapped[datetime] = mapped_column(DateTime)
    period_end: Mapped[datetime] = mapped_column(DateTime)
    provider_reference: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
