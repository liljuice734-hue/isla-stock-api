"""Tables and connections. Works with SQLite (one file) and PostgreSQL."""

from sqlalchemy import (Boolean, CheckConstraint, Column, ForeignKey, Index, Integer, MetaData, String, Table,
                        create_engine, event)
from sqlalchemy.engine import Engine

meta = MetaData()

# Money is whole ngwee (100 ngwee = 1 kwacha), so nothing is lost to rounding.
# Times are UTC text such as 2026-12-31T19:00:00Z, which sorts correctly in both databases.
people = Table(
    "people", meta,
    Column("id", Integer, primary_key=True),
    Column("email", String(254), nullable=False, unique=True),
    Column("name", String(120), nullable=False),
    Column("role", String(10), nullable=False),
    Column("password", String(200), nullable=False),
    Column("active", Boolean, nullable=False, default=True),
)
sessions = Table(
    "sessions", meta,
    Column("token", String(64), primary_key=True),
    Column("person_id", ForeignKey("people.id"), nullable=False),
    Column("expires", String(20), nullable=False),
)
keys = Table(
    "app_keys", meta,
    Column("id", Integer, primary_key=True),
    Column("name", String(120), nullable=False),
    Column("secret", String(64), nullable=False, unique=True),
    Column("active", Boolean, nullable=False, default=True),
    Column("created", String(20), nullable=False),
)
products = Table(
    "products", meta,
    Column("id", Integer, primary_key=True),
    Column("sku", String(40), nullable=False, unique=True),
    Column("name", String(160), nullable=False),
    Column("description", String(1000), nullable=False, default=""),
    Column("category", String(80), nullable=False, default=""),
    Column("price", Integer, nullable=False),
    Column("stock", Integer, nullable=False, default=0),
    Column("reorder_at", Integer, nullable=False, default=0),
    Column("active", Boolean, nullable=False, default=True),
    # The last line of defence: the database itself refuses to go below zero.
    CheckConstraint("stock >= 0", name="stock_not_negative"),
    CheckConstraint("price >= 0", name="price_not_negative"),
)
orders = Table(
    "orders", meta,
    Column("id", Integer, primary_key=True),
    Column("code", String(12), nullable=False, unique=True),
    Column("owner", String(40), nullable=False),
    Column("status", String(12), nullable=False),
    Column("customer", String(120), nullable=False),
    Column("phone", String(30), nullable=False),
    Column("address", String(400), nullable=False, default=""),
    Column("note", String(400), nullable=False, default=""),
    Column("payment", String(20), nullable=False),
    Column("paid", Boolean, nullable=False, default=False),
    Column("total", Integer, nullable=False),
    Column("created", String(20), nullable=False),
    Index("orders_by_status", "status", "id"),
    Index("orders_by_date", "created"),
)
lines = Table(
    "order_lines", meta,
    Column("id", Integer, primary_key=True),
    Column("order_id", ForeignKey("orders.id"), nullable=False, index=True),
    Column("product_id", ForeignKey("products.id"), nullable=False),
    Column("sku", String(40), nullable=False),
    Column("name", String(160), nullable=False),
    Column("price", Integer, nullable=False),
    Column("quantity", Integer, nullable=False),
)
events = Table(
    "order_events", meta,
    Column("id", Integer, primary_key=True),
    Column("order_id", ForeignKey("orders.id"), nullable=False, index=True),
    Column("what", String(20), nullable=False),
    Column("who", String(140), nullable=False),
    Column("at", String(20), nullable=False),
)
movements = Table(
    "stock_movements", meta,
    Column("id", Integer, primary_key=True),
    Column("product_id", ForeignKey("products.id"), nullable=False, index=True),
    Column("change", Integer, nullable=False),
    Column("balance", Integer, nullable=False),
    Column("kind", String(12), nullable=False),
    Column("note", String(200), nullable=False, default=""),
    Column("order_id", ForeignKey("orders.id")),
    Column("who", String(140), nullable=False),
    Column("at", String(20), nullable=False),
)
requests = Table(
    "repeat_keys", meta,
    Column("owner", String(40), primary_key=True),
    Column("key", String(100), primary_key=True),
    Column("fingerprint", String(64), nullable=False),
    Column("order_id", ForeignKey("orders.id")),
)


def connect(url: str) -> Engine:
    """Open the database and create any missing tables."""
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_engine(url, pool_pre_ping=True)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def _settings(connection, _record):
            connection.isolation_level = None  # we start transactions ourselves, just below
            for line in ("journal_mode=WAL", "foreign_keys=ON", "busy_timeout=10000"):
                connection.execute(f"PRAGMA {line}").close()

        @event.listens_for(engine, "begin")
        def _begin(connection):
            # Changes take the write lock first, so two orders are handled one after the other.
            reading = connection.get_execution_options().get("reading")
            connection.exec_driver_sql("BEGIN" if reading else "BEGIN IMMEDIATE")
    meta.create_all(engine)
    return engine
