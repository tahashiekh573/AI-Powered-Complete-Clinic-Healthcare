from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

T = TypeVar("T")


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int
    pages: int


class Message(BaseModel):
    message: str


def paginate(db: Session, stmt: Select, page: int, page_size: int) -> tuple[list, int, int]:
    page = max(page, 1)
    page_size = max(1, min(page_size, 200))
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    rows = db.execute(stmt.offset((page - 1) * page_size).limit(page_size)).unique().scalars().all()
    pages = max(1, (total + page_size - 1) // page_size)
    return rows, total, pages


def page_of(items: list, total: int, page: int, page_size: int, pages: int) -> dict:
    return {"items": items, "total": total, "page": page, "page_size": page_size, "pages": pages}


def money(v) -> float:
    return round(float(v or 0), 2)
