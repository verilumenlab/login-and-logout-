"""
Admin/HR can untick "Track breaks" on an employee: no break is recorded, shown, or deducted.
"""

# ruff: noqa: F811  (pytest fixture imported from another test module is used as an argument)

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from test_auth_phase3 import setup_auth_environment  # noqa: F401  (pytest fixture)

pytestmark = pytest.mark.asyncio


async def _login(client: AsyncClient, email: str, password: str, desktop: bool = False) -> dict[str, str]:
    body = {"email": email, "password": password}
    if desktop:
        body["client_type"] = "desktop"
    res = await client.post("/api/v1/auth/login", json=body)
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def test_unticked_employee_records_and_shows_no_breaks(client: AsyncClient, setup_auth_environment: dict):
    env = setup_auth_environment
    emp_id = env["emp1_profile"].id
    hr = await _login(client, env["hr_email"], "HrPass123!")
    emp = await _login(client, env["emp1_email"], "EmpPass123!", desktop=True)

    now = datetime.now(UTC)
    res = await client.post(
        "/api/v1/attendance/clock-in", headers=emp, json={"occurred_at": (now - timedelta(hours=2)).isoformat()}
    )
    assert res.status_code == 201, res.text
    # A break recorded while tracking is still on.
    res = await client.post(
        "/api/v1/attendance/sync-offline",
        headers=emp,
        json={
            "events": [
                {
                    "client_event_id": "brk-on-1",
                    "action": "BREAK_START",
                    "occurred_at": (now - timedelta(minutes=90)).isoformat(),
                    "source": "AUTO_IDLE",
                },
                {
                    "client_event_id": "brk-on-1-end",
                    "action": "BREAK_END",
                    "occurred_at": (now - timedelta(minutes=30)).isoformat(),
                },
            ]
        },
    )
    assert res.status_code == 200, res.text
    status = (await client.get("/api/v1/attendance/status", headers=emp)).json()
    assert status["break_tracking_enabled"] is True
    assert status["total_break_minutes"] == 60

    # HR unticks "Track breaks".
    res = await client.put(f"/api/v1/employees/{emp_id}", headers=hr, json={"track_breaks": False})
    assert res.status_code == 200, res.text
    assert res.json()["track_breaks"] is False

    status = (await client.get("/api/v1/attendance/status", headers=emp)).json()
    assert status["break_tracking_enabled"] is False
    assert status["total_break_minutes"] == 0
    assert status["total_work_minutes"] >= 119  # the earlier break is no longer deducted

    # Every way in is closed: manual start and the desktop's background sync.
    res = await client.post("/api/v1/attendance/break/start", headers=emp, json={"break_type": "PERSONAL"})
    assert res.status_code == 403, res.text
    res = await client.post(
        "/api/v1/attendance/sync-offline",
        headers=emp,
        json={
            "events": [
                {
                    "client_event_id": "brk-off-1",
                    "action": "BREAK_START",
                    "occurred_at": (now - timedelta(minutes=5)).isoformat(),
                    "source": "AUTO_LOCK",
                }
            ]
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()["inserted_count"] == 0
    status = (await client.get("/api/v1/attendance/status", headers=emp)).json()
    assert status["mode"] != "ON_BREAK"

    # Nothing shown in the portal views either.
    today = status["work_date"]
    breaks = await client.get(f"/api/v1/attendance/employee/{emp_id}/breaks?work_date={today}", headers=hr)
    assert breaks.status_code == 200 and breaks.json() == []
    history = await client.get(f"/api/v1/attendance/employee/{emp_id}", headers=hr)
    assert history.status_code == 200
    assert all(day["breaks"] == [] and day["total_break_minutes"] == 0 for day in history.json())

    # Ticking it back on restores normal tracking.
    res = await client.put(f"/api/v1/employees/{emp_id}", headers=hr, json={"track_breaks": True})
    assert res.status_code == 200 and res.json()["track_breaks"] is True


async def test_employee_cannot_change_own_break_tracking(client: AsyncClient, setup_auth_environment: dict):
    env = setup_auth_environment
    emp = await _login(client, env["emp1_email"], "EmpPass123!", desktop=True)
    res = await client.put(f"/api/v1/employees/{env['emp1_profile'].id}", headers=emp, json={"track_breaks": False})
    assert res.status_code == 403
