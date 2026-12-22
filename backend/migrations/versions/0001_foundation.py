"""Create invoice follow-up foundation tables."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_foundation"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=250), nullable=False),
        sa.Column("contact_name", sa.String(length=250), nullable=False),
        sa.Column("contact_email", sa.String(length=254), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customers")),
        sa.UniqueConstraint("name", name=op.f("uq_customers_name")),
    )
    op.create_index(
        op.f("ix_customers_contact_email"), "customers", ["contact_email"], unique=False
    )
    op.create_table(
        "inbound_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("provider_event_id", sa.String(length=255), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_inbound_events")),
        sa.UniqueConstraint(
            "provider", "provider_event_id", name=op.f("uq_inbound_events_provider")
        ),
    )
    op.create_table(
        "email_messages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("customer_id", sa.Integer(), nullable=True),
        sa.Column("inbound_event_id", sa.Integer(), nullable=True),
        sa.Column("direction", sa.String(length=8), nullable=False),
        sa.Column("provider", sa.String(length=50), nullable=True),
        sa.Column("provider_message_id", sa.String(length=255), nullable=True),
        sa.Column("message_id", sa.Text(), nullable=True),
        sa.Column("in_reply_to", sa.Text(), nullable=True),
        sa.Column("sender", sa.String(length=254), nullable=False),
        sa.Column("recipients", postgresql.JSONB(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "direction IN ('INBOUND', 'OUTBOUND')",
            name=op.f("ck_email_messages_direction"),
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customers.id"],
            name=op.f("fk_email_messages_customer_id_customers"),
        ),
        sa.ForeignKeyConstraint(
            ["inbound_event_id"],
            ["inbound_events.id"],
            name=op.f("fk_email_messages_inbound_event_id_inbound_events"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_email_messages")),
        sa.UniqueConstraint(
            "inbound_event_id", name=op.f("uq_email_messages_inbound_event_id")
        ),
        sa.UniqueConstraint(
            "provider", "provider_message_id", name=op.f("uq_email_messages_provider")
        ),
    )
    op.create_index(
        op.f("ix_email_messages_customer_id"),
        "email_messages",
        ["customer_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_email_messages_message_id"),
        "email_messages",
        ["message_id"],
        unique=False,
    )
    op.create_table(
        "invoices",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("customer_id", sa.Integer(), nullable=False),
        sa.Column("invoice_no", sa.String(length=80), nullable=False),
        sa.Column("invoice_date", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("amount_inr", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column(
            "paid_amount_inr",
            sa.Numeric(precision=14, scale=2),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "READY",
                "CHASING",
                "PROMISED",
                "DISPUTED",
                "PAYMENT_REVIEW",
                "PROMISE_OVERDUE",
                "NO_REPLY",
                "PAID",
                "CLOSED",
                name="invoice_status",
                native_enum=False,
                create_constraint=True,
            ),
            server_default="READY",
            nullable=False,
        ),
        sa.Column("current_step", sa.Integer(), server_default="0", nullable=False),
        sa.Column("chase_cycle", sa.Integer(), server_default="0", nullable=False),
        sa.Column("chasing_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_action_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("amount_inr > 0", name=op.f("ck_invoices_positive_amount")),
        sa.CheckConstraint(
            "current_step >= 0 AND chase_cycle >= 0", name=op.f("ck_invoices_progress")
        ),
        sa.CheckConstraint(
            "due_date >= invoice_date", name=op.f("ck_invoices_date_order")
        ),
        sa.CheckConstraint(
            "paid_amount_inr >= 0 AND paid_amount_inr <= amount_inr",
            name=op.f("ck_invoices_paid_amount"),
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customers.id"],
            name=op.f("fk_invoices_customer_id_customers"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invoices")),
        sa.UniqueConstraint("invoice_no", name=op.f("uq_invoices_invoice_no")),
    )
    op.create_index(
        op.f("ix_invoices_customer_id"), "invoices", ["customer_id"], unique=False
    )
    op.create_index(
        "ix_invoices_status_next_action_at",
        "invoices",
        ["status", "next_action_at"],
        unique=False,
    )
    op.create_table(
        "activity_logs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("invoice_id", sa.Integer(), nullable=True),
        sa.Column("message_id", sa.Integer(), nullable=True),
        sa.Column("event_type", sa.String(length=50), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name=op.f("fk_activity_logs_invoice_id_invoices"),
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["email_messages.id"],
            name=op.f("fk_activity_logs_message_id_email_messages"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_activity_logs")),
    )
    op.create_index(
        op.f("ix_activity_logs_created_at"),
        "activity_logs",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_activity_logs_invoice_id_created_at",
        "activity_logs",
        ["invoice_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "disputes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("invoice_id", sa.Integer(), nullable=False),
        sa.Column("source_message_id", sa.Integer(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "status", sa.String(length=12), server_default="OPEN", nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('OPEN', 'RESOLVED', 'CLOSED')", name=op.f("ck_disputes_status")
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name=op.f("fk_disputes_invoice_id_invoices"),
        ),
        sa.ForeignKeyConstraint(
            ["source_message_id"],
            ["email_messages.id"],
            name=op.f("fk_disputes_source_message_id_email_messages"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_disputes")),
    )
    op.create_index(
        op.f("ix_disputes_invoice_id"), "disputes", ["invoice_id"], unique=False
    )
    op.create_table(
        "followup_cycles",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("invoice_id", sa.Integer(), nullable=False),
        sa.Column("cycle_number", sa.Integer(), nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "cycle_number > 0", name=op.f("ck_followup_cycles_positive_cycle_number")
        ),
        sa.CheckConstraint(
            "ended_at >= started_at", name=op.f("ck_followup_cycles_date_order")
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name=op.f("fk_followup_cycles_invoice_id_invoices"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_followup_cycles")),
        sa.UniqueConstraint(
            "invoice_id", "cycle_number", name=op.f("uq_followup_cycles_invoice_id")
        ),
    )
    op.create_table(
        "message_invoices",
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("invoice_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name=op.f("fk_message_invoices_invoice_id_invoices"),
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["email_messages.id"],
            name=op.f("fk_message_invoices_message_id_email_messages"),
        ),
        sa.PrimaryKeyConstraint(
            "message_id", "invoice_id", name=op.f("pk_message_invoices")
        ),
    )
    op.create_index(
        op.f("ix_message_invoices_invoice_id"),
        "message_invoices",
        ["invoice_id"],
        unique=False,
    )
    op.create_table(
        "payment_claims",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source_message_id", sa.Integer(), nullable=True),
        sa.Column("amount_inr", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("payment_reference", sa.Text(), nullable=True),
        sa.Column(
            "status", sa.String(length=12), server_default="PENDING", nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING', 'CONFIRMED', 'REJECTED')",
            name=op.f("ck_payment_claims_status"),
        ),
        sa.CheckConstraint(
            "amount_inr > 0", name=op.f("ck_payment_claims_positive_amount")
        ),
        sa.ForeignKeyConstraint(
            ["source_message_id"],
            ["email_messages.id"],
            name=op.f("fk_payment_claims_source_message_id_email_messages"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payment_claims")),
    )
    op.create_index(
        op.f("ix_payment_claims_source_message_id"),
        "payment_claims",
        ["source_message_id"],
        unique=False,
    )
    op.create_table(
        "payment_promises",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("invoice_id", sa.Integer(), nullable=False),
        sa.Column("source_message_id", sa.Integer(), nullable=True),
        sa.Column("amount_inr", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("promised_date", sa.Date(), nullable=False),
        sa.Column(
            "status", sa.String(length=12), server_default="ACTIVE", nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'FULFILLED', 'OVERDUE', 'CANCELLED')",
            name=op.f("ck_payment_promises_status"),
        ),
        sa.CheckConstraint(
            "amount_inr > 0", name=op.f("ck_payment_promises_positive_amount")
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name=op.f("fk_payment_promises_invoice_id_invoices"),
        ),
        sa.ForeignKeyConstraint(
            ["source_message_id"],
            ["email_messages.id"],
            name=op.f("fk_payment_promises_source_message_id_email_messages"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payment_promises")),
    )
    op.create_index(
        op.f("ix_payment_promises_invoice_id"),
        "payment_promises",
        ["invoice_id"],
        unique=False,
    )
    op.create_index(
        "ix_payment_promises_status_promised_date",
        "payment_promises",
        ["status", "promised_date"],
        unique=False,
    )
    op.create_table(
        "reply_analyses",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["email_messages.id"],
            name=op.f("fk_reply_analyses_message_id_email_messages"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reply_analyses")),
        sa.UniqueConstraint("message_id", name=op.f("uq_reply_analyses_message_id")),
    )
    op.create_table(
        "review_tasks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("invoice_id", sa.Integer(), nullable=True),
        sa.Column("source_message_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(length=40), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "status", sa.String(length=12), server_default="OPEN", nullable=False
        ),
        sa.Column("resolution", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('OPEN', 'RESOLVED')", name=op.f("ck_review_tasks_status")
        ),
        sa.CheckConstraint(
            "invoice_id IS NOT NULL OR source_message_id IS NOT NULL",
            name=op.f("ck_review_tasks_subject"),
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name=op.f("fk_review_tasks_invoice_id_invoices"),
        ),
        sa.ForeignKeyConstraint(
            ["source_message_id"],
            ["email_messages.id"],
            name=op.f("fk_review_tasks_source_message_id_email_messages"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_review_tasks")),
    )
    op.create_index(
        op.f("ix_review_tasks_invoice_id"), "review_tasks", ["invoice_id"], unique=False
    )
    op.create_index(
        "ix_review_tasks_status_created_at",
        "review_tasks",
        ["status", "created_at"],
        unique=False,
    )
    op.create_table(
        "outbound_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("invoice_id", sa.Integer(), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=True),
        sa.Column("chase_cycle", sa.Integer(), nullable=False),
        sa.Column("step", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column(
            "status", sa.String(length=12), server_default="PENDING", nullable=False
        ),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'SENDING', 'SENT', 'FAILED', 'CANCELLED')",
            name=op.f("ck_outbound_jobs_status"),
        ),
        sa.CheckConstraint(
            "chase_cycle > 0 AND step > 0 AND attempts >= 0",
            name=op.f("ck_outbound_jobs_progress"),
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id", "chase_cycle"],
            ["followup_cycles.invoice_id", "followup_cycles.cycle_number"],
            name=op.f("fk_outbound_jobs_invoice_id_followup_cycles"),
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["email_messages.id"],
            name=op.f("fk_outbound_jobs_message_id_email_messages"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_outbound_jobs")),
        sa.UniqueConstraint(
            "idempotency_key", name=op.f("uq_outbound_jobs_idempotency_key")
        ),
        sa.UniqueConstraint(
            "invoice_id",
            "chase_cycle",
            "step",
            name=op.f("uq_outbound_jobs_invoice_id"),
        ),
        sa.UniqueConstraint("message_id", name=op.f("uq_outbound_jobs_message_id")),
    )
    op.create_index(
        "ix_outbound_jobs_status_available_at",
        "outbound_jobs",
        ["status", "available_at"],
        unique=False,
    )
    op.create_table(
        "payment_allocations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("claim_id", sa.Integer(), nullable=False),
        sa.Column("invoice_id", sa.Integer(), nullable=False),
        sa.Column("amount_inr", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "amount_inr > 0", name=op.f("ck_payment_allocations_positive_amount")
        ),
        sa.ForeignKeyConstraint(
            ["claim_id"],
            ["payment_claims.id"],
            name=op.f("fk_payment_allocations_claim_id_payment_claims"),
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name=op.f("fk_payment_allocations_invoice_id_invoices"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payment_allocations")),
        sa.UniqueConstraint(
            "claim_id", "invoice_id", name=op.f("uq_payment_allocations_claim_id")
        ),
    )
    op.create_index(
        op.f("ix_payment_allocations_invoice_id"),
        "payment_allocations",
        ["invoice_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_payment_allocations_invoice_id"), table_name="payment_allocations"
    )
    op.drop_table("payment_allocations")
    op.drop_index("ix_outbound_jobs_status_available_at", table_name="outbound_jobs")
    op.drop_table("outbound_jobs")
    op.drop_index("ix_review_tasks_status_created_at", table_name="review_tasks")
    op.drop_index(op.f("ix_review_tasks_invoice_id"), table_name="review_tasks")
    op.drop_table("review_tasks")
    op.drop_table("reply_analyses")
    op.drop_index(
        "ix_payment_promises_status_promised_date", table_name="payment_promises"
    )
    op.drop_index(op.f("ix_payment_promises_invoice_id"), table_name="payment_promises")
    op.drop_table("payment_promises")
    op.drop_index(
        op.f("ix_payment_claims_source_message_id"), table_name="payment_claims"
    )
    op.drop_table("payment_claims")
    op.drop_index(op.f("ix_message_invoices_invoice_id"), table_name="message_invoices")
    op.drop_table("message_invoices")
    op.drop_table("followup_cycles")
    op.drop_index(op.f("ix_disputes_invoice_id"), table_name="disputes")
    op.drop_table("disputes")
    op.drop_index("ix_activity_logs_invoice_id_created_at", table_name="activity_logs")
    op.drop_index(op.f("ix_activity_logs_created_at"), table_name="activity_logs")
    op.drop_table("activity_logs")
    op.drop_index("ix_invoices_status_next_action_at", table_name="invoices")
    op.drop_index(op.f("ix_invoices_customer_id"), table_name="invoices")
    op.drop_table("invoices")
    op.drop_index(op.f("ix_email_messages_message_id"), table_name="email_messages")
    op.drop_index(op.f("ix_email_messages_customer_id"), table_name="email_messages")
    op.drop_table("email_messages")
    op.drop_table("inbound_events")
    op.drop_index(op.f("ix_customers_contact_email"), table_name="customers")
    op.drop_table("customers")
