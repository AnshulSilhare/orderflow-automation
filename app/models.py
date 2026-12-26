"""The database tables. The connection is in database.py.

Money is in whole rupees. Times are India time (IST), saved without a zone.
"""
from datetime import date, datetime

from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(10), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    credit_limit: Mapped[int]
    outstanding: Mapped[int]
    oldest_overdue_days: Mapped[int]


class Item(Base):
    __tablename__ = "items"
    id: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(String(10), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    unit_price: Mapped[int]
    on_hand: Mapped[int]
    reserved: Mapped[int] = mapped_column(default=0)


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_no: Mapped[str] = mapped_column(String(20), unique=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))  # can be empty only in order entry
    value: Mapped[int]
    promised_date: Mapped[date | None]  # can be empty only in order entry
    current_step: Mapped[str] = mapped_column(String(20), index=True)
    expected_stock_date: Mapped[date | None]

    customer: Mapped[Customer | None] = relationship()
    lines: Mapped[list["OrderLine"]] = relationship(order_by="OrderLine.id")
    steps: Mapped[list["StepLog"]] = relationship(order_by="StepLog.id")
    notes: Mapped[list["Note"]] = relationship(order_by="[Note.created_at, Note.id]")
    history: Mapped[list["AuditLog"]] = relationship(order_by="AuditLog.id")
    suggestions: Mapped[list["Suggestion"]] = relationship(order_by="Suggestion.id")


class OrderLine(Base):
    __tablename__ = "order_lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"))
    qty: Mapped[int]

    item: Mapped[Item] = relationship()


class StepLog(Base):
    """One row each time an order enters a step. finished_at is empty while the order is still there."""
    __tablename__ = "step_log"
    __table_args__ = {"sqlite_autoincrement": True}  # numbers are never used again, so a button from before a reset does nothing
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    step: Mapped[str] = mapped_column(String(20))
    owner_role: Mapped[str] = mapped_column(String(20))
    started_at: Mapped[datetime]
    due_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    result: Mapped[str | None] = mapped_column(Text)
    reminded_at: Mapped[datetime | None]
    escalated_at: Mapped[datetime | None]


class Note(Base):
    __tablename__ = "notes"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    step_log_id: Mapped[int] = mapped_column(ForeignKey("step_log.id"))
    author_role: Mapped[str] = mapped_column(String(20))
    text: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime]


class Suggestion(Base):
    """A suggested delay reason. It stays pending until a person confirms or corrects it. Sample reasons are part of the dummy data:
    they are decided from the start, and reviewed_by is empty because no person did it."""
    __tablename__ = "suggestions"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    step_log_id: Mapped[int] = mapped_column(ForeignKey("step_log.id"))
    source: Mapped[str] = mapped_column(String(10))  # ai, rule or sample
    reason_code: Mapped[str] = mapped_column(String(30))
    confidence: Mapped[str] = mapped_column(String(10))
    evidence: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(10), default="pending")
    final_reason: Mapped[str | None] = mapped_column(String(30))
    reviewed_by: Mapped[str | None] = mapped_column(String(20))
    reviewed_at: Mapped[datetime | None]


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    to_role: Mapped[str] = mapped_column(String(20))
    type: Mapped[str] = mapped_column(String(20))
    text: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime]
    read_at: Mapped[datetime | None]


class StepLimit(Base):
    """Owner and time limit of each step. Change a limit here, not in the code."""
    __tablename__ = "step_limits"
    step: Mapped[str] = mapped_column(String(20), primary_key=True)
    owner_role: Mapped[str] = mapped_column(String(20))
    limit_hours: Mapped[int | None]  # empty: the limit is the expected stock date


class AuditLog(Base):
    """Who changed what, when and why."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    action: Mapped[str] = mapped_column(String(30))
    old: Mapped[str | None] = mapped_column(String(30))
    new: Mapped[str | None] = mapped_column(String(30))
    reason: Mapped[str | None] = mapped_column(Text)
    by_role: Mapped[str] = mapped_column(String(20))
    at: Mapped[datetime]


class DemoState(Base):
    """One row: when the dummy data was last put in."""
    __tablename__ = "demo_state"
    id: Mapped[int] = mapped_column(primary_key=True)
    filled_at: Mapped[datetime]
