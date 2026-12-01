"""Add users.tokens_invalid_before so password changes and deactivation end live access tokens

Revision ID: 0016_user_tokens_invalid_before
Revises: 0015_report_type_varchar
Create Date: 2026-12-01 10:00:00.000000
"""
import sqlalchemy as sa

from alembic import op

revision = "0016_user_tokens_invalid_before"
down_revision = "0015_report_type_varchar"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("tokens_invalid_before", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "tokens_invalid_before")
