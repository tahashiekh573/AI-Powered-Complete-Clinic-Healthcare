"""Audit log viewer (security events, sensitive record access and changes)."""
from datetime import date, datetime, time

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUser, require
from app.models import AuditLog
from app.schemas.common import page_of, paginate

router = APIRouter(prefix="/audit-logs", tags=["Audit Logs"])


@router.get("")
def list_audit_logs(
    action: str | None = Query(None, max_length=80), user_id: int | None = None, entity_type: str | None = None,
    start: date | None = None, end: date | None = None, page: int = 1, page_size: int = 50,
    cu: CurrentUser = Depends(require("audit.view")), db: Session = Depends(get_db),
):
    stmt = select(AuditLog).where(AuditLog.clinic_id == cu.clinic_id)
    if action:
        stmt = stmt.where(AuditLog.action.like(f"{action}%"))
    if user_id:
        stmt = stmt.where(AuditLog.user_id == user_id)
    if entity_type:
        stmt = stmt.where(AuditLog.entity_type == entity_type)
    if start:
        stmt = stmt.where(AuditLog.created_at >= datetime.combine(start, time.min))
    if end:
        stmt = stmt.where(AuditLog.created_at <= datetime.combine(end, time.max))
    rows, total, pages = paginate(db, stmt.order_by(AuditLog.created_at.desc()), page, page_size)
    actions = [a for (a,) in db.execute(select(func.distinct(AuditLog.action)).where(AuditLog.clinic_id == cu.clinic_id)).all()]
    data = page_of([{"id": a.id, "action": a.action, "entity_type": a.entity_type, "entity_id": a.entity_id,
                     "user_id": a.user_id, "user_name": a.user.full_name if a.user else "System/Anonymous",
                     "user_email": a.user.email if a.user else None, "ip_address": a.ip_address, "user_agent": a.user_agent,
                     "details": a.details, "created_at": a.created_at} for a in rows], total, page, page_size, pages)
    data["actions"] = sorted(actions)
    return data
