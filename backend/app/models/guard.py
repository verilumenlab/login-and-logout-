"""
WorkPulse guard: alerts raised by the desktop app or the server when an employee who is logged in
to work is not really working (laptop unused, off office Wi-Fi, app stopped, fake activity, ...),
and the last check-in of each laptop.
"""

from __future__ import annotations

import enum
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import JSONBType, TenantMixin, TimestampMixin, UUIDMixin

if TYPE_CHECKING:
    from app.models.employee import EmployeeProfile


class GuardAlertKind(str, enum.Enum):
    NOT_IN_USE = "NOT_IN_USE"  # random check: no keyboard/mouse use for a while
    NOT_ON_OFFICE_WIFI = "NOT_ON_OFFICE_WIFI"  # random check: not on a trusted office network
    APP_STOPPED = "APP_STOPPED"  # WorkPulse was closed or killed while logged in to work
    GUARD_STOPPED = "GUARD_STOPPED"  # the background guard process was killed
    DEVICE_SILENT = "DEVICE_SILENT"  # server: logged-in laptop stopped checking in
    FAKE_ACTIVITY = "FAKE_ACTIVITY"  # input at machine-regular intervals (mouse jiggler / script)
    REMOTE_CONTROL = "REMOTE_CONTROL"  # remote-control app running or remote session
    SCRIPT_TOOL = "SCRIPT_TOOL"  # auto-clicker / key-press / anti-idle tool running
    VIRTUAL_MACHINE = "VIRTUAL_MACHINE"  # WorkPulse running inside a virtual machine
    CLOCK_SKEW = "CLOCK_SKEW"  # laptop clock differs from server time
    MULTIPLE_DEVICES = "MULTIPLE_DEVICES"  # logged in to work on two laptops at once
    STARTUP_DISABLED = "STARTUP_DISABLED"  # start-with-Windows was switched off


# Serious kinds are emailed to the employee's manager; the rest only appear in the portal.
SERIOUS_GUARD_ALERTS = {
    GuardAlertKind.APP_STOPPED,
    GuardAlertKind.GUARD_STOPPED,
    GuardAlertKind.DEVICE_SILENT,
    GuardAlertKind.FAKE_ACTIVITY,
    GuardAlertKind.REMOTE_CONTROL,
    GuardAlertKind.SCRIPT_TOOL,
    GuardAlertKind.VIRTUAL_MACHINE,
    GuardAlertKind.CLOCK_SKEW,
    GuardAlertKind.MULTIPLE_DEVICES,
}


class GuardExcuseReason(str, enum.Enum):
    """The only two reasons an employee can give for being away: a meeting or lunch."""

    IN_MEETING = "IN_MEETING"
    LUNCH = "LUNCH"


class GuardReviewStatus(str, enum.Enum):
    OPEN = "OPEN"  # no reason given yet
    EXCUSED = "EXCUSED"  # employee gave a reason, waiting for manager
    APPROVED = "APPROVED"  # manager accepted the reason / dismissed the alert
    REJECTED = "REJECTED"  # manager confirmed it as a violation


class GuardAlert(Base, UUIDMixin, TenantMixin, TimestampMixin):
    __tablename__ = "guard_alerts"
    __table_args__ = (UniqueConstraint("employee_id", "client_event_id", name="uq_guard_alert_client_event"),)

    employee_id: Mapped[uuid.UUID] = mapped_column(
        sa.UUID(as_uuid=True), ForeignKey("employee_profiles.id", ondelete="CASCADE"), index=True, nullable=False
    )
    device_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    kind: Mapped[str] = mapped_column(String(40), index=True, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSONBType, default=dict, nullable=True)
    client_event_id: Mapped[str] = mapped_column(String(200), nullable=False)
    review_status: Mapped[str] = mapped_column(
        String(20), default=GuardReviewStatus.OPEN.value, index=True, nullable=False
    )
    excuse_reason: Mapped[str | None] = mapped_column(String(30), nullable=True)
    excuse_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    excused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    manager_emailed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    employee: Mapped[EmployeeProfile] = relationship("EmployeeProfile")


class GuardDeviceStatus(Base, UUIDMixin, TenantMixin):
    """Last check-in of one employee's laptop (one row per employee + device, updated in place)."""

    __tablename__ = "guard_device_status"
    __table_args__ = (UniqueConstraint("employee_id", "device_id", name="uq_guard_device_employee"),)

    employee_id: Mapped[uuid.UUID] = mapped_column(
        sa.UUID(as_uuid=True), ForeignKey("employee_profiles.id", ondelete="CASCADE"), index=True, nullable=False
    )
    device_id: Mapped[str] = mapped_column(String(255), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True, nullable=False
    )
    last_client_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    clock_skew_seconds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    work_logged_in: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    app_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    is_virtual_machine: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    remote_session: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Set by admin "call laptop"; cleared when the desktop app consumes it and plays the sound.
    pending_ring_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    employee: Mapped[EmployeeProfile] = relationship("EmployeeProfile")
