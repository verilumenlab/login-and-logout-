"""
WorkPulse guard service: policy for the desktop app, laptop check-ins, alert intake,
manager emails, and the server-side "laptop went silent" check.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.models.attendance import AttendanceDay
from app.models.employee import EmployeeProfile, ManagerAssignment
from app.models.guard import (
    SERIOUS_GUARD_ALERTS,
    GuardAlert,
    GuardAlertKind,
    GuardDeviceStatus,
    GuardReviewStatus,
)
from app.schemas.guard import GuardAlertIn, GuardHeartbeatIn, GuardPolicy
from app.services.attendance_engine import employee_tracks_breaks, local_work_date

logger = logging.getLogger(__name__)

# Two laptops checking in while logged in to work within this window = MULTIPLE_DEVICES.
MULTI_DEVICE_WINDOW = timedelta(minutes=15)

ALERT_TITLES = {
    GuardAlertKind.NOT_IN_USE.value: "Laptop not in use",
    GuardAlertKind.NOT_ON_OFFICE_WIFI.value: "Not on office Wi-Fi",
    GuardAlertKind.APP_STOPPED.value: "WorkPulse was stopped",
    GuardAlertKind.GUARD_STOPPED.value: "WorkPulse guard was stopped",
    GuardAlertKind.DEVICE_SILENT.value: "Laptop stopped checking in",
    GuardAlertKind.FAKE_ACTIVITY.value: "Fake activity (mouse jiggler or script)",
    GuardAlertKind.REMOTE_CONTROL.value: "Remote-control software",
    GuardAlertKind.SCRIPT_TOOL.value: "Auto-clicker / anti-idle tool",
    GuardAlertKind.VIRTUAL_MACHINE.value: "Running in a virtual machine",
    GuardAlertKind.CLOCK_SKEW.value: "Laptop clock is wrong",
    GuardAlertKind.MULTIPLE_DEVICES.value: "Logged in on two laptops",
    GuardAlertKind.STARTUP_DISABLED.value: "Start with Windows was switched off",
}


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def _office_ssids(db: AsyncSession, organization_id: uuid.UUID) -> list[str]:
    from app.services.presence_service import _office_ssids as presence_office_ssids

    return sorted(await presence_office_ssids(db, organization_id))


async def _is_wfh_today(db: AsyncSession, employee_id: uuid.UUID) -> bool:
    today = local_work_date(datetime.now(UTC))
    day = (
        await db.execute(
            select(AttendanceDay).where(AttendanceDay.employee_id == employee_id, AttendanceDay.work_date == today)
        )
    ).scalars().first()
    return bool(day and day.is_wfh)


async def build_policy(db: AsyncSession, employee: EmployeeProfile) -> GuardPolicy:
    ssids = await _office_ssids(db, employee.organization_id)
    # No office networks configured, or a work-from-home day: do not demand office Wi-Fi.
    require_wifi = settings.GUARD_REQUIRE_OFFICE_WIFI and bool(ssids) and not await _is_wfh_today(db, employee.id)
    return GuardPolicy(
        idle_break_minutes=max(1, int(employee.idle_break_minutes or settings.GUARD_IDLE_BREAK_MINUTES)),
        checks_per_hour=max(1, settings.GUARD_CHECKS_PER_HOUR),
        not_in_use_minutes=max(1, settings.GUARD_NOT_IN_USE_MINUTES),
        require_office_wifi=require_wifi,
        office_ssids=ssids,
        force_volume=settings.GUARD_FORCE_VOLUME,
        heartbeat_seconds=max(60, settings.GUARD_HEARTBEAT_SECONDS),
        track_breaks=employee_tracks_breaks(employee),
        server_time=datetime.now(UTC),
    )


async def record_alert(
    db: AsyncSession,
    employee: EmployeeProfile,
    alert: GuardAlertIn,
    *,
    notify: bool = True,
) -> GuardAlert | None:
    """Store one alert (idempotent on client_event_id). Returns None for a duplicate."""
    existing = await db.scalar(
        select(GuardAlert.id).where(
            GuardAlert.employee_id == employee.id, GuardAlert.client_event_id == alert.client_event_id
        )
    )
    if existing:
        return None
    row = GuardAlert(
        organization_id=employee.organization_id,
        employee_id=employee.id,
        device_id=alert.device_id,
        kind=alert.kind.value,
        occurred_at=_aware(alert.occurred_at),
        detail=alert.detail,
        metadata_json=alert.metadata or {},
        client_event_id=alert.client_event_id,
        review_status=GuardReviewStatus.OPEN.value,
    )
    db.add(row)
    await db.flush()
    if notify and alert.kind in SERIOUS_GUARD_ALERTS and settings.GUARD_EMAIL_MANAGER:
        try:
            # enqueue_email commits; template errors are raised before it writes anything.
            row.manager_emailed = await _email_manager(db, employee, row)
        except Exception:  # email problems never block recording the alert
            logger.exception("guard alert email failed")
    return row


async def _email_manager(db: AsyncSession, employee: EmployeeProfile, alert: GuardAlert) -> bool:
    from app.services.email_service import EmailService

    link = (
        await db.execute(
            select(ManagerAssignment)
            .options(selectinload(ManagerAssignment.manager).selectinload(EmployeeProfile.user))
            .where(ManagerAssignment.employee_id == employee.id, ManagerAssignment.is_primary.is_(True))
        )
    ).scalars().first()
    manager = link.manager if link else None
    if manager is None or manager.user is None or not manager.user.email:
        return False
    when = local_work_date(alert.occurred_at)
    manager_name = f"{manager.first_name} {manager.last_name}".strip()
    await EmailService.enqueue_email(
        db=db,
        organization_id=employee.organization_id,
        template_key="guard_alert",
        recipient_email=manager.user.email,
        recipient_name=manager_name,
        context={
            "recipient_name": manager_name,
            "employee_name": f"{employee.first_name} {employee.last_name}".strip(),
            "employee_code": employee.employee_code,
            "alert_title": ALERT_TITLES.get(alert.kind, alert.kind),
            "alert_time": alert.occurred_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC"),
            "alert_details": alert.detail or "",
        },
        # At most one email per employee, kind and day.
        idempotency_key=f"guard:{employee.id}:{alert.kind}:{when.isoformat()}",
    )
    return True


async def record_heartbeat(db: AsyncSession, employee: EmployeeProfile, beat: GuardHeartbeatIn) -> int:
    """Upsert the laptop's check-in; raise clock / multi-device / VM / remote alerts. Returns skew seconds."""
    now = datetime.now(UTC)
    skew = int(round((_aware(beat.client_time) - now).total_seconds()))
    status = (
        await db.execute(
            select(GuardDeviceStatus).where(
                GuardDeviceStatus.employee_id == employee.id, GuardDeviceStatus.device_id == beat.device_id
            )
        )
    ).scalars().first()
    if status is None:
        status = GuardDeviceStatus(
            organization_id=employee.organization_id, employee_id=employee.id, device_id=beat.device_id
        )
        db.add(status)
    status.last_seen_at = now
    status.last_client_time = _aware(beat.client_time)
    status.clock_skew_seconds = skew
    status.work_logged_in = beat.work_logged_in
    status.app_version = beat.app_version
    status.is_virtual_machine = beat.is_virtual_machine
    status.remote_session = beat.remote_session
    await db.flush()

    hour = now.strftime("%Y%m%d%H")
    day = now.strftime("%Y%m%d")
    if abs(skew) > settings.GUARD_CLOCK_SKEW_SECONDS:
        await record_alert(
            db,
            employee,
            GuardAlertIn(
                client_event_id=f"srv:clock:{beat.device_id}:{day}",
                kind=GuardAlertKind.CLOCK_SKEW,
                occurred_at=now,
                device_id=beat.device_id,
                detail=f"Laptop clock is {abs(skew) // 60} min {abs(skew) % 60} s "
                f"{'ahead of' if skew > 0 else 'behind'} the server.",
                metadata={"skew_seconds": skew},
            ),
        )
    if beat.work_logged_in:
        others = (
            await db.execute(
                select(GuardDeviceStatus.device_id).where(
                    GuardDeviceStatus.employee_id == employee.id,
                    GuardDeviceStatus.device_id != beat.device_id,
                    GuardDeviceStatus.work_logged_in.is_(True),
                    GuardDeviceStatus.last_seen_at >= now - MULTI_DEVICE_WINDOW,
                )
            )
        ).scalars().all()
        if others:
            await record_alert(
                db,
                employee,
                GuardAlertIn(
                    client_event_id=f"srv:multi:{day}",
                    kind=GuardAlertKind.MULTIPLE_DEVICES,
                    occurred_at=now,
                    device_id=beat.device_id,
                    detail=f"Logged in to work on {len(others) + 1} laptops at the same time.",
                    metadata={"devices": [beat.device_id, *others]},
                ),
            )
        if beat.is_virtual_machine:
            await record_alert(
                db,
                employee,
                GuardAlertIn(
                    client_event_id=f"srv:vm:{beat.device_id}:{day}",
                    kind=GuardAlertKind.VIRTUAL_MACHINE,
                    occurred_at=now,
                    device_id=beat.device_id,
                    detail="WorkPulse is running inside a virtual machine.",
                ),
            )
        if beat.remote_session:
            await record_alert(
                db,
                employee,
                GuardAlertIn(
                    client_event_id=f"srv:rdp:{beat.device_id}:{hour}",
                    kind=GuardAlertKind.REMOTE_CONTROL,
                    occurred_at=now,
                    device_id=beat.device_id,
                    detail="The laptop is being used through a Remote Desktop session.",
                ),
            )
    return skew


async def detect_silent_devices(db: AsyncSession, now: datetime | None = None) -> int:
    """
    Laptops that said "logged in to work" but stopped checking in (app and guard killed,
    uninstalled, internet blocked). Raises DEVICE_SILENT once per laptop per hour.
    """
    from app.services import presence_service

    now = now or datetime.now(UTC)
    cutoff = now - timedelta(minutes=settings.GUARD_SILENT_MINUTES)
    rows = (
        await db.execute(
            select(GuardDeviceStatus)
            .options(selectinload(GuardDeviceStatus.employee))
            .where(
                GuardDeviceStatus.work_logged_in.is_(True),
                GuardDeviceStatus.last_seen_at < cutoff,
                # Ignore laptops silent for over a day (old rows, long leave).
                GuardDeviceStatus.last_seen_at >= now - timedelta(hours=24),
            )
        )
    ).scalars().all()
    raised = 0
    for status in rows:
        employee = status.employee
        if employee is None or not await presence_service.is_logged_in(db, employee.id):
            # Work session already ended (logout, shutdown, end of day): not suspicious.
            status.work_logged_in = False
            continue
        minutes = int((now - _aware(status.last_seen_at)).total_seconds() // 60)
        alert = await record_alert(
            db,
            employee,
            GuardAlertIn(
                client_event_id=f"srv:silent:{status.device_id}:{now.strftime('%Y%m%d%H')}",
                kind=GuardAlertKind.DEVICE_SILENT,
                occurred_at=now,
                device_id=status.device_id,
                detail=f"Logged in to work, but the laptop has not checked in for {minutes} minutes "
                "(WorkPulse closed, uninstalled, or its internet blocked).",
                metadata={"last_seen_at": _aware(status.last_seen_at).isoformat()},
            ),
        )
        if alert is not None:
            raised += 1
    await db.commit()
    return raised
