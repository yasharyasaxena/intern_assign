"""Add workflow and automation fields."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002_workflows"
down_revision = "0001_foundation"
branch_labels = None
depends_on = None

STATUSES = (
    "READY", "CHASING", "PROMISED", "DISPUTED", "PAYMENT_REVIEW",
    "PROMISE_OVERDUE", "NO_REPLY", "PAID", "CLOSED",
)
STATUS_CONSTRAINT = "ck_invoices_invoice_status"


def status_constraint(values):
    op.create_check_constraint(
        op.f(STATUS_CONSTRAINT), "invoices",
        "status IN (" + ", ".join(repr(value) for value in values) + ")",
    )


def upgrade():
    op.drop_constraint(op.f(STATUS_CONSTRAINT), "invoices", type_="check")
    op.alter_column("invoices", "status", type_=sa.String(19))
    status_constraint((*STATUSES, "NO_ACTIONABLE_REPLY"))
    op.add_column("invoices", sa.Column("reply_token", sa.String(64)))
    op.create_unique_constraint(op.f("uq_invoices_reply_token"), "invoices", ["reply_token"])
    op.add_column("followup_cycles", sa.Column("playbook_snapshot", postgresql.JSONB()))
    op.add_column("inbound_events", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("inbound_events", sa.Column("available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_table(
        "automation_settings",
        sa.Column("id", sa.Integer(), nullable=False, autoincrement=False),
        sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_automation_settings")),
    )
    op.execute("INSERT INTO automation_settings (id, paused) VALUES (1, false)")


def downgrade():
    op.drop_table("automation_settings")
    op.drop_column("inbound_events", "available_at")
    op.drop_column("inbound_events", "attempts")
    op.drop_column("followup_cycles", "playbook_snapshot")
    op.drop_constraint(op.f("uq_invoices_reply_token"), "invoices", type_="unique")
    op.drop_column("invoices", "reply_token")
    op.drop_constraint(op.f(STATUS_CONSTRAINT), "invoices", type_="check")
    op.execute("UPDATE invoices SET status = 'NO_REPLY' WHERE status = 'NO_ACTIONABLE_REPLY'")
    op.alter_column("invoices", "status", type_=sa.String(15))
    status_constraint(STATUSES)
