import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Timestamp, CreatedAt, Base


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
