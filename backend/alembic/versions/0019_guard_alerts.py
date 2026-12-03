"""WorkPulse guard: alerts, laptop check-ins, per-employee idle break minutes

Revision ID: 0019_guard_alerts
Revises: 0018_employee_track_breaks
Create Date: 2026-12-03 15:00:00.000000
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

jsonb_type = postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite")

revision = "0019_guard_alerts"
down_revision = "0018_employee_track_breaks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("employee_profiles", sa.Column("idle_break_minutes", sa.Integer(), nullable=True))

    op.create_table(
        "guard_alerts",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id", sa.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "employee_id", sa.UUID(as_uuid=True), sa.ForeignKey("employee_profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("device_id", sa.String(255), nullable=True),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("metadata_json", jsonb_type, nullable=True),
        sa.Column("client_event_id", sa.String(200), nullable=False),
        sa.Column("review_status", sa.String(20), nullable=False, server_default="OPEN"),
        sa.Column("excuse_reason", sa.String(30), nullable=True),
        sa.Column("excuse_note", sa.Text(), nullable=True),
        sa.Column("excused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reviewed_by_user_id", sa.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("manager_emailed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("employee_id", "client_event_id", name="uq_guard_alert_client_event"),
    )
    for col in ("organization_id", "employee_id", "kind", "occurred_at", "review_status"):
        op.create_index(f"ix_guard_alerts_{col}", "guard_alerts", [col])

    op.create_table(
        "guard_device_status",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id", sa.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "employee_id", sa.UUID(as_uuid=True), sa.ForeignKey("employee_profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("device_id", sa.String(255), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_client_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("clock_skew_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("work_logged_in", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("app_version", sa.String(50), nullable=True),
        sa.Column("is_virtual_machine", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("remote_session", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.UniqueConstraint("employee_id", "device_id", name="uq_guard_device_employee"),
    )
    for col in ("organization_id", "employee_id", "last_seen_at"):
        op.create_index(f"ix_guard_device_status_{col}", "guard_device_status", [col])


def downgrade() -> None:
    op.drop_table("guard_device_status")
    op.drop_table("guard_alerts")
    op.drop_column("employee_profiles", "idle_break_minutes")
