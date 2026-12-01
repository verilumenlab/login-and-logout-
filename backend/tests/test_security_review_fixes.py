"""
Regression tests for the December 2026 security review fixes.
"""

# ruff: noqa: F811  (pytest fixture imported from another test module is used as an argument)

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_auth_phase3 import setup_auth_environment  # noqa: F401, F811  (pytest fixture)

from app.core.config import settings
from app.core.security import get_password_hash
from app.models.auth import Role, User
from app.models.employee import EmployeeProfile
from app.models.leave import LeaveRequest, LeaveStatus

pytestmark = pytest.mark.asyncio


async def _login(client: AsyncClient, email: str, password: str, desktop: bool = False) -> dict[str, str]:
    body = {"email": email, "password": password}
    if desktop:
        body["client_type"] = "desktop"
    res = await client.post("/api/v1/auth/login", json=body)
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def _add_org_admin(db: AsyncSession, env: dict) -> tuple[User, EmployeeProfile]:
    """A regular (non-superuser) Administrator with an employee profile."""
    role = (await db.execute(select(Role).where(Role.name == "Administrator"))).scalars().first()
    suffix = uuid.uuid4().hex[:8]
    user = User(
        organization_id=env["org"].id,
        email=f"orgadmin_{suffix}@titan.com",
        hashed_password=get_password_hash("OrgAdminPass123!"),
        role_id=role.id,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    profile = EmployeeProfile(
        organization_id=env["org"].id,
        user_id=user.id,
        employee_code=f"E-AD-{suffix}"[:20],
        first_name="Ada",
        last_name="Admin",
        hire_date=date(2024, 1, 1),
    )
    db.add(profile)
    await db.commit()
    return user, profile


async def test_ci_release_endpoints_reject_placeholder_token(client: AsyncClient, monkeypatch):
    placeholder = "change-me-release-ci-token-min-32-chars"
    monkeypatch.setattr(settings, "RELEASE_CI_TOKEN", placeholder)
    res = await client.post(
        f"/api/v1/releases/{uuid.uuid4()}/ci-publish",
        headers={"Authorization": f"Bearer {placeholder}"},
    )
    assert res.status_code == 503


def test_production_refuses_default_secret_key(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "SECRET_KEY", "default-insecure-secret-key-change-me-in-production-min-32-chars")
    with pytest.raises(RuntimeError):
        settings.assert_production_secrets()
    monkeypatch.setattr(settings, "SECRET_KEY", "x" * 64)
    settings.assert_production_secrets()


async def test_hr_cannot_repoint_or_deactivate_an_administrator(
    client: AsyncClient, db_session: AsyncSession, setup_auth_environment: dict
):
    env = setup_auth_environment
    admin_user, admin_profile = await _add_org_admin(db_session, env)
    hr_headers = await _login(client, env["hr_email"], "HrPass123!")
    mgr_headers = await _login(client, env["mgr_email"], "ManagerPass123!")

    for headers in (hr_headers, mgr_headers):
        res = await client.put(
            f"/api/v1/employees/{admin_profile.id}", headers=headers, json={"email": "attacker@example.com"}
        )
        assert res.status_code == 403, res.text
        res = await client.post(f"/api/v1/employees/{admin_profile.id}/status?is_active=false", headers=headers)
        assert res.status_code == 403, res.text
        res = await client.post(f"/api/v1/auth/users/{admin_user.id}/status", headers=headers, json={"is_active": False})
        assert res.status_code == 403, res.text

    # HR can still manage ordinary employees.
    res = await client.put(
        f"/api/v1/employees/{env['emp1_profile'].id}", headers=hr_headers, json={"email": "edward.new@titan.com"}
    )
    assert res.status_code == 200, res.text


async def test_password_change_ends_old_access_tokens_and_returns_new_ones(
    client: AsyncClient, setup_auth_environment: dict
):
    env = setup_auth_environment
    old_headers = await _login(client, env["hr_email"], "HrPass123!")
    other_device = await _login(client, env["hr_email"], "HrPass123!")

    res = await client.post(
        "/api/v1/auth/change-password",
        headers=old_headers,
        json={"current_password": "HrPass123!", "new_password": "HrNewPass456!"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["access_token"] and body["refresh_token"]

    assert (await client.get("/api/v1/auth/me", headers=old_headers)).status_code == 401
    assert (await client.get("/api/v1/auth/me", headers=other_device)).status_code == 401
    new_headers = {"Authorization": f"Bearer {body['access_token']}"}
    assert (await client.get("/api/v1/auth/me", headers=new_headers)).status_code == 200


async def test_clock_in_rejects_out_of_window_timestamps(client: AsyncClient, setup_auth_environment: dict):
    env = setup_auth_environment
    headers = await _login(client, env["emp1_email"], "EmpPass123!", desktop=True)
    for when in (datetime.now(UTC) - timedelta(days=30), datetime.now(UTC) + timedelta(hours=2)):
        res = await client.post(
            "/api/v1/attendance/clock-in", headers=headers, json={"occurred_at": when.isoformat()}
        )
        assert res.status_code == 400, res.text


async def test_legacy_leave_approve_blocks_self_approval_and_closed_requests(
    client: AsyncClient, db_session: AsyncSession, setup_auth_environment: dict
):
    env = setup_auth_environment
    hr_headers = await _login(client, env["hr_email"], "HrPass123!")
    hr_profile = (
        await db_session.execute(select(EmployeeProfile).where(EmployeeProfile.user_id == env["hr_user"].id))
    ).scalars().first()
    today = datetime.now(UTC).date()
    own = LeaveRequest(
        organization_id=env["org"].id,
        employee_id=hr_profile.id,
        leave_type_id=env["annual_leave"].id,
        start_date=today + timedelta(days=20),
        end_date=today + timedelta(days=21),
        total_days=2.0,
        reason="Own leave",
        status=LeaveStatus.PENDING,
    )
    db_session.add(own)
    leave2 = await db_session.get(LeaveRequest, env["leave2"].id)
    leave2.status = LeaveStatus.REJECTED
    await db_session.commit()

    assert (await client.post(f"/api/v1/leave/{own.id}/approve", headers=hr_headers)).status_code == 403
    assert (await client.post(f"/api/v1/leave/{leave2.id}/approve", headers=hr_headers)).status_code == 400
    assert (await client.post(f"/api/v1/leave/{env['leave1'].id}/approve", headers=hr_headers)).status_code == 200


async def test_employee_sees_only_own_directory_entry(client: AsyncClient, setup_auth_environment: dict):
    env = setup_auth_environment
    headers = await _login(client, env["emp1_email"], "EmpPass123!", desktop=True)
    listing = await client.get("/api/v1/employees/", headers=headers)
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()["items"]] == [str(env["emp1_profile"].id)]
    assert (await client.get(f"/api/v1/employees/{env['emp2_profile'].id}", headers=headers)).status_code == 404
    assert (await client.get(f"/api/v1/employees/{env['emp1_profile'].id}", headers=headers)).status_code == 200


async def test_unknown_email_locks_out_like_a_real_account(client: AsyncClient):
    email = f"nobody_{uuid.uuid4().hex[:8]}@titan.com"
    codes = [
        (await client.post("/api/v1/auth/login", json={"email": email, "password": "wrong-password"})).status_code
        for _ in range(6)
    ]
    assert codes[:5] == [401] * 5
    assert codes[5] == 429
