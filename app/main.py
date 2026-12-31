"""The web service. Start it with: python run_server.py"""

import os
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError

from app import security as s
from app.db import connect, keys, lines, movements, orders, people, products, sessions
from app.service import (Problem, change_status, find_order, kwacha, like, mark_paid, move_stock, place_order,
                         read_order, search_products, show_product)

ABOUT = """Keeps stock and orders for other apps, such as a shop website or a till.

**Getting in.** Send `Authorization: Bearer …` with a person's token from `POST /v1/sign-in`, or with an app key.

| Who | Can do |
| --- | --- |
| App key | See products, place orders, see and cancel its own orders |
| viewer | See everything about stock and orders |
| staff | Also receive and correct stock, and move orders on |
| admin | Also change products, people and app keys |

**Money** is text in kwacha, such as `"12.50"`. **Times** are UTC.

**Sending an order again.** Give each order its own `Idempotency-Key`. If the connection drops, send the same order with
the same key and you get the first order back, not a second one.

**Errors** always look like `{"error": {"code": "...", "message": "..."}}`.
"""


def words(longest: int, shortest: int = 1):
    # PostgreSQL cannot store a zero character, so it is refused here.
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=shortest, max_length=longest, pattern=r"^[^\x00]*$")]


Sku = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z0-9._-]{1,40}$")]
Money = Annotated[Decimal, Field(ge=0, le=1_000_000, max_digits=9, decimal_places=2, examples=["12.50"])]
Email = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, max_length=254, pattern=r"^[^@\s\x00]+@[^@\s\x00]+$")]
Password = Annotated[str, StringConstraints(min_length=10, max_length=200)]
Role = Literal["viewer", "staff", "admin"]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt field is an error, not silently ignored


class SignIn(Body):
    email: Email
    password: Annotated[str, StringConstraints(max_length=200)]


class NewProduct(Body):
    sku: Sku
    name: words(160)
    description: words(1000, 0) = ""
    category: words(80, 0) = ""
    price: Money
    reorder_at: Annotated[int, Field(ge=0, le=1_000_000)] = 0


class EditProduct(Body):
    name: words(160) = None
    description: words(1000, 0) = None
    category: words(80, 0) = None
    price: Money = None
    reorder_at: Annotated[int, Field(ge=0, le=1_000_000)] = None
    active: bool = None


class Movement(Body):
    change: Annotated[int, Field(ge=-1_000_000, le=1_000_000, description="Above 0 adds, below 0 takes away")]
    kind: Literal["delivery", "correction"]
    note: words(200, 0) = ""


class Line(Body):
    sku: Sku
    quantity: Annotated[int, Field(ge=1, le=1000)]


class NewOrder(Body):
    customer: words(120)
    phone: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\+?[0-9][0-9 ()-]{6,24}$")]
    address: words(400, 0) = ""
    note: words(400, 0) = ""
    payment: Literal["on_delivery", "mobile_money"] = "on_delivery"
    lines: Annotated[list[Line], Field(min_length=1, max_length=50)]
    expected_total: Money | None = Field(None, description="What the customer was shown. The order is refused if prices changed.")


class NewStatus(Body):
    status: Literal["packed", "sent", "delivered", "cancelled"]


class NewPerson(Body):
    email: Email
    name: words(120)
    role: Role
    password: Password


class EditPerson(Body):
    name: words(120) = None
    role: Role = None
    active: bool = None
    password: Password = None


class NewKey(Body):
    name: words(120)


class Caller(BaseModel):
    kind: Literal["person", "app"]
    id: int
    name: str
    role: str

    @property
    def owner(self) -> str:
        return f"{self.kind}:{self.id}"


def error(status: int, code: str, message: str, headers=None, **more) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, **more}}, status, headers=headers)


def create_app(database_url: str) -> FastAPI:
    engine: Engine = connect(database_url)
    reading = engine.execution_options(reading=True)
    limit = s.Limit()

    @asynccontextmanager
    async def life(_app):
        yield
        engine.dispose()

    app = FastAPI(title="Isla Stock & Orders API", version="1.0.0", description=ABOUT, lifespan=life)
    app.state.engine = engine

    @app.exception_handler(Problem)
    def _problem(_r, p: Problem):
        return error(p.status, p.code, p.message, **p.more)

    @app.exception_handler(RequestValidationError)
    def _invalid(_r, e: RequestValidationError):
        found = [{"field": ".".join(map(str, x["loc"][1:])) or str(x["loc"][0]), "message": x["msg"]} for x in e.errors()]
        return error(422, "not_valid", f"{found[0]['field']}: {found[0]['message']}", fields=found)

    @app.exception_handler(404)
    def _missing(_r, _e):
        return error(404, "not_found", "There is nothing at this address")

    @app.exception_handler(OperationalError)
    def _busy(_r, _e):
        return error(503, "database_unavailable", "The database is not answering. Try again shortly", {"Retry-After": "5"})

    bearer = HTTPBearer(auto_error=False, description="A sign-in token or an app key")

    def caller(given: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> Caller:
        if given:
            secret = s.digest(given.credentials)
            with reading.connect() as c:
                app_key = c.execute(select(keys).where(keys.c.secret == secret, keys.c.active)).first()
                if app_key:
                    return Caller(kind="app", id=app_key.id, name=app_key.name, role="app")
                person = c.execute(select(people).join(sessions).where(
                    sessions.c.token == secret, sessions.c.expires > s.now(), people.c.active)).first()
                if person:
                    return Caller(kind="person", id=person.id, name=person.name, role=person.role)
        raise Problem(401, "not_signed_in", "Send a valid token or app key")

    def need(*roles: str):
        def check(who: Annotated[Caller, Depends(caller)]) -> Caller:
            if who.role not in roles:
                raise Problem(403, "not_allowed", "Your role does not allow this")
            return who
        return Depends(check)

    Anyone = Annotated[Caller, need("app", *s.ROLES)]
    Reader = Annotated[Caller, need(*s.ROLES)]
    Orderer = Annotated[Caller, need("app", "staff", "admin")]
    Staff = Annotated[Caller, need("staff", "admin")]
    Admin = Annotated[Caller, need("admin")]
    Limit = Annotated[int, Query(ge=1, le=200)]
    Offset = Annotated[int, Query(ge=0, le=1_000_000)]
    Find = Annotated[str, Query(max_length=100, pattern=r"^[^\x00]*$")]

    def page(c, query, count, limit, offset, show):
        rows = c.execute(query.limit(limit).offset(offset)).all()
        return {"total": c.execute(count).scalar(), "items": [show(r) for r in rows]}

    # --- status and sign-in

    @app.get("/health", tags=["Status"])
    def health():
        """Says whether the service and its database are working. No sign-in needed."""
        with reading.connect() as c:
            c.execute(text("SELECT 1"))
        return {"status": "ok", "database": engine.dialect.name}

    @app.post("/v1/sign-in", tags=["Sign-in"])
    def sign_in(body: SignIn, request: Request):
        """Get a token that lasts 8 hours. After 5 wrong passwords there is a wait of up to 15 minutes."""
        who = f"{body.email}|{request.client.host if request.client else ''}"
        if wait := limit.wait(who):
            return error(429, "too_many_tries", f"Too many wrong passwords. Try again in {wait // 60 + 1} minutes", {"Retry-After": str(wait)})
        with reading.connect() as c:
            person = c.execute(select(people).where(people.c.email == body.email, people.c.active)).first()
        if not s.right_password(body.password, person and person.password):
            limit.wrong(who)
            raise Problem(401, "wrong_details", "The email or password is wrong")
        limit.right(who)
        token, stored = s.new_secret("person")
        with engine.begin() as c:
            c.execute(delete(sessions).where(sessions.c.expires <= s.now()))
            c.execute(insert(sessions).values(token=stored, person_id=person.id, expires=s.now(hours=8)))
        return {"token": token, "expires_in": 8 * 3600, "name": person.name, "role": person.role}

    @app.post("/v1/sign-out", tags=["Sign-in"], status_code=204)
    def sign_out(_who: Reader, given: Annotated[HTTPAuthorizationCredentials, Depends(bearer)]):
        with engine.begin() as c:
            c.execute(delete(sessions).where(sessions.c.token == s.digest(given.credentials)))

    @app.get("/v1/me", tags=["Sign-in"])
    def me(who: Anyone):
        return {"name": who.name, "role": who.role}

    # --- products and stock

    def product(c, sku: str):
        row = c.execute(select(products).where(products.c.sku == sku.upper())).first()
        if row is None:
            raise Problem(404, "not_found", "There is no such product")
        return row

    @app.get("/v1/products", tags=["Products"])
    def list_products(who: Anyone, search: Find = "", category: Find = "", low: bool = False, limit: Limit = 50, offset: Offset = 0):
        """Products by name. Apps only see products that are for sale. `low=true` lists what to reorder."""
        rules = [products.c.active] if who.role == "app" or low else []
        if search.strip():
            rules.append(search_products(search.strip()))
        if category:
            rules.append(products.c.category == category)
        if low:
            rules.append(products.c.stock <= products.c.reorder_at)
        with reading.connect() as c:
            return page(c, select(products).where(*rules).order_by(products.c.name, products.c.id),
                        select(func.count()).select_from(products).where(*rules), limit, offset, show_product)

    @app.get("/v1/products/{sku}", tags=["Products"])
    def get_product(sku: str, who: Anyone):
        with reading.connect() as c:
            row = product(c, sku)
        if who.role == "app" and not row.active:
            raise Problem(404, "not_found", "There is no such product")
        return show_product(row)

    @app.post("/v1/products", tags=["Products"], status_code=201)
    def add_product(body: NewProduct, _who: Admin):
        """New products start with no stock. Add stock with a movement, so that there is a record of it."""
        try:
            with engine.begin() as c:
                values = body.model_dump() | {"price": int(body.price * 100), "stock": 0, "active": True}
                return show_product(c.execute(insert(products).values(values).returning(products)).one())
        except IntegrityError:
            raise Problem(409, "already_exists", "There is already a product with this SKU") from None

    @app.patch("/v1/products/{sku}", tags=["Products"])
    def edit_product(sku: str, body: EditProduct, _who: Admin):
        values = body.model_dump(exclude_unset=True)
        if "price" in values:
            values["price"] = int(values["price"] * 100)
        with engine.begin() as c:
            row = product(c, sku)
            if values:
                row = c.execute(update(products).where(products.c.id == row.id).values(values).returning(products)).one()
            return show_product(row)

    @app.post("/v1/products/{sku}/movements", tags=["Stock"], status_code=201)
    def add_movement(sku: str, body: Movement, who: Staff):
        """Receive a delivery, or correct a count. Stock can never go below zero."""
        if body.change == 0 or (body.kind == "delivery" and body.change < 0):
            raise Problem(422, "not_valid", "A delivery must add stock, and a change cannot be 0")
        with engine.begin() as c:
            balance = move_stock(c, product(c, sku).id, body.change, body.kind, who.name, body.note)
        return {"sku": sku.upper(), "change": body.change, "stock": balance}

    @app.get("/v1/products/{sku}/movements", tags=["Stock"])
    def list_movements(sku: str, _who: Reader, limit: Limit = 50, offset: Offset = 0):
        """Every change to a product's stock, newest first: why, who and what was left."""
        with reading.connect() as c:
            mine = movements.c.product_id == product(c, sku).id
            return page(c, select(movements, orders.c.code).outerjoin(orders).where(mine).order_by(movements.c.id.desc()),
                        select(func.count()).select_from(movements).where(mine), limit, offset,
                        lambda m: {"change": m.change, "stock": m.balance, "kind": m.kind, "note": m.note, "order": m.code, "who": m.who, "at": m.at})

    # --- orders

    @app.post("/v1/orders", tags=["Orders"], status_code=201)
    def add_order(body: NewOrder, who: Orderer, response: Response,
                  idempotency_key: Annotated[str | None, Header(min_length=8, max_length=100, pattern=r"^[\x21-\x7e]+$")] = None):
        """Place an order. All of it is accepted and its stock is taken, or none of it is."""
        data = body.model_dump()
        if data["expected_total"] is not None:
            data["expected_total"] = int(data["expected_total"] * 100)
        order, new = place_order(engine, data, who.owner, who.name, idempotency_key)
        if not new:
            response.status_code = 200
        return order

    def owned(who: Caller) -> str | None:
        return who.owner if who.role == "app" else None

    @app.get("/v1/orders", tags=["Orders"])
    def list_orders(who: Anyone, status: Literal["placed", "packed", "sent", "delivered", "cancelled"] | None = None,
                    search: Find = "", limit: Limit = 50, offset: Offset = 0):
        """Newest first. Search looks at the order code, customer and phone."""
        rules = [orders.c.owner == who.owner] if who.role == "app" else []
        if status:
            rules.append(orders.c.status == status)
        if search.strip():
            pattern = like(search.strip())
            rules.append(func.lower(orders.c.code + " " + orders.c.customer + " " + orders.c.phone).like(pattern, escape="\\"))
        with reading.connect() as c:
            return page(c, select(orders).where(*rules).order_by(orders.c.id.desc()),
                        select(func.count()).select_from(orders).where(*rules), limit, offset, lambda r: read_order(c, r))

    @app.get("/v1/orders/{code}", tags=["Orders"])
    def get_order(code: str, who: Anyone):
        with reading.connect() as c:
            return read_order(c, find_order(c, code, owned(who)))

    @app.post("/v1/orders/{code}/status", tags=["Orders"])
    def set_status(code: str, body: NewStatus, who: Orderer):
        """placed → packed → sent → delivered. Placed and packed orders can be cancelled, which returns the stock."""
        if who.role == "app" and body.status != "cancelled":
            raise Problem(403, "not_allowed", "An app can only cancel its orders")
        return change_status(engine, code, body.status, who.name, owned(who))

    @app.post("/v1/orders/{code}/paid", tags=["Orders"])
    def set_paid(code: str, who: Staff):
        """Write down that the money arrived. This service does not take payments."""
        return mark_paid(engine, code, who.name)

    @app.get("/v1/reports/sales", tags=["Reports"])
    def sales(_who: Reader, days: Annotated[int, Query(ge=1, le=366)] = 30):
        """Orders and best sellers for the last days, without cancelled orders. A day here is a UTC day."""
        since = s.now(days=1 - days)[:10]
        real = (orders.c.created >= since) & (orders.c.status != "cancelled")
        day = func.substr(orders.c.created, 1, 10)
        with reading.connect() as c:
            per_day = c.execute(select(day, func.count(), func.sum(orders.c.total)).where(real).group_by(day).order_by(day)).all()
            sold = func.sum(lines.c.quantity)
            best = c.execute(select(lines.c.sku, func.max(lines.c.name), sold, func.sum(lines.c.quantity * lines.c.price))
                             .join(orders).where(real).group_by(lines.c.sku).order_by(sold.desc(), lines.c.sku).limit(10)).all()
        return {"since": since, "orders": sum(d[1] for d in per_day), "total": kwacha(int(sum(d[2] for d in per_day))),
                "days": [{"day": d[0], "orders": d[1], "total": kwacha(int(d[2]))} for d in per_day],
                "best_sellers": [{"sku": b[0], "name": b[1], "sold": int(b[2]), "total": kwacha(int(b[3]))} for b in best]}

    # --- people and app keys

    def show_person(p):
        return {"id": p.id, "email": p.email, "name": p.name, "role": p.role, "active": p.active}

    @app.get("/v1/people", tags=["People and keys"])
    def list_people(_who: Admin):
        with reading.connect() as c:
            return [show_person(p) for p in c.execute(select(people).order_by(people.c.id)).all()]

    @app.post("/v1/people", tags=["People and keys"], status_code=201)
    def add_person(body: NewPerson, _who: Admin):
        try:
            with engine.begin() as c:
                values = body.model_dump() | {"password": s.hash_password(body.password), "active": True}
                return show_person(c.execute(insert(people).values(values).returning(people)).one())
        except IntegrityError:
            raise Problem(409, "already_exists", "There is already a person with this email") from None

    @app.patch("/v1/people/{person_id}", tags=["People and keys"])
    def edit_person(person_id: int, body: EditPerson, _who: Admin):
        """A new password, a new role or `active: false` ends that person's sign-ins. One admin must always remain."""
        values = body.model_dump(exclude_unset=True)
        if "password" in values:
            values["password"] = s.hash_password(values["password"])
        with engine.begin() as c:
            # Locks the admins (PostgreSQL), so that two admins cannot remove each other at the same moment.
            admins = c.execute(select(people.c.id).where(people.c.role == "admin", people.c.active).order_by(people.c.id).with_for_update()).scalars().all()
            row = c.execute(select(people).where(people.c.id == person_id)).first()
            if row is None:
                raise Problem(404, "not_found", "There is no such person")
            if admins == [person_id] and (values.get("role", "admin") != "admin" or values.get("active") is False):
                raise Problem(409, "last_admin", "There must be at least one admin")
            if values:
                row = c.execute(update(people).where(people.c.id == person_id).values(values).returning(people)).one()
            if values.keys() - {"name"}:
                c.execute(delete(sessions).where(sessions.c.person_id == person_id))
            return show_person(row)

    @app.get("/v1/keys", tags=["People and keys"])
    def list_keys(_who: Admin):
        with reading.connect() as c:
            return [{"id": k.id, "name": k.name, "active": k.active, "created": k.created} for k in c.execute(select(keys).order_by(keys.c.id)).all()]

    @app.post("/v1/keys", tags=["People and keys"], status_code=201)
    def add_key(body: NewKey, _who: Admin):
        """Make a key for another app. It is shown once and cannot be read again."""
        secret, stored = s.new_secret("app")
        with engine.begin() as c:
            row = c.execute(insert(keys).values(name=body.name, secret=stored, active=True, created=s.now()).returning(keys)).one()
        return {"id": row.id, "name": row.name, "key": secret}

    @app.delete("/v1/keys/{key_id}", tags=["People and keys"], status_code=204)
    def stop_key(key_id: int, _who: Admin):
        with engine.begin() as c:
            if not c.execute(update(keys).where(keys.c.id == key_id).values(active=False)).rowcount:
                raise Problem(404, "not_found", "There is no such key")

    return app


def from_environment() -> FastAPI:
    return create_app(os.environ.get("DATABASE_URL", "sqlite:///stock.db"))
