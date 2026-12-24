from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Timestamp, CreatedAt, Base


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
