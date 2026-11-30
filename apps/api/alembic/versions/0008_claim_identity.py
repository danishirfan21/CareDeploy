"""worker claim identity: lets a retried claim from the same job succeed (additive)

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-30
"""

import sqlalchemy as sa

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("call_sessions", sa.Column("worker_job_id", sa.String(80), nullable=True))


def downgrade() -> None:
    op.drop_column("call_sessions", "worker_job_id")
