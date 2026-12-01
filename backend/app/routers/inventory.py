"""Inventory: items, stock movements, purchases, suppliers and low-stock alerts."""
from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUser, get_scoped, require
from app.models import InventoryItem, StockMovement, Supplier
from app.schemas.common import money, page_of, paginate
from app.services.audit import activity
from app.services.clinic import clinic_now

router = APIRouter(prefix="/inventory", tags=["Inventory"])

CATEGORIES = ["supply", "medicine", "consumable", "equipment", "product"]
IN_TYPES = {"purchase", "return_in"}
OUT_TYPES = {"usage", "expired", "return_out", "damaged"}


class ItemIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    sku: str = Field(default="", max_length=60)
    category: str = Field(default="supply")
    unit: str = Field(default="unit", max_length=30)
    reorder_level: float = Field(default=0, ge=0)
    unit_cost: float = Field(default=0, ge=0)
    sale_price: float = Field(default=0, ge=0)
    supplier_id: int | None = None
    expiry_date: date | None = None
    location: str = Field(default="", max_length=120)
    is_active: bool = True
    initial_quantity: float = Field(default=0, ge=0)


class MovementIn(BaseModel):
    movement_type: str = Field(pattern="^(purchase|usage|adjustment|expired|return_in|return_out|damaged)$")
    quantity: float = Field(gt=0, le=1_000_000)
    direction: str | None = Field(default=None, pattern="^(in|out)$")  # required for adjustment
    unit_cost: float | None = Field(default=None, ge=0)
    supplier_id: int | None = None
    reference: str = Field(default="", max_length=120)
    note: str = Field(default="", max_length=500)


class SupplierIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    contact_person: str = Field(default="", max_length=200)
    phone: str = Field(default="", max_length=40)
    email: EmailStr | None = None
    address: str = Field(default="", max_length=1000)
    is_active: bool = True


def item_out(i: InventoryItem) -> dict:
    q, r = float(i.quantity), float(i.reorder_level)
    return {"id": i.id, "name": i.name, "sku": i.sku, "category": i.category, "unit": i.unit, "quantity": q, "reorder_level": r,
            "unit_cost": money(i.unit_cost), "sale_price": money(i.sale_price), "stock_value": money(q * float(i.unit_cost)),
            "supplier_id": i.supplier_id, "supplier_name": i.supplier.name if i.supplier else None, "expiry_date": i.expiry_date,
            "location": i.location, "is_active": i.is_active, "is_low": r > 0 and q <= r, "is_out": q <= 0,
            "expires_soon": bool(i.expiry_date and i.expiry_date <= date.today() + timedelta(days=30)), "updated_at": i.updated_at}


def supplier_out(s: Supplier) -> dict:
    return {"id": s.id, "name": s.name, "contact_person": s.contact_person, "phone": s.phone, "email": s.email,
            "address": s.address, "is_active": s.is_active}


def movement_out(m: StockMovement) -> dict:
    return {"id": m.id, "item_id": m.item_id, "item_name": m.item.name, "movement_type": m.movement_type,
            "quantity_change": float(m.quantity_change), "quantity_after": float(m.quantity_after), "unit_cost": money(m.unit_cost),
            "total_cost": money(abs(float(m.quantity_change)) * float(m.unit_cost)), "supplier_name": m.supplier.name if m.supplier else None,
            "reference": m.reference, "note": m.note, "user_name": m.user.full_name if m.user else None, "created_at": m.created_at}


@router.get("/summary")
def summary(cu: CurrentUser = Depends(require("inventory.view")), db: Session = Depends(get_db)):
    items = db.execute(select(InventoryItem).where(InventoryItem.clinic_id == cu.clinic_id, InventoryItem.is_active.is_(True))).scalars().all()
    today = clinic_now(cu.clinic).date()
    low = [i for i in items if float(i.reorder_level) > 0 and float(i.quantity) <= float(i.reorder_level)]
    expiring = [i for i in items if i.expiry_date and i.expiry_date <= today + timedelta(days=30)]
    month_start = today.replace(day=1)
    purchases = db.scalar(select(func.coalesce(func.sum(StockMovement.quantity_change * StockMovement.unit_cost), 0)).where(
        StockMovement.clinic_id == cu.clinic_id, StockMovement.movement_type == "purchase",
        StockMovement.created_at >= month_start)) or 0
    return {"total_items": len(items), "low_stock": len(low), "out_of_stock": sum(1 for i in items if float(i.quantity) <= 0),
            "expiring_soon": len(expiring), "stock_value": money(sum(float(i.quantity) * float(i.unit_cost) for i in items)),
            "purchases_this_month": money(purchases), "low_stock_items": [item_out(i) for i in low[:10]],
            "expiring_items": [item_out(i) for i in expiring[:10]], "categories": CATEGORIES}


@router.get("/items")
def list_items(search: str | None = Query(None, max_length=100), category: str | None = None, low_stock: bool = False,
               supplier_id: int | None = None, include_inactive: bool = False, page: int = 1, page_size: int = 25,
               cu: CurrentUser = Depends(require("inventory.view")), db: Session = Depends(get_db)):
    stmt = select(InventoryItem).where(InventoryItem.clinic_id == cu.clinic_id)
    if not include_inactive:
        stmt = stmt.where(InventoryItem.is_active.is_(True))
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.where(or_(InventoryItem.name.ilike(like), InventoryItem.sku.ilike(like)))
    if category:
        stmt = stmt.where(InventoryItem.category == category)
    if supplier_id:
        stmt = stmt.where(InventoryItem.supplier_id == supplier_id)
    if low_stock:
        stmt = stmt.where(InventoryItem.reorder_level > 0, InventoryItem.quantity <= InventoryItem.reorder_level)
    rows, total, pages = paginate(db, stmt.order_by(InventoryItem.name), page, page_size)
    return page_of([item_out(i) for i in rows], total, page, page_size, pages)


def _validate_item(db, cu, data: ItemIn):
    if data.category not in CATEGORIES:
        raise HTTPException(422, f"Category must be one of: {', '.join(CATEGORIES)}")
    if data.supplier_id:
        get_scoped(db, Supplier, data.supplier_id, cu, "Supplier")


@router.post("/items", status_code=201)
def create_item(data: ItemIn, cu: CurrentUser = Depends(require("inventory.manage")), db: Session = Depends(get_db)):
    _validate_item(db, cu, data)
    i = InventoryItem(clinic_id=cu.clinic_id, quantity=Decimal(str(data.initial_quantity)), **data.model_dump(exclude={"initial_quantity"}))
    db.add(i)
    db.flush()
    if data.initial_quantity:
        db.add(StockMovement(clinic_id=cu.clinic_id, item_id=i.id, movement_type="adjustment", quantity_change=data.initial_quantity,
                             quantity_after=data.initial_quantity, unit_cost=data.unit_cost, note="Opening stock", user_id=cu.id))
    activity(db, cu, "inventory.item_added", f"Inventory item {i.name} added", "inventory_item", i.id)
    db.commit()
    db.refresh(i)
    return item_out(i)


@router.put("/items/{item_id}")
def update_item(item_id: int, data: ItemIn, cu: CurrentUser = Depends(require("inventory.manage")), db: Session = Depends(get_db)):
    i = get_scoped(db, InventoryItem, item_id, cu, "Item")
    _validate_item(db, cu, data)
    for k, v in data.model_dump(exclude={"initial_quantity"}).items():
        setattr(i, k, v)
    if float(i.quantity) > float(i.reorder_level):
        i.low_stock_alerted = False
    db.commit()
    db.refresh(i)
    return item_out(i)


@router.delete("/items/{item_id}")
def delete_item(item_id: int, cu: CurrentUser = Depends(require("inventory.manage")), db: Session = Depends(get_db)):
    i = get_scoped(db, InventoryItem, item_id, cu, "Item")
    has_moves = db.scalar(select(func.count(StockMovement.id)).where(StockMovement.item_id == i.id))
    if has_moves:
        i.is_active = False
        db.commit()
        return {"message": f"{i.name} has stock history and was deactivated instead of deleted."}
    db.delete(i)
    db.commit()
    return {"message": "Item deleted."}


@router.post("/items/{item_id}/movements", status_code=201)
def record_movement(item_id: int, data: MovementIn, cu: CurrentUser = Depends(require("inventory.manage")), db: Session = Depends(get_db)):
    i = get_scoped(db, InventoryItem, item_id, cu, "Item")
    if data.movement_type == "adjustment":
        if not data.direction:
            raise HTTPException(422, "Choose whether the adjustment adds stock (in) or removes stock (out).")
        sign = 1 if data.direction == "in" else -1
    else:
        sign = 1 if data.movement_type in IN_TYPES else -1
    if data.supplier_id:
        get_scoped(db, Supplier, data.supplier_id, cu, "Supplier")
    qty = Decimal(str(data.quantity)) * sign
    new_q = Decimal(str(i.quantity)) + qty
    if new_q < 0:
        raise HTTPException(422, f"Not enough stock: {float(i.quantity):g} {i.unit} available.")
    cost = data.unit_cost if data.unit_cost is not None else float(i.unit_cost)
    i.quantity = new_q
    if data.movement_type == "purchase" and data.unit_cost is not None:
        i.unit_cost = data.unit_cost
    if float(new_q) > float(i.reorder_level):
        i.low_stock_alerted = False
    m = StockMovement(clinic_id=cu.clinic_id, item_id=i.id, supplier_id=data.supplier_id or (i.supplier_id if data.movement_type == "purchase" else None),
                      movement_type=data.movement_type, quantity_change=qty, quantity_after=new_q, unit_cost=cost,
                      reference=data.reference.strip(), note=data.note.strip(), user_id=cu.id)
    db.add(m)
    db.flush()
    activity(db, cu, "inventory.stock_" + ("in" if sign > 0 else "out"),
             f"{data.movement_type.replace('_', ' ').title()}: {'+' if sign > 0 else '-'}{data.quantity:g} {i.unit} {i.name}", "inventory_item", i.id)
    db.commit()
    db.refresh(m)
    return {"movement": movement_out(m), "item": item_out(i)}


@router.get("/movements")
def list_movements(item_id: int | None = None, movement_type: str | None = None, start: date | None = None, end: date | None = None,
                   page: int = 1, page_size: int = 25, cu: CurrentUser = Depends(require("inventory.view")), db: Session = Depends(get_db)):
    stmt = select(StockMovement).where(StockMovement.clinic_id == cu.clinic_id)
    if item_id:
        stmt = stmt.where(StockMovement.item_id == item_id)
    if movement_type:
        stmt = stmt.where(StockMovement.movement_type == movement_type)
    if start:
        stmt = stmt.where(StockMovement.created_at >= start)
    if end:
        stmt = stmt.where(StockMovement.created_at < end + timedelta(days=1))
    rows, total, pages = paginate(db, stmt.order_by(StockMovement.created_at.desc()), page, page_size)
    return page_of([movement_out(m) for m in rows], total, page, page_size, pages)


# ---------------------------------------------------------------- suppliers

@router.get("/suppliers")
def list_suppliers(cu: CurrentUser = Depends(require("inventory.view")), db: Session = Depends(get_db)):
    rows = db.execute(select(Supplier).where(Supplier.clinic_id == cu.clinic_id).order_by(Supplier.name)).scalars().all()
    counts = dict(db.execute(select(InventoryItem.supplier_id, func.count(InventoryItem.id)).where(
        InventoryItem.clinic_id == cu.clinic_id).group_by(InventoryItem.supplier_id)).all())
    return [{**supplier_out(s), "item_count": counts.get(s.id, 0)} for s in rows]


@router.post("/suppliers", status_code=201)
def create_supplier(data: SupplierIn, cu: CurrentUser = Depends(require("inventory.manage")), db: Session = Depends(get_db)):
    s = Supplier(clinic_id=cu.clinic_id, **{**data.model_dump(), "email": (data.email or "").lower()})
    db.add(s)
    db.commit()
    return supplier_out(s)


@router.put("/suppliers/{supplier_id}")
def update_supplier(supplier_id: int, data: SupplierIn, cu: CurrentUser = Depends(require("inventory.manage")), db: Session = Depends(get_db)):
    s = get_scoped(db, Supplier, supplier_id, cu, "Supplier")
    for k, v in data.model_dump().items():
        setattr(s, k, (v or "").lower() if k == "email" else v)
    db.commit()
    return supplier_out(s)


@router.delete("/suppliers/{supplier_id}")
def delete_supplier(supplier_id: int, cu: CurrentUser = Depends(require("inventory.manage")), db: Session = Depends(get_db)):
    s = get_scoped(db, Supplier, supplier_id, cu, "Supplier")
    db.delete(s)
    db.commit()
    return {"message": "Supplier deleted."}
