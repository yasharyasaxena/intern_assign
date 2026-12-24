from datetime import date

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Money, Timestamp, CreatedAt, Base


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
