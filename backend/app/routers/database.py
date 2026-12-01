"""Read-only database explorer: browse every table, search, sort and export to CSV.

Clinic owners see only their own clinic's rows (tables are scoped through `clinic_id`, or through their parent row
for child tables such as invoice items). Platform super admins see every row. Secrets (password hashes, tokens,
API keys) are always masked and never leave the server.
"""
import csv
import io
import json
from datetime import date, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import Column, String, Table, cast, func, or_, select
from sqlalchemy.orm import Session

import app.models  # noqa: F401  (registers every table on Base.metadata)
from app.core.database import Base, get_db
from app.core.deps import CurrentUser, require
from app.core.permissions import Role
from app.services.audit import audit

router = APIRouter(prefix="/database", tags=["Database"])

SECRET_PARTS = ("password", "token", "secret", "api_key", "otp", "hash")
MASK = "••••••"
MAX_CELL = 300


def _is_secret(col: Column) -> bool:
    name = col.name.lower()
    return any(p in name for p in SECRET_PARTS)


def _tables() -> dict[str, Table]:
    return {t.name: t for t in Base.metadata.sorted_tables}


def _scope(table: Table, cid: int | None, depth: int = 0):
    """WHERE clause limiting `table` to clinic `cid`. None = no limit (super admin). False = not reachable."""
    if cid is None:
        return None
    if table.name == "clinics":
        return table.c.id == cid
    if "clinic_id" in table.c:
        return table.c.clinic_id == cid
    if depth > 2:
        return False
    for fk in table.foreign_keys:
        parent = fk.column.table
        where = _scope(parent, cid, depth + 1)
        if where is not None and where is not False:
            return fk.parent.in_(select(fk.column).where(where))
    return False


def _viewer_clinic(cu: CurrentUser, clinic_id: int | None) -> int | None:
    if cu.role == Role.SUPER_ADMIN.value:
        return clinic_id  # optional filter
    return cu.clinic_id


def _get_table(name: str, cid: int | None):
    table = _tables().get(name)
    where = _scope(table, cid) if table is not None else False
    if table is None or where is False:
        raise HTTPException(404, "Table not found.")
    return table, where


def _value(v):
    if v is None:
        return None
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (bytes, bytearray)):
        return f"<{len(v)} bytes>"
    if isinstance(v, (dict, list)):
        v = json.dumps(v, default=str, ensure_ascii=False)
    if isinstance(v, str) and len(v) > MAX_CELL:
        return v[:MAX_CELL] + "…"
    return v


def _row(table: Table, r) -> dict:
    return {c.name: (MASK if _is_secret(c) and r[c.name] is not None else _value(r[c.name])) for c in table.columns}


def _label(name: str) -> str:
    return name.replace("_", " ").title().replace("Ai ", "AI ")


@router.get("/tables")
def list_tables(clinic_id: int | None = None, cu: CurrentUser = Depends(require("database.view")),
                db: Session = Depends(get_db)):
    cid = _viewer_clinic(cu, clinic_id)
    out = []
    for name, table in _tables().items():
        where = _scope(table, cid)
        if where is False:
            continue
        stmt = select(func.count()).select_from(table)
        if where is not None:
            stmt = stmt.where(where)
        out.append({"name": name, "label": _label(name), "rows": db.scalar(stmt) or 0, "columns": len(table.columns)})
    out.sort(key=lambda t: t["name"])
    return {"tables": out, "scope": "all clinics" if cid is None else "this clinic",
            "dialect": db.get_bind().dialect.name}


def _filtered(table: Table, where, q: str | None, sort: str | None, desc: bool):
    stmt = select(table)
    if where is not None:
        stmt = stmt.where(where)
    if q:
        searchable = [c for c in table.columns if not _is_secret(c)]
        stmt = stmt.where(or_(*[cast(c, String).ilike(f"%{q}%") for c in searchable]))
    col = table.c.get(sort) if sort else None
    if col is None:
        col = table.c.get("id")
        if col is None:
            col = list(table.columns)[0]
        desc = True if not sort else desc
    return stmt.order_by(col.desc() if desc else col.asc())


@router.get("/tables/{name}")
def table_rows(name: str, page: int = 1, page_size: int = Query(50, le=200), q: str | None = Query(None, max_length=100),
               sort: str | None = None, desc: bool = False, clinic_id: int | None = None,
               cu: CurrentUser = Depends(require("database.view")), db: Session = Depends(get_db)):
    table, where = _get_table(name, _viewer_clinic(cu, clinic_id))
    stmt = _filtered(table, where, q, sort, desc)
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    page = max(page, 1)
    rows = db.execute(stmt.offset((page - 1) * page_size).limit(page_size)).mappings().all()
    columns = [{"name": c.name, "type": str(c.type).split("(")[0].lower(), "masked": _is_secret(c),
                "primary_key": c.primary_key,
                "references": next((f"{fk.column.table.name}.{fk.column.name}" for fk in c.foreign_keys), None)}
               for c in table.columns]
    return {"table": name, "label": _label(name), "columns": columns, "items": [_row(table, r) for r in rows],
            "total": total, "page": page, "page_size": page_size, "pages": max(1, -(-total // page_size))}


@router.get("/tables/{name}/export.csv")
def export_table(name: str, q: str | None = Query(None, max_length=100), clinic_id: int | None = None,
                 cu: CurrentUser = Depends(require("database.view")), db: Session = Depends(get_db)):
    table, where = _get_table(name, _viewer_clinic(cu, clinic_id))
    rows = db.execute(_filtered(table, where, q, None, False).limit(50_000)).mappings().all()
    audit(db, cu, "database.exported", "table", None, {"table": name, "rows": len(rows)})
    db.commit()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c.name for c in table.columns])
    for r in rows:
        w.writerow([v if v is not None else "" for v in _row(table, r).values()])
    data = "﻿" + buf.getvalue()  # BOM so Excel opens Urdu text correctly
    return StreamingResponse(iter([data]), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{name}-{datetime.now():%Y%m%d-%H%M}.csv"'})

