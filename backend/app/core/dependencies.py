"""
Authentication & RBAC Authorization Dependencies and Access Middleware
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.database import get_db
from app.core.security import access_token_is_revoked, decode_access_token
from app.models.auth import RefreshToken, Role, RolePermission, User
from app.models.device import Device
from app.models.employee import EmployeeProfile

oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl=f"{settings.API_V1_STR}/auth/login",
    auto_error=False,
)

DEVICE_BLOCKED_DETAIL = "This device has been blocked by an administrator."


async def _assert_device_not_blocked(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    device_id: uuid.UUID | None = None,
    device_identifier: str | None = None,
) -> None:
    """Reject authenticated desktop traffic when the workstation is blocked."""
    identifier = (device_identifier or "").strip() or None
    if device_id is None and not identifier:
        return

    conditions = []
    if device_id is not None:
        conditions.append(Device.id == device_id)
    if identifier:
        conditions.append(Device.device_identifier == identifier)

    stmt = (
        select(Device.id)
        .where(
            Device.organization_id == organization_id,
            Device.is_blocked.is_(True),
            or_(*conditions),
        )
        .limit(1)
    )
    blocked = (await db.execute(stmt)).scalar_one_or_none()
    if blocked is not None:
        # 401 so already-installed desktop apps treat this as a forced sign-out.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=DEVICE_BLOCKED_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        )

ROLE_ALIASES: dict[str, set[str]] = {
    "super admin": {"super admin", "super administrator"},
    "admin": {"admin", "administrator", "super admin", "super administrator"},
    # Manager is treated as equal to HR for portal / org-wide access.
    "hr": {
        "hr",
        "hr manager",
        "human resources",
        "manager",
        "department manager",
        "admin",
        "administrator",
        "super admin",
        "super administrator",
    },
    "manager": {
        "manager",
        "department manager",
        "team lead",
        "hr",
        "hr manager",
        "admin",
        "administrator",
        "super admin",
        "super administrator",
    },
    "employee": {
        "employee",
        "manager",
        "department manager",
        "team lead",
        "hr",
        "hr manager",
        "admin",
        "administrator",
        "super admin",
        "super administrator",
    },
}


async def get_current_user(
    token: Annotated[str | None, Depends(oauth2_scheme)],
    db: Annotated[AsyncSession, Depends(get_db)],
    x_device_identifier: Annotated[str | None, Header(alias="X-Device-Identifier")] = None,
    x_client_type: Annotated[str | None, Header(alias="X-Client-Type")] = None,
) -> User:
    """
    Authenticate user via Bearer JWT, eager-loading role, permissions, and employee profile.
    Desktop clients that send a device id/header are rejected immediately if that device is blocked.
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if not token:
        raise credentials_exception

    payload = decode_access_token(token)
    if payload is None:
        raise credentials_exception

    user_id_raw = payload.get("sub")
    if user_id_raw is None:
        raise credentials_exception

    try:
        user_id = uuid.UUID(str(user_id_raw))
    except ValueError:
        raise credentials_exception

    stmt = (
        select(User)
        .options(
            selectinload(User.role).selectinload(Role.role_permissions).selectinload(RolePermission.permission),
            selectinload(User.employee_profile),
        )
        .where(User.id == user_id)
    )
    result = await db.execute(stmt)
    user = result.scalars().first()

    if user is None:
        raise credentials_exception

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is deactivated",
        )

    if access_token_is_revoked(user, payload):
        raise credentials_exception

    # Enforce workstation blocks for desktop sessions (JWT claim and/or header).
    jwt_device_id: uuid.UUID | None = None
    raw_device_id = payload.get("device_id")
    if raw_device_id:
        try:
            jwt_device_id = uuid.UUID(str(raw_device_id))
        except ValueError:
            jwt_device_id = None

    device_identifier = (x_device_identifier or "").strip() or None
    is_desktop = (x_client_type or "").strip().lower() == "desktop" or jwt_device_id is not None or bool(device_identifier)
    if is_desktop:
        try:
            await _assert_device_not_blocked(
                db,
                organization_id=user.organization_id,
                device_id=jwt_device_id,
                device_identifier=device_identifier,
            )
        except HTTPException as exc:
            if exc.status_code == status.HTTP_401_UNAUTHORIZED:
                # Kill refresh tokens so the desktop app cannot quietly renew access.
                now = datetime.now(UTC)
                await db.execute(
                    update(RefreshToken)
                    .where(RefreshToken.user_id == user.id, RefreshToken.is_revoked == False)  # noqa: E712
                    .values(
                        is_revoked=True,
                        revoked_at=now,
                        revocation_reason="Device blocked by administrator",
                    )
                )
                await db.commit()
            raise

    return user


async def get_current_active_user(
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    """Ensure authenticated user is active."""
    if not current_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inactive user account",
        )
    return current_user


def get_user_permissions(user: User) -> set[str]:
    """Helper to extract granted permission codes from user's assigned role."""
    if user.is_superuser:
        return {"*"}
    if not user.role or not user.role.role_permissions:
        return set()
    return {rp.permission.code for rp in user.role.role_permissions if rp.permission and rp.permission.code}


def require_role(*allowed_roles: Any) -> Callable:
    """
    RBAC dependency factory that validates current user against permissible roles.
    Super Admins and organization Administrators are automatically granted access.
    """
    flat_roles: list[str] = []
    for r in allowed_roles:
        if isinstance(r, (list, tuple, set)):
            flat_roles.extend(str(item) for item in r)
        else:
            flat_roles.append(str(r))
    normalized_allowed = {r.strip().lower() for r in flat_roles}

    async def _role_checker(
        current_user: Annotated[User, Depends(get_current_user)],
    ) -> User:
        if current_user.is_superuser:
            return current_user

        if not current_user.role:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User has no assigned role",
            )

        user_role = current_user.role.name.strip().lower()

        # Direct match
        if user_role in normalized_allowed:
            return current_user

        # Match against aliases / hierarchies
        for target in normalized_allowed:
            target_alias = ROLE_ALIASES.get(target, {target})
            if user_role in target_alias:
                return current_user

        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied: Required role in {list(allowed_roles)}. Current role: '{current_user.role.name}'",
        )

    return _role_checker


def require_permission(*required_permissions: str) -> Callable:
    """
    Granular permission dependency factory.
    Verifies that user possesses all required permissions (or superuser wildcard).
    """

    async def _permission_checker(
        current_user: Annotated[User, Depends(get_current_user)],
    ) -> User:
        if current_user.is_superuser:
            return current_user

        granted = get_user_permissions(current_user)
        if "*" in granted:
            return current_user

        missing = [p for p in required_permissions if p not in granted]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: Missing required permission(s): {missing}",
            )
        return current_user

    return _permission_checker


async def check_employee_record_access(
    target_employee_id: uuid.UUID,
    current_user: User,
    db: AsyncSession,
) -> bool:
    """
    Strict authorization rule evaluator:
    - Super Admin / Admin: full organization access.
    - HR / Manager: employee, attendance, leave and reporting access across the organization.
    - Employee: own records only.
    """
    # 1. Superuser
    if current_user.is_superuser:
        return True

    user_role = current_user.role.name.strip().lower() if current_user.role else ""

    # 2. Admin / HR / Manager — full org visibility (manager matches HR)
    if any(
        r in user_role
        for r in ("admin", "super administrator", "hr", "human resources", "manager", "lead", "supervisor")
    ):
        stmt = select(EmployeeProfile).where(
            EmployeeProfile.id == target_employee_id,
            EmployeeProfile.organization_id == current_user.organization_id,
        )
        res = await db.execute(stmt)
        target = res.scalars().first()
        return target is not None

    # Load current user's employee profile
    current_emp = current_user.employee_profile
    if not current_emp:
        return False

    # 3. Own record access (always permitted)
    if current_emp.id == target_employee_id:
        return True

    # Standard Employee can only access own records
    return False


async def require_employee_access(
    employee_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> uuid.UUID:
    """
    Dependency that enforces hierarchical and role-based record scoping.
    Raises 403 Forbidden if current user is not authorized to access target employee's record.
    Matches path parameter {employee_id}.
    """
    allowed = await check_employee_record_access(employee_id, current_user, db)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: You do not have permission to access this employee's records",
        )
    return employee_id
