"""User management routes — admin CRUD + self password change."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from runpilot.config.schema import Role
from runpilot.security.rbac import Permission, require_permission

router = APIRouter(prefix="/api/users", tags=["users"])


@router.get(
    "",
    dependencies=[Depends(require_permission(Permission.manage_users))],
)
async def list_users(request: Request) -> JSONResponse:
    users = request.app.state.auth_db.list_users()
    return JSONResponse({"users": [
        {"id": u.id, "username": u.username, "role": u.role.value,
         "created_at": u.created_at, "last_login": u.last_login}
        for u in users
    ]})


@router.post(
    "",
    dependencies=[Depends(require_permission(Permission.manage_users))],
)
async def create_user(request: Request) -> JSONResponse:
    body = await request.json()
    username = str(body.get("username", "")).strip()
    password = str(body.get("password", ""))
    role_raw = str(body.get("role", "viewer"))
    if not username:
        return JSONResponse({"detail": "username required"}, status_code=400)
    try:
        role = Role(role_raw)
    except ValueError:
        return JSONResponse(
            {"detail": f"invalid role {role_raw!r}"}, status_code=400
        )
    try:
        user = request.app.state.auth_db.create_user(username, password, role)
    except ValueError as e:  # password policy
        return JSONResponse({"detail": str(e)}, status_code=400)
    except Exception:
        return JSONResponse(
            {"detail": "username already exists"}, status_code=409
        )
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="user_create",
        target=username,
        details={"role": role.value},
    )
    return JSONResponse(
        {"id": user.id, "username": user.username, "role": user.role.value},
        status_code=201,
    )


def _last_admin(auth_db, user_id: int) -> bool:
    admins = [u for u in auth_db.list_users() if u.role == Role.admin]
    return len(admins) == 1 and admins[0].id == user_id


@router.delete(
    "/{user_id}",
    dependencies=[Depends(require_permission(Permission.manage_users))],
)
async def delete_user(request: Request, user_id: int) -> JSONResponse:
    auth_db = request.app.state.auth_db
    target = auth_db.get_user(user_id)
    if target is None:
        return JSONResponse({"detail": "not found"}, status_code=404)
    if user_id == request.state.user.id:
        return JSONResponse(
            {"detail": "cannot delete your own account"}, status_code=400
        )
    if _last_admin(auth_db, user_id):
        return JSONResponse(
            {"detail": "cannot delete the last admin"}, status_code=400
        )
    auth_db.delete_user(user_id)
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="user_delete",
        target=target.username,
    )
    return JSONResponse({"detail": "deleted"})


@router.put(
    "/{user_id}/role",
    dependencies=[Depends(require_permission(Permission.manage_users))],
)
async def change_role(request: Request, user_id: int) -> JSONResponse:
    body = await request.json()
    try:
        role = Role(str(body.get("role", "")))
    except ValueError:
        return JSONResponse({"detail": "invalid role"}, status_code=400)
    auth_db = request.app.state.auth_db
    target = auth_db.get_user(user_id)
    if target is None:
        return JSONResponse({"detail": "not found"}, status_code=404)
    if role != Role.admin and _last_admin(auth_db, user_id):
        return JSONResponse(
            {"detail": "cannot demote the last admin"}, status_code=400
        )
    auth_db.set_role(user_id, role)
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="user_role_change",
        target=target.username,
        before={"role": target.role.value},
        after={"role": role.value},
    )
    return JSONResponse({"detail": "role updated (their sessions were reset)"})


@router.post("/me/password")
async def change_own_password(request: Request) -> JSONResponse:
    """Any authenticated user; requires the current password."""
    user = getattr(request.state, "user", None)
    if user is None:
        return JSONResponse({"detail": "Not authenticated"}, status_code=401)
    body = await request.json()
    current = str(body.get("current_password", ""))
    new = str(body.get("new_password", ""))
    auth_db = request.app.state.auth_db
    if not auth_db.authenticate(user.username, current):
        return JSONResponse(
            {"detail": "current password incorrect"}, status_code=403
        )
    try:
        auth_db.set_password(user.id, new)
    except ValueError as e:
        return JSONResponse({"detail": str(e)}, status_code=400)
    request.app.state.audit.log_event(
        user_id=user.id, action="password_change", target=user.username,
    )
    return JSONResponse({"detail": "password changed — log in again"})
