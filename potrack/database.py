"""Tables, engine and sessions.

Postgres (Supabase) in production; SQLite is allowed for local development and tests.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, Numeric,
    String, Text, Uuid, create_engine, event, func, text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker

from .settings import settings

STATUSES = ("DRAFT", "SUBMITTED", "APPROVED", "REJECTED")
ACTIONS = ("CREATED", "EDITED", "SUBMITTED", "RESUBMITTED", "APPROVED", "REJECTED")
METHODS = ("text_layer", "ocr", "none")


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True)
    email: Mapped[str] = mapped_column(String(200), unique=True)
    full_name: Mapped[str] = mapped_column(String(120))
    # Supabase Auth user id (AUTH_MODE=supabase). Supabase owns the password in that mode.
    supabase_uid: Mapped[str | None] = mapped_column(String(64), unique=True)
    # bcrypt hash, only used when AUTH_MODE=local (offline development and tests).
    password_hash: Mapped[str | None] = mapped_column(String(100))
    is_creator: Mapped[bool] = mapped_column(Boolean, default=False)
    is_approver: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    @property
    def role_label(self) -> str:
        roles = [name for flag, name in ((self.is_creator, "Creator"), (self.is_approver, "Approver")) if flag]
        return " + ".join(roles) or "No role"


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    __table_args__ = (
        CheckConstraint(f"status IN {STATUSES}", name="po_status_valid"),
        CheckConstraint(f"extraction_method IN {METHODS}", name="po_method_valid"),
        CheckConstraint("total_paise IS NULL OR total_paise >= 0", name="po_total_not_negative"),
    )

    # Random UUIDs: ids can't be guessed or counted, which is why 403 (not 404) is safe for other people's POs.
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    po_number: Mapped[str | None] = mapped_column(String(60))
    # Canonical form used for the duplicate guard: "po 2026–001" and "PO-2026-001" collide.
    po_number_key: Mapped[str | None] = mapped_column(String(60), unique=True)
    po_date: Mapped[date | None] = mapped_column(Date)
    vendor_name: Mapped[str | None] = mapped_column(String(200))
    total_paise: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(12), default="DRAFT", index=True)
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)

    file_key: Mapped[str | None] = mapped_column(String(200))
    file_name: Mapped[str | None] = mapped_column(String(200))
    extraction_method: Mapped[str] = mapped_column(String(12))
    extraction_summary: Mapped[str | None] = mapped_column(Text)   # plain-language note shown on the PO page
    extraction_raw: Mapped[str | None] = mapped_column(Text)       # JSON of what the reader produced, kept for audit

    revision: Mapped[int] = mapped_column(Integer, default=1)      # optimistic lock for edits
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    creator: Mapped[User] = relationship(lazy="joined")
    lines: Mapped[list["LineItem"]] = relationship(
        back_populates="po", order_by="LineItem.position", cascade="all, delete-orphan"
    )
    events: Mapped[list["HistoryEvent"]] = relationship(order_by="HistoryEvent.id", viewonly=True)


class LineItem(Base):
    __tablename__ = "line_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    po_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("purchase_orders.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    sku: Mapped[str | None] = mapped_column(String(60))
    description: Mapped[str | None] = mapped_column(String(400))
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))
    unit_price_paise: Mapped[int | None] = mapped_column(BigInteger)
    line_total_paise: Mapped[int | None] = mapped_column(BigInteger)

    po: Mapped[PurchaseOrder] = relationship(back_populates="lines")


class HistoryEvent(Base):
    """Append-only. The app never updates or deletes these, and a DB trigger refuses it too."""
    __tablename__ = "history_events"
    __table_args__ = (CheckConstraint(f"action IN {ACTIONS}", name="history_action_valid"),)

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    po_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(12))
    status_before: Mapped[str | None] = mapped_column(String(12))
    status_after: Mapped[str] = mapped_column(String(12))
    note: Mapped[str | None] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())  # DB server time

    actor: Mapped[User] = relationship(lazy="joined")


_PG_GUARD = [
    """
    CREATE OR REPLACE FUNCTION history_events_block_change() RETURNS trigger AS $$
    BEGIN
      RAISE EXCEPTION 'history_events is append-only: % is not allowed', TG_OP;
    END;
    $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS history_events_append_only ON history_events",
    """
    CREATE TRIGGER history_events_append_only BEFORE UPDATE OR DELETE ON history_events
    FOR EACH ROW EXECUTE FUNCTION history_events_block_change()
    """,
    # Supabase also exposes the public schema through its REST API (PostgREST) to anyone holding the
    # publishable/anon key. Row-level security with no policies makes that API see nothing. The app
    # connects as the tables' owner, which bypasses RLS, so it is unaffected.
    *[f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY"
      for t in ("users", "purchase_orders", "line_items", "history_events")],
]
_SQLITE_GUARD = [
    """CREATE TRIGGER IF NOT EXISTS history_events_no_update BEFORE UPDATE ON history_events
       BEGIN SELECT RAISE(ABORT, 'history_events is append-only: UPDATE is not allowed'); END""",
    """CREATE TRIGGER IF NOT EXISTS history_events_no_delete BEFORE DELETE ON history_events
       BEGIN SELECT RAISE(ABORT, 'history_events is append-only: DELETE is not allowed'); END""",
]


def make_engine(url: str):
    if url.startswith("sqlite"):
        db_file = url.split("///", 1)[-1]
        if db_file and db_file != ":memory:":
            Path(db_file).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 15})

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(conn, _record):
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")

        return engine
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    # pre_ping drops connections the pooler closed while the app slept; prepare_threshold=None keeps
    # psycopg working behind Supabase's transaction pooler too.
    return create_engine(
        url, pool_pre_ping=True, pool_size=5, max_overflow=5, pool_recycle=300,
        connect_args={"connect_timeout": 5, "prepare_threshold": None},
    )


engine = make_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def create_schema(bind=None) -> None:
    bind = bind or engine
    Base.metadata.create_all(bind)
    statements = _SQLITE_GUARD if bind.dialect.name == "sqlite" else _PG_GUARD
    with bind.begin() as conn:
        for sql in statements:
            conn.execute(text(sql))


def get_db():
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def database_is_up(timeout_s: int = 3) -> bool:
    try:
        with engine.connect() as conn:
            if engine.dialect.name == "postgresql":
                conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout_s * 1000)}"))
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
