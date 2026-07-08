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

_COLLAPSE_SLASHES = re.compile(r"/{2,}")


def _normalize_path(path: str) -> str:
    path = _COLLAPSE_SLASHES.sub("/", path)
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return path


class AuthMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, auth_db: AuthDB) -> None:
        super().__init__(app)
        self.auth_db = auth_db

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        normalized = _normalize_path(request.url.path)
        if normalized in PUBLIC_PATHS:
            return await call_next(request)

        token = self._extract_token(request)
        if not token:
            return JSONResponse(
                {"detail": "Not authenticated"}, status_code=401
            )

        user = self.auth_db.validate_session(token)
        if not user:
            return JSONResponse(
                {"detail": "Invalid or expired session"},
                status_code=401,
            )

        request.state.user = user
        return await call_next(request)

    @staticmethod
    def _extract_token(request: Request) -> str | None:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:]
        return request.cookies.get("session_token")
