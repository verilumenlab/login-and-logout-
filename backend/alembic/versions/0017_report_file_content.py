"""Store generated report workbooks in the database (report_files.content)

The hosting disk is wiped on every restart/deploy, so files saved under storage/reports were lost.

Revision ID: 0017_report_file_content
Revises: 0016_user_tokens_invalid_before
Create Date: 2026-12-01 12:00:00.000000
"""
import sqlalchemy as sa

from alembic import op

revision = "0017_report_file_content"
down_revision = "0016_user_tokens_invalid_before"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("report_files", sa.Column("content", sa.LargeBinary(), nullable=True))


def downgrade() -> None:
    op.drop_column("report_files", "content")
