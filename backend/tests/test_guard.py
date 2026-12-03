"""
WorkPulse guard: policy, heartbeats (clock / multi-device / VM), alerts with reasons and manager review,
and the server-side check for logged-in laptops that went silent.
"""

# ruff: noqa: F811  (pytest fixture imported from another test module is used as an argument)

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_auth_phase3 import setup_auth_environment  # noqa: F401  (pytest fixture)

from app.models.guard import GuardAlert, GuardDeviceStatus
from app.models.notification import EmailOutbox
from app.services import guard_service

pytestmark = pytest.mark.asyncio


async def _login(client: AsyncClient, email: str, password: str, desktop: bool = False) -> dict[str, str]:
    body = {"email": email, "password": password}
    if desktop:
        body["client_type"] = "desktop"
    res = await client.post("/api/v1/auth/login", json=body)
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def test_policy_uses_employee_idle_minutes(client: AsyncClient, setup_auth_environment: dict):
    env = setup_auth_environment
    emp = await _login(client, env["emp1_email"], "EmpPass123!", desktop=True)
    hr = await _login(client, env["hr_email"], "HrPass123!")

    policy = (await client.get("/api/v1/guard/policy", headers=emp)).json()
    assert policy["idle_break_minutes"] == 10
    assert policy["checks_per_hour"] >= 1
    assert policy["require_office_wifi"] is False  # no office networks configured in this org

    res = await client.put(f"/api/v1/employees/{env['emp1_profile'].id}", headers=hr, json={"idle_break_minutes": 5})
    assert res.status_code == 200 and res.json()["idle_break_minutes"] == 5
    assert (await client.get("/api/v1/guard/policy", headers=emp)).json()["idle_break_minutes"] == 5


async def test_heartbeat_flags_clock_skew_second_laptop_and_vm(
    client: AsyncClient, db_session: AsyncSession, setup_auth_environment: dict
):
    env = setup_auth_environment
    emp = await _login(client, env["emp1_email"], "EmpPass123!", desktop=True)
    now = datetime.now(UTC)
    res = await client.post(
        "/api/v1/guard/heartbeat",
        headers=emp,
        json={"device_id": "laptop-A", "client_time": (now + timedelta(minutes=30)).isoformat(), "work_logged_in": True},
    )
    assert res.status_code == 200 and res.json()["clock_skew_seconds"] > 1700
    res = await client.post(
        "/api/v1/guard/heartbeat",
        headers=emp,
        json={"device_id": "laptop-B", "client_time": now.isoformat(), "work_logged_in": True, "is_virtual_machine": True},
    )
    assert res.status_code == 200
    kinds = set(
        (
            await db_session.execute(
                select(GuardAlert.kind).where(GuardAlert.employee_id == env["emp1_profile"].id)
            )
        ).scalars()
    )
    assert {"CLOCK_SKEW", "MULTIPLE_DEVICES", "VIRTUAL_MACHINE"} <= kinds
    # Serious alerts are emailed to the primary manager, once per kind per day.
    mails = (
        await db_session.execute(select(EmailOutbox).where(EmailOutbox.idempotency_key.like("guard:%")))
    ).scalars().all()
    assert mails and all(m.recipient_email == env["mgr_email"] for m in mails)


async def test_alert_reason_and_manager_review(client: AsyncClient, setup_auth_environment: dict):
    env = setup_auth_environment
    emp = await _login(client, env["emp1_email"], "EmpPass123!", desktop=True)
    mgr = await _login(client, env["mgr_email"], "ManagerPass123!")
    alert = {
        "client_event_id": "chk:1",
        "kind": "NOT_IN_USE",
        "occurred_at": datetime.now(UTC).isoformat(),
        "device_id": "laptop-A",
        "detail": "No keyboard or mouse use for 14 minutes",
    }
    res = await client.post("/api/v1/guard/alerts", headers=emp, json={"alerts": [alert, alert]})
    assert res.status_code == 200 and res.json() == {"received": 2, "inserted": 1}

    mine = (await client.get("/api/v1/guard/alerts/mine", headers=emp)).json()
    assert len(mine) == 1 and mine[0]["review_status"] == "OPEN"
    alert_id = mine[0]["id"]
    # Only Meeting or Lunch can be given as the reason.
    for reason in ("ON_CALL", "OTHER", "PAPER_WORK"):
        res = await client.post(f"/api/v1/guard/alerts/{alert_id}/excuse", headers=emp, json={"reason": reason})
        assert res.status_code == 422, reason
    res = await client.post(
        f"/api/v1/guard/alerts/{alert_id}/excuse", headers=emp, json={"reason": "IN_MEETING", "note": "Sprint review"}
    )
    assert res.status_code == 200 and res.json()["review_status"] == "EXCUSED"

    # Employees cannot see the team list; managers can and decide.
    assert (await client.get("/api/v1/guard/alerts", headers=emp)).status_code == 403
    listed = (await client.get("/api/v1/guard/alerts", headers=mgr)).json()
    assert any(a["id"] == alert_id and a["employee_name"] for a in listed)
    res = await client.post(f"/api/v1/guard/alerts/{alert_id}/review", headers=mgr, json={"decision": "APPROVED"})
    assert res.status_code == 200 and res.json()["review_status"] == "APPROVED"
    res = await client.post(f"/api/v1/guard/alerts/{alert_id}/excuse", headers=emp, json={"reason": "LUNCH"})
    assert res.status_code == 400  # already reviewed

    overview = (await client.get("/api/v1/guard/overview", headers=mgr)).json()
    assert overview["alerts_today_by_kind"].get("NOT_IN_USE") == 1


async def test_silent_logged_in_laptop_raises_alert(
    client: AsyncClient, db_session: AsyncSession, setup_auth_environment: dict, monkeypatch
):
    env = setup_auth_environment
    emp = await _login(client, env["emp1_email"], "EmpPass123!", desktop=True)
    now = datetime.now(UTC)
    await client.post(
        "/api/v1/guard/heartbeat",
        headers=emp,
        json={"device_id": "laptop-A", "client_time": now.isoformat(), "work_logged_in": True},
    )
    status = (
        await db_session.execute(select(GuardDeviceStatus).where(GuardDeviceStatus.device_id == "laptop-A"))
    ).scalars().first()
    status.last_seen_at = now - timedelta(minutes=45)
    await db_session.commit()

    async def still_logged_in(_db, _employee_id):
        return True

    monkeypatch.setattr("app.services.presence_service.is_logged_in", still_logged_in)
    assert await guard_service.detect_silent_devices(db_session, now=now) == 1
    assert await guard_service.detect_silent_devices(db_session, now=now) == 0  # once per hour

    async def logged_out(_db, _employee_id):
        return False

    monkeypatch.setattr("app.services.presence_service.is_logged_in", logged_out)
    assert await guard_service.detect_silent_devices(db_session, now=now + timedelta(hours=1)) == 0


async def test_employee_breaks_are_only_lunch_or_meeting(client: AsyncClient, setup_auth_environment: dict):
    env = setup_auth_environment
    emp = await _login(client, env["emp1_email"], "EmpPass123!", desktop=True)
    now = datetime.now(UTC)
    res = await client.post(
        "/api/v1/attendance/clock-in", headers=emp, json={"occurred_at": (now - timedelta(hours=3)).isoformat()}
    )
    assert res.status_code == 201, res.text
    # Manual break: only Lunch or Meeting.
    res = await client.post("/api/v1/attendance/break/start", headers=emp, json={"break_type": "COFFEE"})
    assert res.status_code == 400
    # An automatic (idle) break, then the employee labels it.
    res = await client.post(
        "/api/v1/attendance/sync-offline",
        headers=emp,
        json={
            "events": [
                {"client_event_id": "idle-1", "action": "BREAK_START", "source": "AUTO_IDLE",
                 "occurred_at": (now - timedelta(minutes=120)).isoformat()},
                {"client_event_id": "idle-1-end", "action": "BREAK_END",
                 "occurred_at": (now - timedelta(minutes=60)).isoformat()},
            ]
        },
    )
    assert res.status_code == 200, res.text
    today = (await client.get("/api/v1/attendance/status", headers=emp)).json()
    assert today["total_break_minutes"] == 60
    hours_before = today["total_work_minutes"]
    day = today["work_date"]
    breaks = await client.get(f"/api/v1/attendance/employee/{env['emp1_profile'].id}/breaks?work_date={day}", headers=emp)
    break_id = breaks.json()[0]["id"]

    assert (
        await client.post(f"/api/v1/attendance/breaks/{break_id}/label", headers=emp, json={"break_type": "COFFEE"})
    ).status_code == 422
    res = await client.post(f"/api/v1/attendance/breaks/{break_id}/label", headers=emp, json={"break_type": "MEETING"})
    assert res.status_code == 200 and res.json()["break_type"] == "MEETING"
    after = (await client.get("/api/v1/attendance/status", headers=emp)).json()
    assert after["total_work_minutes"] == hours_before + 60  # a meeting counts as work

    res = await client.post(f"/api/v1/attendance/breaks/{break_id}/label", headers=emp, json={"break_type": "LUNCH"})
    assert res.status_code == 200 and res.json()["break_type"] == "LUNCH"
    final = (await client.get("/api/v1/attendance/status", headers=emp)).json()
    assert final["total_work_minutes"] == hours_before  # lunch is taken off again

    # Someone else's break cannot be labelled.
    other = await _login(client, env["emp2_email"], "EmpPass123!", desktop=True)
    res = await client.post(f"/api/v1/attendance/breaks/{break_id}/label", headers=other, json={"break_type": "LUNCH"})
    assert res.status_code == 404
