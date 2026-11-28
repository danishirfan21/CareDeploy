"""voice call lifecycle: worker completion marker and a status index (additive)

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-28
"""

import sqlalchemy as sa

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "call_sessions", sa.Column("worker_completed_at", sa.DateTime(timezone=True), nullable=True)
    )
    # Existing finished rows were completed by the worker (or are historical): mark them so the
    # lifecycle sweep never second-guesses them.
    op.execute(
        "UPDATE call_sessions SET worker_completed_at = ended_at "
        "WHERE ended_by = 'worker' AND worker_completed_at IS NULL"
    )
    op.create_index("ix_call_sessions_status", "call_sessions", ["status"])


def downgrade() -> None:
    op.drop_index("ix_call_sessions_status", table_name="call_sessions")
    op.drop_column("call_sessions", "worker_completed_at")
