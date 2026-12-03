"""Per-employee switch to turn break tracking off (employee_profiles.track_breaks)

Revision ID: 0018_employee_track_breaks
Revises: 0017_report_file_content
Create Date: 2026-12-03 12:00:00.000000
"""
import sqlalchemy as sa

from alembic import op

revision = "0018_employee_track_breaks"
down_revision = "0017_report_file_content"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "employee_profiles",
        sa.Column("track_breaks", sa.Boolean(), server_default=sa.true(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("employee_profiles", "track_breaks")
