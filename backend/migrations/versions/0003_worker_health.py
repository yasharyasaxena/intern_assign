"""Store the worker heartbeat and most recent cycle result."""

import sqlalchemy as sa
from alembic import op

revision = "0003_worker_health"
down_revision = "0002_workflows"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "worker_health",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_cycle_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_worker_health")),
    )


def downgrade() -> None:
    op.drop_table("worker_health")
