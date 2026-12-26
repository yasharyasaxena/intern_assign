from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Timestamp, CreatedAt, Base


class InboundEvent(Base):
    __tablename__ = "inbound_events"
    __table_args__ = (
        sa.UniqueConstraint("provider", "provider_event_id"),
        sa.Index("ix_inbound_events_pending", "available_at", "received_at", "id",
                 postgresql_where=sa.text("processed_at IS NULL AND stage <> 'FAILED'")),
        sa.Index("ix_inbound_events_lease_expires_at", "lease_expires_at",
                 postgresql_where=sa.text("claim_token IS NOT NULL")),
        sa.Index("ix_inbound_events_customer_order", "verified_customer_id", "received_at", "id",
                 postgresql_where=sa.text("processed_at IS NULL AND verified_customer_id IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(sa.String(50))
    provider_event_id: Mapped[str] = mapped_column(sa.String(255))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    received_at: Mapped[CreatedAt]
    processed_at: Mapped[Timestamp | None]
    last_error: Mapped[str | None] = mapped_column(sa.Text)
    attempts: Mapped[int] = mapped_column(server_default="0")
    available_at: Mapped[CreatedAt]
    stage: Mapped[str] = mapped_column(sa.String(16), server_default="RECEIVED")
    stage_attempts: Mapped[int] = mapped_column(server_default="0")
    claim_token: Mapped[str | None] = mapped_column(sa.String(32))
    lease_expires_at: Mapped[Timestamp | None]
    verified_customer_id: Mapped[int | None] = mapped_column(sa.ForeignKey("customers.id"))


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
    input_fingerprint: Mapped[str | None] = mapped_column(sa.String(64))
    created_at: Mapped[CreatedAt]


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
