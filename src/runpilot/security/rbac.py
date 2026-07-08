"""Role-based access control."""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING

from fastapi import HTTPException, Request

from runpilot.config.schema import Role

if TYPE_CHECKING:
    from runpilot.security.auth import User


class Permission(str, Enum):
    view_dashboard = "view_dashboard"
    view_data = "view_data"
    acknowledge_alarm = "acknowledge_alarm"
    modify_config = "modify_config"
    manage_workflows = "manage_workflows"
    manage_knowledge = "manage_knowledge"
    manage_users = "manage_users"
    plc_write = "plc_write"
    security_settings = "security_settings"


ROLE_PERMISSIONS: dict[Role, set[Permission]] = {
    Role.viewer: {
        Permission.view_dashboard,
        Permission.view_data,
    },
    Role.operator: {
        Permission.view_dashboard,
        Permission.view_data,
        Permission.acknowledge_alarm,
    },
    Role.engineer: {
        Permission.view_dashboard,
        Permission.view_data,
        Permission.acknowledge_alarm,
        Permission.modify_config,
        Permission.manage_workflows,
        Permission.manage_knowledge,
    },
    Role.admin: set(Permission),
}


def check_permission(user: User, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS.get(user.role, set())


def require_permission(permission: Permission):
    """FastAPI dependency — raises 403 if user lacks permission."""

    async def _dep(request: Request) -> None:
        user: User | None = getattr(request.state, "user", None)
        if user is None:
            raise HTTPException(status_code=401, detail="Not authenticated")
        if not check_permission(user, permission):
            raise HTTPException(
                status_code=403,
                detail=f"Missing permission: {permission.value}",
            )

    return _dep
