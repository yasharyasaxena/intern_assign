"""Persist reply worker claims and validated analysis context."""

import sqlalchemy as sa
from alembic import op

revision = "0004_reply_worker"
down_revision = "0003_worker_health"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("inbound_events", sa.Column("stage", sa.String(16), nullable=False,
                                             server_default="RECEIVED"))
    op.add_column("inbound_events", sa.Column("stage_attempts", sa.Integer(), nullable=False,
                                             server_default="0"))
    op.add_column("inbound_events", sa.Column("claim_token", sa.String(32)))
    op.add_column("inbound_events", sa.Column("lease_expires_at", sa.DateTime(timezone=True)))
    op.add_column("inbound_events", sa.Column("verified_customer_id", sa.Integer()))
    op.create_foreign_key(op.f("fk_inbound_events_verified_customer_id_customers"),
                          "inbound_events", "customers", ["verified_customer_id"], ["id"])
    op.add_column("reply_analyses", sa.Column("input_fingerprint", sa.String(64)))
    op.execute("""
        UPDATE inbound_events SET stage = CASE
            WHEN processed_at IS NOT NULL THEN 'APPLIED'
            WHEN attempts >= 5 THEN 'FAILED'
            ELSE 'RECEIVED' END,
            stage_attempts = attempts
    """)
    op.execute("""
        UPDATE inbound_events AS event SET verified_customer_id = message.customer_id
        FROM email_messages AS message
        WHERE message.inbound_event_id = event.id AND event.payload ? '_verified_match'
    """)
    op.create_index("ix_inbound_events_pending", "inbound_events",
                    ["available_at", "received_at", "id"],
                    postgresql_where=sa.text("processed_at IS NULL AND stage <> 'FAILED'"))
    op.create_index("ix_inbound_events_lease_expires_at", "inbound_events", ["lease_expires_at"],
                    postgresql_where=sa.text("claim_token IS NOT NULL"))
    op.create_index("ix_inbound_events_customer_order", "inbound_events",
                    ["verified_customer_id", "received_at", "id"],
                    postgresql_where=sa.text("processed_at IS NULL AND verified_customer_id IS NOT NULL"))


def downgrade() -> None:
    op.drop_index("ix_inbound_events_customer_order", table_name="inbound_events")
    op.drop_index("ix_inbound_events_lease_expires_at", table_name="inbound_events")
    op.drop_index("ix_inbound_events_pending", table_name="inbound_events")
    op.drop_constraint(op.f("fk_inbound_events_verified_customer_id_customers"),
                       "inbound_events", type_="foreignkey")
    for column in ("verified_customer_id", "lease_expires_at", "claim_token", "stage_attempts", "stage"):
        op.drop_column("inbound_events", column)
    op.drop_column("reply_analyses", "input_fingerprint")
