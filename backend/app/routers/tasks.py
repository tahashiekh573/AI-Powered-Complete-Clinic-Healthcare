"""Internal tasks with assignment, priorities, comments and history; plus the clinic activity feed."""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUser, get_scoped, require, require_clinic_user
from app.models import ActivityLog, Patient, Task, TaskComment, TaskEvent, User
from app.models.base import utcnow
from app.schemas.common import page_of, paginate
from app.services.audit import notify_user

router = APIRouter(tags=["Tasks & Activity"])

PRIORITIES = ["low", "medium", "high", "urgent"]
STATUSES = ["todo", "in_progress", "done", "cancelled"]


class TaskIn(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    description: str = Field(default="", max_length=5000)
    assignee_id: int | None = None
    patient_id: int | None = None
    due_at: datetime | None = None
    priority: str = Field(default="medium", pattern="^(low|medium|high|urgent)$")
    status: str = Field(default="todo", pattern="^(todo|in_progress|done|cancelled)$")


class StatusIn(BaseModel):
    status: str = Field(pattern="^(todo|in_progress|done|cancelled)$")


class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=3000)


def task_out(t: Task, detail: bool = False) -> dict:
    out = {"id": t.id, "title": t.title, "description": t.description, "assignee_id": t.assignee_id,
           "assignee_name": t.assignee.full_name if t.assignee else None, "created_by_name": t.created_by.full_name if t.created_by else None,
           "patient_id": t.patient_id, "due_at": t.due_at, "priority": t.priority, "status": t.status,
           "completed_at": t.completed_at, "created_at": t.created_at, "updated_at": t.updated_at,
           "is_overdue": bool(t.due_at and t.due_at < utcnow() and t.status in ("todo", "in_progress")),
           "comment_count": len(t.comments)}
    if detail:
        out["comments"] = [{"id": c.id, "body": c.body, "created_at": c.created_at, "author_id": c.author_id,
                            "author_name": c.author.full_name if c.author else "Unknown"} for c in t.comments]
        out["history"] = [{"id": e.id, "message": e.message, "created_at": e.created_at,
                           "user_name": e.user.full_name if e.user else "System"} for e in t.events]
    return out


def _check_refs(db: Session, cu: CurrentUser, data: TaskIn) -> User | None:
    assignee = None
    if data.assignee_id:
        assignee = get_scoped(db, User, data.assignee_id, cu, "Assignee")
        if assignee.status != "active":
            raise HTTPException(422, "Tasks can only be assigned to active staff.")
    if data.patient_id:
        get_scoped(db, Patient, data.patient_id, cu, "Patient")
    return assignee


@router.get("/tasks")
def list_tasks(
    status: str | None = None, priority: str | None = None, assignee_id: int | None = None, mine: bool = False,
    search: str | None = Query(None, max_length=100), overdue: bool = False, page: int = 1, page_size: int = 50,
    cu: CurrentUser = Depends(require_clinic_user), db: Session = Depends(get_db),
):
    stmt = select(Task).where(Task.clinic_id == cu.clinic_id)
    if status:
        stmt = stmt.where(Task.status.in_(status.split(",")))
    if priority:
        stmt = stmt.where(Task.priority == priority)
    if assignee_id:
        stmt = stmt.where(Task.assignee_id == assignee_id)
    if mine:
        stmt = stmt.where(or_(Task.assignee_id == cu.id, Task.created_by_id == cu.id))
    if overdue:
        stmt = stmt.where(Task.due_at < utcnow(), Task.status.in_(["todo", "in_progress"]))
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.where(or_(Task.title.ilike(like), Task.description.ilike(like)))
    # Open tasks first, then by due date (undated last), newest first as tie-breaker.
    stmt = stmt.order_by(Task.status.in_(["done", "cancelled"]), Task.due_at.is_(None), Task.due_at, Task.id.desc())
    rows, total, pages = paginate(db, stmt, page, page_size)
    counts = dict(db.execute(select(Task.status, func.count(Task.id)).where(Task.clinic_id == cu.clinic_id).group_by(Task.status)).all())
    data = page_of([task_out(t) for t in rows], total, page, page_size, pages)
    data["counts"] = counts
    return data


@router.post("/tasks", status_code=201)
def create_task(data: TaskIn, cu: CurrentUser = Depends(require("tasks.manage")), db: Session = Depends(get_db)):
    assignee = _check_refs(db, cu, data)
    t = Task(clinic_id=cu.clinic_id, created_by_id=cu.id, **data.model_dump())
    if t.status == "done":
        t.completed_at = utcnow()
    t.events.append(TaskEvent(user_id=cu.id, message="Task created" + (f" and assigned to {assignee.full_name}" if assignee else "")))
    db.add(t)
    db.flush()
    if assignee and assignee.id != cu.id:
        notify_user(db, cu.clinic_id, assignee.id, f"New task: {t.title}", f"Priority {t.priority}" +
                    (f", due {t.due_at:%d %b %H:%M}" if t.due_at else ""), "task", "/tasks")
    db.commit()
    db.refresh(t)
    return task_out(t, True)


@router.get("/tasks/{task_id}")
def get_task(task_id: int, cu: CurrentUser = Depends(require_clinic_user), db: Session = Depends(get_db)):
    return task_out(get_scoped(db, Task, task_id, cu, "Task"), True)


def _can_modify(cu: CurrentUser, t: Task) -> bool:
    return cu.has("tasks.manage") or t.assignee_id == cu.id


@router.put("/tasks/{task_id}")
def update_task(task_id: int, data: TaskIn, cu: CurrentUser = Depends(require("tasks.manage")), db: Session = Depends(get_db)):
    t = get_scoped(db, Task, task_id, cu, "Task")
    assignee = _check_refs(db, cu, data)
    changes = []
    for k, v in data.model_dump().items():
        if getattr(t, k) != v:
            changes.append(k.replace("_id", "").replace("_", " "))
            setattr(t, k, v)
    if "assignee" in changes and assignee and assignee.id != cu.id:
        notify_user(db, cu.clinic_id, assignee.id, f"Task assigned to you: {t.title}", "", "task", "/tasks")
    t.completed_at = utcnow() if t.status == "done" and not t.completed_at else (t.completed_at if t.status == "done" else None)
    if changes:
        t.events.append(TaskEvent(user_id=cu.id, message=f"Updated {', '.join(changes)}"))
    db.commit()
    db.refresh(t)
    return task_out(t, True)


@router.post("/tasks/{task_id}/status")
def set_task_status(task_id: int, data: StatusIn, cu: CurrentUser = Depends(require_clinic_user), db: Session = Depends(get_db)):
    t = get_scoped(db, Task, task_id, cu, "Task")
    if not _can_modify(cu, t):
        raise HTTPException(403, "Only the assignee or staff who manage tasks can change this task.")
    if t.status != data.status:
        t.events.append(TaskEvent(user_id=cu.id, message=f"Status changed from {t.status.replace('_', ' ')} to {data.status.replace('_', ' ')}"))
        t.status = data.status
        t.completed_at = utcnow() if data.status == "done" else None
        if data.status == "done" and t.created_by_id and t.created_by_id != cu.id:
            notify_user(db, cu.clinic_id, t.created_by_id, f"Task completed: {t.title}", f"by {cu.user.full_name}", "task", "/tasks")
    db.commit()
    db.refresh(t)
    return task_out(t, True)


@router.post("/tasks/{task_id}/comments", status_code=201)
def add_comment(task_id: int, data: CommentIn, cu: CurrentUser = Depends(require_clinic_user), db: Session = Depends(get_db)):
    t = get_scoped(db, Task, task_id, cu, "Task")
    t.comments.append(TaskComment(author_id=cu.id, body=data.body.strip()))
    for uid in {t.assignee_id, t.created_by_id} - {cu.id, None}:
        notify_user(db, cu.clinic_id, uid, f"New comment on: {t.title}", data.body[:140], "task", "/tasks")
    db.commit()
    db.refresh(t)
    return task_out(t, True)


@router.delete("/tasks/{task_id}")
def delete_task(task_id: int, cu: CurrentUser = Depends(require("tasks.manage")), db: Session = Depends(get_db)):
    t = get_scoped(db, Task, task_id, cu, "Task")
    if t.created_by_id != cu.id and cu.role not in ("owner", "admin"):
        raise HTTPException(403, "Only the creator or an administrator can delete this task.")
    db.delete(t)
    db.commit()
    return {"message": "Task deleted."}


# ---------------------------------------------------------------- activity feed

@router.get("/activity")
def activity_feed(action: str | None = None, user_id: int | None = None, page: int = 1, page_size: int = 30,
                  cu: CurrentUser = Depends(require("dashboard.view")), db: Session = Depends(get_db)):
    stmt = select(ActivityLog).where(ActivityLog.clinic_id == cu.clinic_id)
    if action:
        stmt = stmt.where(ActivityLog.action.like(f"{action}%"))
    if user_id:
        stmt = stmt.where(ActivityLog.user_id == user_id)
    rows, total, pages = paginate(db, stmt.order_by(ActivityLog.created_at.desc()), page, page_size)
    return page_of([{"id": a.id, "action": a.action, "message": a.message, "entity_type": a.entity_type, "entity_id": a.entity_id,
                     "user_name": a.user.full_name if a.user else "System", "created_at": a.created_at} for a in rows],
                   total, page, page_size, pages)
