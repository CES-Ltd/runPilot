"""Auth routes — login, logout, current user."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(tags=["auth"])


@router.post("/login")
async def login(request: Request) -> JSONResponse:
    body: dict[str, Any] = await request.json()
    username = body.get("username", "")
    password = body.get("password", "")
    auth_db = request.app.state.auth_db
    user = auth_db.authenticate(username, password)
    if not user:
        return JSONResponse({"detail": "Invalid credentials"}, status_code=401)
    token = auth_db.create_session(user.id)
    return JSONResponse({
        "token": token,
        "username": user.username,
        "role": user.role.value,
    })


@router.post("/logout")
async def logout(request: Request) -> JSONResponse:
    token = request.headers.get("Authorization", "").removeprefix("Bearer ")
    if not token:
        token = request.cookies.get("session_token", "")
    if token:
        request.app.state.auth_db.expire_session(token)
    return JSONResponse({"detail": "Logged out"})


@router.get("/me")
async def me(request: Request) -> JSONResponse:
    user = getattr(request.state, "user", None)
    if not user:
        return JSONResponse({"detail": "Not authenticated"}, status_code=401)
    return JSONResponse({
        "username": user.username,
        "role": user.role.value,
        "id": user.id,
    })
