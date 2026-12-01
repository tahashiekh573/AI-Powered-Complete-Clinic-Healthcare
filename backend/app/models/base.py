from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Integer
from sqlalchemy.orm import Mapped, declared_attr, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class TenantMixin:
    """Every tenant-owned row carries clinic_id. Queries MUST filter on it (see app.core.tenancy)."""

    @declared_attr
    def clinic_id(cls) -> Mapped[int]:  # noqa: N805
        return mapped_column(Integer, ForeignKey("clinics.id", ondelete="CASCADE"), index=True, nullable=False)
