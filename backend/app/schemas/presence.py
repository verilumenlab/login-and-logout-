"""
Employee Presence Schemas: desktop login/logout + Wi-Fi events, history table, dashboard summary.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from datetime import datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from app.models.presence import PresenceAttendanceAction, PresenceEventType


def _coerce_aware_datetime(value: object) -> object:
    """Accept Windows boot-log stamps with >6 fractional digits."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text.endswith("Z"):
        body, _, frac = text[:-1].partition(".")
        if frac:
            frac = (frac + "000000")[:6]
            text = f"{body}.{frac}Z"
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return value


class PresenceEventIn(BaseModel):
    client_event_id: str = Field(min_length=1, max_length=100)
    event_type: PresenceEventType
    occurred_at: AwareDatetime
    ssid: str | None = Field(default=None, max_length=255)
    bssid: str | None = Field(default=None, max_length=64)
    device_id: str | None = Field(default=None, max_length=255)
    # Optional human note (e.g. auto-logout reason) stored on the attendance event.
    detail: str | None = Field(default=None, max_length=500)

    @field_validator("occurred_at", mode="before")
    @classmethod
    def normalize_occurred_at(cls, value: object) -> object:
        return _coerce_aware_datetime(value)


class PresenceSyncRequest(BaseModel):
    events: list[PresenceEventIn] = Field(min_length=1, max_length=200)


class PresenceEventResult(BaseModel):
    client_event_id: str
    status: Literal["RECORDED", "DUPLICATE", "REJECTED"]
    attendance_action: PresenceAttendanceAction = PresenceAttendanceAction.NONE
    detail: str | None = None


class PresenceSyncResponse(BaseModel):
    results: list[PresenceEventResult]
    is_logged_in: bool


class PresenceEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    event_type: str
    occurred_at: datetime
    ssid: str | None = None
    attendance_action: str
    # Optional label for break rows (e.g. "LUNCH · AUTO_IDLE · 45m").
    detail: str | None = None
    # Present on BREAK_START / BREAK_END so admins can keep/remove that break.
    break_id: uuid.UUID | None = None


class PresenceBreakOut(BaseModel):
    id: uuid.UUID
    break_type: str
    start_time: datetime
    end_time: datetime | None = None
    duration_minutes: int | None = None
    source: str
    reason: str | None = None
    is_paid: bool = False
    admin_kept: bool = False
    # Ended break the employee has not yet labelled Lunch or Meeting.
    needs_label: bool = False


class PresenceDay(BaseModel):
    work_date: date
    first_login: datetime | None = None
    last_logout: datetime | None = None
    is_logged_in: bool = False
    worked_minutes: int = 0
    break_count: int = 0
    total_break_minutes: int = 0
    # Break minutes taken off worked time (Lunch / away). Meetings are paid and count as work.
    unpaid_break_minutes: int = 0
    status: str | None = None
    first_wifi_connected_at: datetime | None = None
    wifi_networks: list[str] = Field(default_factory=list)
    events: list[PresenceEventOut] = Field(default_factory=list)
    breaks: list[PresenceBreakOut] = Field(default_factory=list)
    # Why hours stopped (office Wi-Fi leave, sleep, shutdown, etc.)
    logout_note: str | None = None
    logout_reason: str | None = None  # office_wifi | sleep | shutdown | eod_no_office_wifi | …


class PresenceHistoryResponse(BaseModel):
    start_date: date
    end_date: date
    days: list[PresenceDay]


class PresenceProfile(BaseModel):
    employee_id: uuid.UUID
    employee_code: str
    first_name: str
    last_name: str
    job_title: str | None = None
    department_name: str | None = None


TeamPresenceStatus = Literal["LOGGED_IN", "LOGGED_OUT", "ON_LEAVE", "NOT_LOGGED_IN"]


class TeamPresenceRow(BaseModel):
    employee_id: uuid.UUID
    employee_code: str
    full_name: str
    department_name: str | None = None
    status: TeamPresenceStatus
    first_login: datetime | None = None
    last_logout: datetime | None = None
    worked_minutes: int = 0
    first_wifi_connected_at: datetime | None = None
    wifi_networks: list[str] = Field(default_factory=list)
    last_signal_at: datetime | None = None
    leave_type_name: str | None = None
    # Last clock-out note (human-readable).
    logout_note: str | None = None
    logout_reason: str | None = None  # office_wifi | sleep | shutdown | eod_no_office_wifi | …
    break_count: int = 0
    total_break_minutes: int = 0
    # Break minutes taken off worked time (Lunch / away). Meetings are paid and count as work.
    unpaid_break_minutes: int = 0
    # Structured workday outcome from office policy.
    workday_status: str | None = None  # EARLY_LOGOUT | COMPLETED_9H | AUTO_LOGOUT | …
    confirmation_status: str | None = None  # CONFIRMED | NO_RESPONSE | EXTENSION_ENDED | EOD_IDLE | …
    completed_nine_hours: bool = False
    early_logout: bool = False
    auto_logout: bool = False


class TeamPresenceCounts(BaseModel):
    total: int = 0
    logged_in: int = 0
    logged_out: int = 0
    on_leave: int = 0
    not_logged_in: int = 0


class TeamPresenceResponse(BaseModel):
    work_date: date
    scope: Literal["ORGANIZATION", "TEAM"]
    counts: TeamPresenceCounts
    pending_leave_requests: int = 0
    rows: list[TeamPresenceRow]


class PresenceMonthSummary(BaseModel):
    month: str
    working_days: int
    present_days: int
    leave_days: float
    upcoming_leave_days: float
    absent_days: int
    total_worked_minutes: int
    average_daily_minutes: int
    today: PresenceDay


class AttendanceRepairRow(BaseModel):
    employee_id: str
    full_name: str | None = None
    work_date: str
    reason: str
    login_at: str | None = None
    logout_at: str
    worked_minutes: int = 0
    note: str | None = None


class AttendanceRepairResponse(BaseModel):
    status: str
    days_checked: int
    from_date: str
    to_date: str
    repaired_count: int
    repaired: list[AttendanceRepairRow] = Field(default_factory=list)


class AdminForceLogoutRequest(BaseModel):
    """
    Clock out open sessions.
    - If only_employee_ids is set: logout only those people (per-row Logout button).
    - Else: logout everyone still Active except keep codes/names (bulk).
    """

    only_employee_ids: list[uuid.UUID] = Field(default_factory=list)
    keep_employee_codes: list[str] = Field(default_factory=list)
    keep_name_substrings: list[str] = Field(default_factory=list)
    note: str | None = Field(
        default=None,
        max_length=500,
        description="Stored on the clock-out note / Login & Logout board",
    )


class AdminForceLogoutPerson(BaseModel):
    employee_code: str | None = None
    full_name: str | None = None
    work_date: str | None = None
    logout_at: str | None = None
    reason: str | None = None


class AdminForceLogoutResponse(BaseModel):
    status: str
    work_date: str
    logged_out_count: int
    kept_count: int
    skipped_count: int = 0
    logged_out: list[AdminForceLogoutPerson] = Field(default_factory=list)
    kept: list[AdminForceLogoutPerson] = Field(default_factory=list)
