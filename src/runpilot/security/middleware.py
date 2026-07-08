"""FastAPI auth middleware."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from starlette.middleware.base import (
    BaseHTTPMiddleware,
    RequestResponseEndpoint,
)
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

if TYPE_CHECKING:
    from starlette.types import ASGIApp

    from runpilot.security.auth import AuthDB

PUBLIC_PATHS = {"/health", "/version", "/login"}

# hard-401 zone; anything else (the static UI assets) passes through
_PROTECTED_PREFIXES = (
    "/api", "/docs", "/redoc", "/openapi.json", "/me", "/logout",
)

_COLLAPSE_SLASHES = re.compile(r"/{2,}")


def _normalize_path(path: str) -> str:
    path = _COLLAPSE_SLASHES.sub("/", path)
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return path


def _is_protected(path: str) -> bool:
    return any(
        path == p or path.startswith(p + "/") for p in _PROTECTED_PREFIXES
    )


class AuthMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, auth_db: AuthDB) -> None:
        super().__init__(app)
        self.auth_db = auth_db

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        normalized = _normalize_path(request.url.path)

        # always resolve the user when a token is present, so routes
        # outside the protected zone (/me, /logout) can use it
        token = self._extract_token(request)
        if token:
            user = self.auth_db.validate_session(token)
            if user:
                request.state.user = user

        if normalized in PUBLIC_PATHS or not _is_protected(normalized):
            return await call_next(request)

        if not getattr(request.state, "user", None):
            detail = (
                "Invalid or expired session" if token else "Not authenticated"
            )
            return JSONResponse({"detail": detail}, status_code=401)
        return await call_next(request)

    @staticmethod
    def _extract_token(request: Request) -> str | None:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:]
        # CSRF containment: cookie auth is read-only; mutations need Bearer
        if request.method in ("GET", "HEAD"):
            return request.cookies.get("session_token")
        return None
