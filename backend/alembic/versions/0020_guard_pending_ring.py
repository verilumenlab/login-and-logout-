"""Admin-triggered laptop ring flag on guard_device_status.pending_ring_at

Revision ID: 0020_guard_pending_ring
Revises: 0019_guard_alerts
Create Date: 2026-12-03 15:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "0020_guard_pending_ring"
down_revision = "0019_guard_alerts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "guard_device_status",
        sa.Column("pending_ring_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("guard_device_status", "pending_ring_at")
