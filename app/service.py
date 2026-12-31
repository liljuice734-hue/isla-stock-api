"""The rules for stock and orders. Every change happens in one transaction: all of it, or none."""

import hashlib
import json
import secrets

from sqlalchemy import func, insert, or_, select, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from app.db import events, lines, movements, orders, products, requests
from app.security import now

# Which status may follow which. Delivered and cancelled orders are final.
NEXT = {"placed": ("packed", "cancelled"), "packed": ("sent", "cancelled"), "sent": ("delivered",)}
LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # without 0, O, 1, I and L, which are easy to misread


class Problem(Exception):
    def __init__(self, status: int, code: str, message: str, **more):
        self.status, self.code, self.message, self.more = status, code, message, more


def kwacha(ngwee: int) -> str:
    return f"{ngwee // 100}.{ngwee % 100:02d}"


def show_product(row) -> dict:
    return {**row._mapping, "price": kwacha(row.price), "low": row.stock <= row.reorder_at}


MOST = 1_000_000_000  # keeps every count inside the database's number range


def move_stock(c: Connection, product_id: int, change: int, kind: str, who: str, note: str = "", order_id=None) -> int:
    """Change the stock and write down why. The change is refused if it would go below zero."""
    balance = c.execute(
        update(products)
        .where(products.c.id == product_id, (products.c.stock + change).between(0, MOST))
        .values(stock=products.c.stock + change)
        .returning(products.c.stock)
    ).scalar()
    if balance is None:
        row = c.execute(select(products.c.sku, products.c.name, products.c.stock).where(products.c.id == product_id)).first()
        if row is None:
            raise Problem(404, "not_found", "There is no such product")
        if change > 0:
            raise Problem(422, "too_large", "That is more stock than can be kept")
        raise Problem(409, "not_enough_stock", f"Only {row.stock} of {row.name} left", sku=row.sku, left=row.stock)
    c.execute(insert(movements).values(
        product_id=product_id, change=change, balance=balance, kind=kind, note=note, who=who, order_id=order_id, at=now()))
    return balance


def read_order(c: Connection, row) -> dict:
    items = c.execute(select(lines).where(lines.c.order_id == row.id).order_by(lines.c.id)).all()
    history = c.execute(select(events).where(events.c.order_id == row.id).order_by(events.c.id)).all()
    return {
        "code": row.code, "status": row.status, "customer": row.customer, "phone": row.phone, "address": row.address,
        "note": row.note, "payment": row.payment, "paid": row.paid, "total": kwacha(row.total), "created": row.created,
        "next": list(NEXT.get(row.status, ())),
        "lines": [{"sku": i.sku, "name": i.name, "price": kwacha(i.price), "quantity": i.quantity,
                   "total": kwacha(i.price * i.quantity)} for i in items],
        "history": [{"what": e.what, "who": e.who, "at": e.at} for e in history],
    }


def find_order(c: Connection, code: str, owner: str | None = None):
    query = select(orders).where(orders.c.code == code.strip().upper())
    if owner:  # an app only sees the orders it placed
        query = query.where(orders.c.owner == owner)
    row = c.execute(query).first()
    if row is None:
        raise Problem(404, "not_found", "There is no such order")
    return row


def _place(c: Connection, data: dict, owner: str, who: str) -> dict:
    wanted: dict[str, int] = {}
    for item in data["lines"]:
        wanted[item["sku"]] = wanted.get(item["sku"], 0) + item["quantity"]
    found = {p.sku: p for p in c.execute(select(products).where(products.c.sku.in_(wanted), products.c.active)).all()}
    missing = [sku for sku in wanted if sku not in found]
    if missing:
        raise Problem(409, "not_for_sale", "Not for sale: " + ", ".join(missing), skus=missing)
    total = sum(found[sku].price * n for sku, n in wanted.items())
    if total > 2_000_000_000:
        raise Problem(422, "too_large", "This order is too large")
    if data.get("expected_total") is not None and data["expected_total"] != total:
        raise Problem(409, "price_changed", f"The total is now {kwacha(total)}", total=kwacha(total))

    row = c.execute(insert(orders).values(
        code="".join(secrets.choice(LETTERS) for _ in range(10)), owner=owner, status="placed", total=total, paid=False,
        customer=data["customer"], phone=data["phone"], address=data["address"], note=data["note"],
        payment=data["payment"], created=now()).returning(orders)).one()
    # Always in the same order, so that two large orders cannot block each other.
    for sku in sorted(wanted, key=lambda s: found[s].id):
        move_stock(c, found[sku].id, -wanted[sku], "order", who, order_id=row.id)
    c.execute(insert(lines), [
        {"order_id": row.id, "product_id": found[sku].id, "sku": sku, "name": found[sku].name,
         "price": found[sku].price, "quantity": n} for sku, n in wanted.items()])
    c.execute(insert(events).values(order_id=row.id, what="placed", who=who, at=row.created))
    return read_order(c, row)


def place_order(engine: Engine, data: dict, owner: str, who: str, key: str | None) -> tuple[dict, bool]:
    """Place an order. With a repeat key, sending the same order twice gives the first order back."""
    if not key:
        with engine.begin() as c:
            return _place(c, data, owner, who), True
    mark = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    mine = (requests.c.owner == owner) & (requests.c.key == key)
    try:
        with engine.begin() as c:
            # Saved first: a second request with this key waits here, then fails on the primary key.
            c.execute(insert(requests).values(owner=owner, key=key, fingerprint=mark))
            order = _place(c, data, owner, who)
            c.execute(update(requests).where(mine).values(
                order_id=select(orders.c.id).where(orders.c.code == order["code"]).scalar_subquery()))
            return order, True
    except IntegrityError:
        with engine.begin() as c:
            before = c.execute(select(requests).where(mine)).first()
            if before is None:
                raise
            if before.fingerprint != mark:
                raise Problem(422, "key_reused", "This Idempotency-Key was used for a different order") from None
            return read_order(c, c.execute(select(orders).where(orders.c.id == before.order_id)).one()), False


def change_status(engine: Engine, code: str, status: str, who: str, owner: str | None = None) -> dict:
    with engine.begin() as c:
        row = find_order(c, code, owner)
        allowed = [old for old, new in NEXT.items() if status in new]
        if owner:  # an app may only cancel, and only before packing starts
            allowed = ["placed"] if status == "cancelled" else []
        # The old status is part of the condition, so two people cannot both do this step.
        done = c.execute(update(orders).where(orders.c.id == row.id, orders.c.status.in_(allowed))
                         .values(status=status).returning(orders)).first()
        if done is None:
            present = c.execute(select(orders.c.status).where(orders.c.id == row.id)).scalar()
            raise Problem(409, "wrong_status", f"This order is {present}, so it cannot become {status}", now=present)
        if status == "cancelled":
            for item in c.execute(select(lines).where(lines.c.order_id == row.id).order_by(lines.c.product_id)).all():
                move_stock(c, item.product_id, item.quantity, "cancelled", who, order_id=row.id)
        c.execute(insert(events).values(order_id=row.id, what=status, who=who, at=now()))
        return read_order(c, done)


def mark_paid(engine: Engine, code: str, who: str) -> dict:
    with engine.begin() as c:
        row = find_order(c, code)
        done = c.execute(update(orders).where(orders.c.id == row.id, orders.c.status != "cancelled", ~orders.c.paid)
                         .values(paid=True).returning(orders)).first()
        if done is None:
            raise Problem(409, "wrong_status", "This order is already paid or was cancelled")
        c.execute(insert(events).values(order_id=row.id, what="paid", who=who, at=now()))
        return read_order(c, done)


def like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").lower() + "%"


def search_products(text: str):
    pattern = like(text)
    return or_(*(func.lower(col).like(pattern, escape="\\") for col in (products.c.name, products.c.sku, products.c.category)))
