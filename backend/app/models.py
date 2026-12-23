from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

Money = Annotated[Decimal, mapped_column(sa.Numeric(14, 2))]
Timestamp = Annotated[datetime, mapped_column(sa.DateTime(timezone=True))]
CreatedAt = Annotated[
    datetime, mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
]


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


class Base(DeclarativeBase):
    metadata = sa.MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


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


class AutomationSettings(Base):
    __tablename__ = "automation_settings"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    paused: Mapped[bool] = mapped_column(server_default=sa.false())


class WorkerHealth(Base):
    __tablename__ = "worker_health"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    last_heartbeat_at: Mapped[Timestamp]
    last_cycle_started_at: Mapped[Timestamp | None]
    last_success_at: Mapped[Timestamp | None]
    last_error: Mapped[str | None] = mapped_column(sa.Text)


class InboundEvent(Base):
    __tablename__ = "inbound_events"
    __table_args__ = (sa.UniqueConstraint("provider", "provider_event_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(sa.String(50))
    provider_event_id: Mapped[str] = mapped_column(sa.String(255))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    received_at: Mapped[CreatedAt]
    processed_at: Mapped[Timestamp | None]
    last_error: Mapped[str | None] = mapped_column(sa.Text)
    attempts: Mapped[int] = mapped_column(server_default="0")
    available_at: Mapped[CreatedAt]


class EmailMessage(Base):
    __tablename__ = "email_messages"
    __table_args__ = (
        sa.CheckConstraint("direction IN ('INBOUND', 'OUTBOUND')", name="direction"),
        sa.UniqueConstraint("provider", "provider_message_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("customers.id"), index=True
    )
    inbound_event_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("inbound_events.id"), unique=True
    )
    direction: Mapped[str] = mapped_column(sa.String(8))
    provider: Mapped[str | None] = mapped_column(sa.String(50))
    provider_message_id: Mapped[str | None] = mapped_column(sa.String(255))
    message_id: Mapped[str | None] = mapped_column(sa.Text, index=True)
    in_reply_to: Mapped[str | None] = mapped_column(sa.Text)
    sender: Mapped[str] = mapped_column(sa.String(254))
    recipients: Mapped[list[str]] = mapped_column(JSONB)
    subject: Mapped[str] = mapped_column(sa.Text)
    body: Mapped[str] = mapped_column(sa.Text)
    occurred_at: Mapped[CreatedAt]


class MessageInvoice(Base):
    __tablename__ = "message_invoices"

    message_id: Mapped[int] = mapped_column(
        sa.ForeignKey("email_messages.id"), primary_key=True
    )
    invoice_id: Mapped[int] = mapped_column(
        sa.ForeignKey("invoices.id"), primary_key=True, index=True
    )


class ReplyAnalysis(Base):
    __tablename__ = "reply_analyses"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int] = mapped_column(
        sa.ForeignKey("email_messages.id"), unique=True
    )
    model: Mapped[str] = mapped_column(sa.String(100))
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[CreatedAt]


class PaymentPromise(Base):
    __tablename__ = "payment_promises"
    __table_args__ = (
        sa.CheckConstraint("amount_inr > 0", name="positive_amount"),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'FULFILLED', 'OVERDUE', 'CANCELLED')", name="status"
        ),
        sa.Index("ix_payment_promises_status_promised_date", "status", "promised_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(sa.ForeignKey("invoices.id"), index=True)
    source_message_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("email_messages.id")
    )
    amount_inr: Mapped[Money]
    promised_date: Mapped[date]
    status: Mapped[str] = mapped_column(sa.String(12), server_default="ACTIVE")
    created_at: Mapped[CreatedAt]


class PaymentClaim(Base):
    __tablename__ = "payment_claims"
    __table_args__ = (
        sa.CheckConstraint("amount_inr > 0", name="positive_amount"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'CONFIRMED', 'REJECTED')", name="status"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_message_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("email_messages.id"), index=True
    )
    amount_inr: Mapped[Money | None]
    payment_reference: Mapped[str | None] = mapped_column(sa.Text)
    status: Mapped[str] = mapped_column(sa.String(12), server_default="PENDING")
    created_at: Mapped[CreatedAt]
    resolved_at: Mapped[Timestamp | None]


class PaymentAllocation(Base):
    __tablename__ = "payment_allocations"
    __table_args__ = (
        sa.UniqueConstraint("claim_id", "invoice_id"),
        sa.CheckConstraint("amount_inr > 0", name="positive_amount"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    claim_id: Mapped[int] = mapped_column(sa.ForeignKey("payment_claims.id"))
    invoice_id: Mapped[int] = mapped_column(sa.ForeignKey("invoices.id"), index=True)
    amount_inr: Mapped[Money]
    created_at: Mapped[CreatedAt]


class Dispute(Base):
    __tablename__ = "disputes"
    __table_args__ = (
        sa.CheckConstraint("status IN ('OPEN', 'RESOLVED', 'CLOSED')", name="status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(sa.ForeignKey("invoices.id"), index=True)
    source_message_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("email_messages.id")
    )
    reason: Mapped[str] = mapped_column(sa.Text)
    status: Mapped[str] = mapped_column(sa.String(12), server_default="OPEN")
    created_at: Mapped[CreatedAt]
    resolved_at: Mapped[Timestamp | None]


class ReviewTask(Base):
    __tablename__ = "review_tasks"
    __table_args__ = (
        sa.CheckConstraint(
            "invoice_id IS NOT NULL OR source_message_id IS NOT NULL", name="subject"
        ),
        sa.Index("ix_review_tasks_status_created_at", "status", "created_at"),
        sa.CheckConstraint("status IN ('OPEN', 'RESOLVED')", name="status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("invoices.id"), index=True
    )
    source_message_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("email_messages.id")
    )
    kind: Mapped[str] = mapped_column(sa.String(40))
    reason: Mapped[str] = mapped_column(sa.Text)
    status: Mapped[str] = mapped_column(sa.String(12), server_default="OPEN")
    resolution: Mapped[str | None] = mapped_column(sa.Text)
    created_at: Mapped[CreatedAt]
    resolved_at: Mapped[Timestamp | None]


class ActivityLog(Base):
    __tablename__ = "activity_logs"
    __table_args__ = (
        sa.Index("ix_activity_logs_invoice_id_created_at", "invoice_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int | None] = mapped_column(sa.ForeignKey("invoices.id"))
    message_id: Mapped[int | None] = mapped_column(sa.ForeignKey("email_messages.id"))
    event_type: Mapped[str] = mapped_column(sa.String(50))
    reason: Mapped[str] = mapped_column(sa.Text)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[CreatedAt] = mapped_column(index=True)


class OutboundJob(Base):
    __tablename__ = "outbound_jobs"
    __table_args__ = (
        sa.UniqueConstraint("invoice_id", "chase_cycle", "step"),
        sa.ForeignKeyConstraint(
            ("invoice_id", "chase_cycle"),
            ("followup_cycles.invoice_id", "followup_cycles.cycle_number"),
        ),
        sa.CheckConstraint(
            "chase_cycle > 0 AND step > 0 AND attempts >= 0", name="progress"
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'SENDING', 'SENT', 'FAILED', 'CANCELLED')",
            name="status",
        ),
        sa.Index("ix_outbound_jobs_status_available_at", "status", "available_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int]
    message_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("email_messages.id"), unique=True
    )
    chase_cycle: Mapped[int]
    step: Mapped[int]
    idempotency_key: Mapped[str] = mapped_column(sa.String(255), unique=True)
    status: Mapped[str] = mapped_column(sa.String(12), server_default="PENDING")
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    attempts: Mapped[int] = mapped_column(server_default="0")
    available_at: Mapped[CreatedAt]
    claimed_at: Mapped[Timestamp | None]
    sent_at: Mapped[Timestamp | None]
    last_error: Mapped[str | None] = mapped_column(sa.Text)
    created_at: Mapped[CreatedAt]
