"""Schemas for the WorkPulse guard (desktop anti-idle checks and alerts)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.guard import GuardAlertKind, GuardExcuseReason


class GuardPolicy(BaseModel):
    """Settings the desktop app applies for the signed-in employee."""

    idle_break_minutes: int
    checks_per_hour: int
    not_in_use_minutes: int
    require_office_wifi: bool
    office_ssids: list[str]
    force_volume: bool
    heartbeat_seconds: int
    track_breaks: bool
    server_time: datetime


class GuardHeartbeatIn(BaseModel):
    device_id: str = Field(min_length=1, max_length=255)
    client_time: datetime
    work_logged_in: bool = False
    app_version: str | None = Field(default=None, max_length=50)
    is_virtual_machine: bool = False
    remote_session: bool = False


class GuardHeartbeatOut(BaseModel):
    server_time: datetime
    clock_skew_seconds: int


class GuardAlertIn(BaseModel):
    client_event_id: str = Field(min_length=1, max_length=200)
    kind: GuardAlertKind
    occurred_at: datetime
    device_id: str | None = Field(default=None, max_length=255)
    detail: str | None = Field(default=None, max_length=2000)
    metadata: dict[str, Any] | None = None


class GuardAlertBatchIn(BaseModel):
    alerts: list[GuardAlertIn] = Field(max_length=200)


class GuardAlertBatchOut(BaseModel):
    received: int
    inserted: int


class GuardExcuseIn(BaseModel):
    """Only Meeting or Lunch can be given as the reason."""

    reason: GuardExcuseReason
    note: str | None = Field(default=None, max_length=1000)


class GuardReviewIn(BaseModel):
    decision: Literal["APPROVED", "REJECTED"]
    note: str | None = Field(default=None, max_length=1000)


class GuardAlertOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    employee_id: uuid.UUID
    employee_name: str | None = None
    employee_code: str | None = None
    device_id: str | None = None
    kind: str
    occurred_at: datetime
    detail: str | None = None
    review_status: str
    excuse_reason: str | None = None
    excuse_note: str | None = None
    excused_at: datetime | None = None
    reviewed_at: datetime | None = None
    review_note: str | None = None
    manager_emailed: bool = False


class GuardSilentDevice(BaseModel):
    employee_id: uuid.UUID
    employee_name: str
    device_id: str
    last_seen_at: datetime
    minutes_silent: int


class GuardOverview(BaseModel):
    open_alerts: int
    awaiting_review: int
    alerts_today_by_kind: dict[str, int]
    silent_devices: list[GuardSilentDevice]
    break_tracking_off: list[dict[str, Any]]
