"""Auth routes — login, logout, current user."""

from __future__ import annotations

import time
from collections import defaultdict

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

router = APIRouter(tags=["auth"])

_MAX_ATTEMPTS = 5
_LOCKOUT_S = 300.0
_login_attempts: dict[str, list[float]] = defaultdict(list)


def _is_locked_out(key: str) -> bool:
    now = time.monotonic()
    _login_attempts[key] = [t for t in _login_attempts[key] if now - t < _LOCKOUT_S]
    return len(_login_attempts[key]) >= _MAX_ATTEMPTS


def _record_failure(key: str) -> None:
    _login_attempts[key].append(time.monotonic())


class LoginRequest(BaseModel):
    username: str = Field(max_length=128)
    password: str = Field(max_length=256)


@router.post("/login")
async def login(request: Request) -> JSONResponse:
    try:
        body = LoginRequest.model_validate(await request.json())
    except Exception:
        return JSONResponse(
            {"detail": "Invalid request body"}, status_code=400
        )

    client_ip = request.client.host if request.client else "unknown"
    lockout_key = f"{client_ip}:{body.username}"

    if _is_locked_out(lockout_key):
        return JSONResponse(
            {"detail": "Too many failed attempts. Try again later."},
            status_code=429,
        )

    auth_db = request.app.state.auth_db
    audit = request.app.state.audit
    user = auth_db.authenticate(body.username, body.password)
    if not user:
        _record_failure(lockout_key)
        audit.log_event(
            user_id=0,
            action="login_failed",
            target=body.username,
            details={"ip": client_ip},
        )
        return JSONResponse(
            {"detail": "Invalid credentials"}, status_code=401
        )

    _login_attempts.pop(lockout_key, None)
    token = auth_db.create_session(user.id)
    audit.log_event(
        user_id=user.id,
        action="login_success",
        target=user.username,
        details={"ip": client_ip},
    )
    response = JSONResponse({
        "token": token,
        "username": user.username,
        "role": user.role.value,
    })
    # httponly cookie so browser EventSource (SSE) can authenticate;
    # middleware accepts it for GET only — mutations still need the Bearer header
    response.set_cookie(
        "session_token",
        token,
        httponly=True,
        samesite="lax",
        max_age=request.app.state.config.security.session_ttl_s,
    )
    return response


@router.post("/logout")
async def logout(request: Request) -> JSONResponse:
    token = request.headers.get("Authorization", "").removeprefix("Bearer ")
    if not token:
        token = request.cookies.get("session_token", "")
    if token:
        request.app.state.auth_db.expire_session(token)
    response = JSONResponse({"detail": "Logged out"})
    response.delete_cookie("session_token")
    return response


@router.get("/me")
async def me(request: Request) -> JSONResponse:
    user = getattr(request.state, "user", None)
    if not user:
        return JSONResponse(
            {"detail": "Not authenticated"}, status_code=401
        )
    return JSONResponse({
        "username": user.username,
        "role": user.role.value,
        "id": user.id,
    })
