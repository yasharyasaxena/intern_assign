from datetime import date
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Money, Timestamp, CreatedAt, Base


class InvoiceStatus(StrEnum):
    READY = "READY"
    CHASING = "CHASING"
    PROMISED = "PROMISED"
    DISPUTED = "DISPUTED"
    PAYMENT_REVIEW = "PAYMENT_REVIEW"
    PROMISE_OVERDUE = "PROMISE_OVERDUE"
    NO_REPLY = "NO_REPLY"
    NO_ACTIONABLE_REPLY = "NO_ACTIONABLE_REPLY"
    PAID = "PAID"
    CLOSED = "CLOSED"


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(sa.String(250), unique=True)
    contact_name: Mapped[str] = mapped_column(sa.String(250))
    contact_email: Mapped[str] = mapped_column(sa.String(254), index=True)
    created_at: Mapped[CreatedAt]


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        sa.CheckConstraint("amount_inr > 0", name="positive_amount"),
        sa.CheckConstraint(
            "paid_amount_inr >= 0 AND paid_amount_inr <= amount_inr", name="paid_amount"
        ),
        sa.CheckConstraint("due_date >= invoice_date", name="date_order"),
        sa.CheckConstraint("current_step >= 0 AND chase_cycle >= 0", name="progress"),
        sa.Index("ix_invoices_status_next_action_at", "status", "next_action_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(sa.ForeignKey("customers.id"), index=True)
    invoice_no: Mapped[str] = mapped_column(sa.String(80), unique=True)
    invoice_date: Mapped[date]
    due_date: Mapped[date]
    amount_inr: Mapped[Money]
    paid_amount_inr: Mapped[Money] = mapped_column(server_default="0")
    status: Mapped[InvoiceStatus] = mapped_column(
        sa.Enum(
            InvoiceStatus,
            name="invoice_status",
            native_enum=False,
            create_constraint=True,
        ),
        server_default=InvoiceStatus.READY.value,
    )
    current_step: Mapped[int] = mapped_column(server_default="0")
    chase_cycle: Mapped[int] = mapped_column(server_default="0")
    chasing_started_at: Mapped[Timestamp | None]
    next_action_at: Mapped[Timestamp | None]
    reply_token: Mapped[str | None] = mapped_column(sa.String(64), unique=True)
    created_at: Mapped[CreatedAt]


class FollowupCycle(Base):
    __tablename__ = "followup_cycles"
    __table_args__ = (
        sa.UniqueConstraint("invoice_id", "cycle_number"),
        sa.CheckConstraint("cycle_number > 0", name="positive_cycle_number"),
        sa.CheckConstraint("ended_at >= started_at", name="date_order"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(sa.ForeignKey("invoices.id"))
    cycle_number: Mapped[int]
    started_at: Mapped[CreatedAt]
    ended_at: Mapped[Timestamp | None]
    playbook_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
