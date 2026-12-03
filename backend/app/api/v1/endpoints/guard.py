"""
WorkPulse guard API.

Desktop app (the signed-in employee): policy, heartbeat, report alerts, list own alerts, give a reason
(Meeting or Lunch).
Portal (managers / HR / admins): list and review alerts, overview of silent laptops.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.v1.endpoints.attendance import get_current_employee_profile
from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import require_role
from app.models.auth import User
from app.models.employee import EmployeeProfile
from app.models.guard import GuardAlert, GuardAlertKind, GuardDeviceStatus, GuardReviewStatus
from app.schemas.guard import (
    GuardAlertBatchIn,
    GuardAlertBatchOut,
    GuardAlertOut,
    GuardExcuseIn,
    GuardHeartbeatIn,
    GuardHeartbeatOut,
    GuardOverview,
    GuardPolicy,
    GuardReviewIn,
    GuardSilentDevice,
)
from app.services import guard_service
from app.services.attendance_engine import local_day_bounds, local_work_date

router = APIRouter()

REVIEWER_ROLES = ("Super Administrator", "Administrator", "HR Manager", "HR", "Manager", "Department Manager")
MAX_RANGE_DAYS = 93
# Old watchdog / app-restart prompts — no longer shown; auto-close leftovers.
OBSOLETE_EMPLOYEE_ALERT_KINDS = frozenset(
    {
        GuardAlertKind.GUARD_STOPPED.value,
        GuardAlertKind.APP_STOPPED.value,
        "GUARD_STOPPED",
        "APP_STOPPED",
    }
)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _out(alert: GuardAlert) -> GuardAlertOut:
    out = GuardAlertOut.model_validate(alert)
    emp = alert.employee
    if emp is not None:
        out.employee_name = f"{emp.first_name} {emp.last_name}".strip()
        out.employee_code = emp.employee_code
    return out


# ---------------------------------------------------------------- desktop app (employee)


@router.get("/policy", response_model=GuardPolicy)
async def get_policy(
    current_emp: Annotated[EmployeeProfile, Depends(get_current_employee_profile)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuardPolicy:
    return await guard_service.build_policy(db, current_emp)


@router.post("/heartbeat", response_model=GuardHeartbeatOut)
async def heartbeat(
    payload: GuardHeartbeatIn,
    current_emp: Annotated[EmployeeProfile, Depends(get_current_employee_profile)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuardHeartbeatOut:
    skew = await guard_service.record_heartbeat(db, current_emp, payload)
    await db.commit()
    return GuardHeartbeatOut(server_time=datetime.now(UTC), clock_skew_seconds=skew)


@router.post("/alerts", response_model=GuardAlertBatchOut)
async def report_alerts(
    payload: GuardAlertBatchIn,
    current_emp: Annotated[EmployeeProfile, Depends(get_current_employee_profile)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuardAlertBatchOut:
    now = datetime.now(UTC)
    inserted = 0
    for alert in payload.alerts:
        kind = alert.kind.value if hasattr(alert.kind, "value") else str(alert.kind)
        if kind in OBSOLETE_EMPLOYEE_ALERT_KINDS:
            continue  # watchdog/restart prompts retired — never store
        if _aware(alert.occurred_at) > now + timedelta(minutes=5):
            alert.occurred_at = now  # never trust a future timestamp from the laptop
        if await guard_service.record_alert(db, current_emp, alert) is not None:
            inserted += 1
    await db.commit()
    return GuardAlertBatchOut(received=len(payload.alerts), inserted=inserted)


@router.get("/alerts/mine", response_model=list[GuardAlertOut])
async def my_alerts(
    current_emp: Annotated[EmployeeProfile, Depends(get_current_employee_profile)],
    db: Annotated[AsyncSession, Depends(get_db)],
    days: int = Query(default=7, ge=1, le=31),
) -> list[GuardAlertOut]:
    rows = (
        await db.execute(
            select(GuardAlert)
            .where(
                GuardAlert.employee_id == current_emp.id,
                GuardAlert.occurred_at >= datetime.now(UTC) - timedelta(days=days),
            )
            .order_by(GuardAlert.occurred_at.desc())
            .limit(100)
        )
    ).scalars().all()
    # Close leftover "guard was stopped" prompts so the employee app stops asking Meeting/Lunch.
    now = datetime.now(UTC)
    changed = False
    out: list[GuardAlertOut] = []
    for r in rows:
        if (
            r.kind in OBSOLETE_EMPLOYEE_ALERT_KINDS
            and r.review_status == GuardReviewStatus.OPEN.value
        ):
            r.review_status = GuardReviewStatus.APPROVED.value
            r.excuse_reason = None
            r.excuse_note = "auto-closed: obsolete guard-stopped prompt"
            r.excused_at = now
            r.reviewed_at = now
            r.review_note = "Retired alert kind (no employee answer needed)"
            changed = True
            continue
        out.append(GuardAlertOut.model_validate(r))
    if changed:
        await db.commit()
    return out


@router.post("/alerts/{alert_id}/excuse", response_model=GuardAlertOut)
async def give_reason(
    alert_id: uuid.UUID,
    payload: GuardExcuseIn,
    current_emp: Annotated[EmployeeProfile, Depends(get_current_employee_profile)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuardAlertOut:
    alert = await db.get(GuardAlert, alert_id)
    if alert is None or alert.employee_id != current_emp.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Alert not found")
    if alert.review_status in (GuardReviewStatus.APPROVED.value, GuardReviewStatus.REJECTED.value):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This alert was already reviewed")
    alert.excuse_reason = payload.reason.value
    alert.excuse_note = (payload.note or "").strip() or None
    alert.excused_at = datetime.now(UTC)
    alert.review_status = GuardReviewStatus.EXCUSED.value
    await db.commit()
    await db.refresh(alert)
    return GuardAlertOut.model_validate(alert)


# ---------------------------------------------------------------- portal (managers / HR / admin)


@router.get("/alerts", response_model=list[GuardAlertOut])
async def list_alerts(
    current_user: Annotated[User, Depends(require_role(*REVIEWER_ROLES))],
    db: Annotated[AsyncSession, Depends(get_db)],
    start_date: date | None = None,
    end_date: date | None = None,
    employee_id: uuid.UUID | None = None,
    kind: str | None = None,
    review_status: str | None = None,
    limit: int = Query(default=500, ge=1, le=2000),
) -> list[GuardAlertOut]:
    end = end_date or local_work_date(datetime.now(UTC))
    start = start_date or end - timedelta(days=6)
    if start > end or (end - start).days > MAX_RANGE_DAYS:
        raise HTTPException(status_code=400, detail=f"Choose a date range of at most {MAX_RANGE_DAYS} days")
    window_start, _ = local_day_bounds(start)
    _, window_end = local_day_bounds(end)
    stmt = (
        select(GuardAlert)
        .options(selectinload(GuardAlert.employee))
        .where(
            GuardAlert.organization_id == current_user.organization_id,
            GuardAlert.occurred_at >= window_start,
            GuardAlert.occurred_at < window_end,
        )
        .order_by(GuardAlert.occurred_at.desc())
        .limit(limit)
    )
    if employee_id:
        stmt = stmt.where(GuardAlert.employee_id == employee_id)
    if kind:
        stmt = stmt.where(GuardAlert.kind == kind)
    if review_status:
        stmt = stmt.where(GuardAlert.review_status == review_status)
    return [_out(a) for a in (await db.execute(stmt)).scalars().all()]


@router.post("/alerts/{alert_id}/review", response_model=GuardAlertOut)
async def review_alert(
    alert_id: uuid.UUID,
    payload: GuardReviewIn,
    current_user: Annotated[User, Depends(require_role(*REVIEWER_ROLES))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuardAlertOut:
    alert = (
        await db.execute(
            select(GuardAlert).options(selectinload(GuardAlert.employee)).where(GuardAlert.id == alert_id)
        )
    ).scalars().first()
    if alert is None or alert.organization_id != current_user.organization_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Alert not found")
    if alert.employee is not None and alert.employee.user_id == current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You cannot review your own alert")
    alert.review_status = payload.decision
    alert.review_note = (payload.note or "").strip() or None
    alert.reviewed_by_user_id = current_user.id
    alert.reviewed_at = datetime.now(UTC)
    await db.commit()
    return _out(alert)


@router.get("/overview", response_model=GuardOverview)
async def overview(
    current_user: Annotated[User, Depends(require_role(*REVIEWER_ROLES))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GuardOverview:
    org_id = current_user.organization_id
    now = datetime.now(UTC)
    day_start, day_end = local_day_bounds(local_work_date(now))

    async def _count(*conds) -> int:
        stmt = select(func.count(GuardAlert.id)).where(GuardAlert.organization_id == org_id, *conds)
        return int(await db.scalar(stmt) or 0)

    open_alerts = await _count(GuardAlert.review_status == GuardReviewStatus.OPEN.value)
    awaiting = await _count(GuardAlert.review_status == GuardReviewStatus.EXCUSED.value)
    by_kind_rows = (
        await db.execute(
            select(GuardAlert.kind, func.count(GuardAlert.id))
            .where(
                GuardAlert.organization_id == org_id,
                GuardAlert.occurred_at >= day_start,
                GuardAlert.occurred_at < day_end,
            )
            .group_by(GuardAlert.kind)
        )
    ).all()

    silent_rows = (
        await db.execute(
            select(GuardDeviceStatus)
            .options(selectinload(GuardDeviceStatus.employee))
            .where(
                GuardDeviceStatus.organization_id == org_id,
                GuardDeviceStatus.work_logged_in.is_(True),
                GuardDeviceStatus.last_seen_at < now - timedelta(minutes=settings.GUARD_SILENT_MINUTES),
                GuardDeviceStatus.last_seen_at >= now - timedelta(hours=24),
            )
        )
    ).scalars().all()
    silent = []
    for row in silent_rows:
        seen = _aware(row.last_seen_at)
        emp = row.employee
        silent.append(
            GuardSilentDevice(
                employee_id=row.employee_id,
                employee_name=f"{emp.first_name} {emp.last_name}".strip() if emp else "",
                device_id=row.device_id,
                last_seen_at=seen,
                minutes_silent=int((now - seen).total_seconds() // 60),
            )
        )

    tracking_off = (
        await db.execute(
            select(EmployeeProfile).where(
                EmployeeProfile.organization_id == org_id, EmployeeProfile.track_breaks.is_(False)
            )
        )
    ).scalars().all()
    return GuardOverview(
        open_alerts=open_alerts,
        awaiting_review=awaiting,
        alerts_today_by_kind={k: int(c) for k, c in by_kind_rows},
        silent_devices=silent,
        break_tracking_off=[
            {"employee_id": str(e.id), "employee_name": f"{e.first_name} {e.last_name}".strip(), "code": e.employee_code}
            for e in tracking_off
        ],
    )
