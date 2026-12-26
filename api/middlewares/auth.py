# -*- coding: utf-8 -*-
"""
Auth middleware: protect /api/v1/* when admin auth is enabled.
"""

from __future__ import annotations

import logging
from typing import Callable

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from src.auth import COOKIE_NAME, is_auth_enabled, verify_session
from src.saas import (
    SAAS_COOKIE_NAME,
    get_session_user,
    reset_current_user,
    saas_enabled,
    set_current_user,
)

logger = logging.getLogger(__name__)

EXEMPT_PATHS = frozenset({
    "/api/v1/auth/login",
    "/api/v1/auth/status",
    "/api/v1/auth/register",
    "/api/v1/auth/verify-email",
    "/api/v1/auth/password/forgot",
    "/api/v1/auth/password/reset",
    "/api/health",
    "/api/v1/health",
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
})

SAAS_ADMIN_WRITE_PREFIXES = (
    "/api/v1/system",
    "/api/v1/intelligence/sources",
)
SAAS_ADMIN_WRITE_PATHS = frozenset({
    "/api/v1/stocks/watchlist/add",
    "/api/v1/stocks/watchlist/remove",
    "/api/v1/auth/settings",
})
SAAS_ADMIN_PREFIXES = (
    "/api/v1/system",
    "/api/v1/intelligence",
    "/api/v1/data",
)
SAAS_ADMIN_PATHS = frozenset({
    "/api/v1/stocks/watchlist",
})


def _path_exempt(path: str) -> bool:
    """Check if path is exempt from auth."""
    normalized = path.rstrip("/") or "/"
    return normalized in EXEMPT_PATHS


class AuthMiddleware(BaseHTTPMiddleware):
    """Require valid session for /api/v1/* when auth is enabled."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable,
    ):
        if saas_enabled():
            path = request.url.path
            if _path_exempt(path) and path != "/api/v1/auth/logout":
                return await call_next(request)
            if not path.startswith("/api/v1/"):
                return await call_next(request)
            user = get_session_user(request.cookies.get(SAAS_COOKIE_NAME))
            if user is None:
                return JSONResponse(
                    status_code=401,
                    content={"error": "unauthorized", "message": "Login required"},
                )
            request.state.saas_user = user
            if path == "/api/v1/auth/settings":
                return JSONResponse(status_code=404, content={
                    "error": "not_available", "message": "Self-hosted authentication settings are unavailable in SaaS mode",
                })
            if (user.role != "admin"
                    and (path.startswith(SAAS_ADMIN_PREFIXES) or path in SAAS_ADMIN_PATHS)):
                return JSONResponse(
                    status_code=403,
                    content={"error": "forbidden", "message": "Administrator role required"},
                )
            if (user.role != "admin" and request.method not in {"GET", "HEAD", "OPTIONS"}
                    and (path.startswith(SAAS_ADMIN_WRITE_PREFIXES) or path in SAAS_ADMIN_WRITE_PATHS)):
                return JSONResponse(
                    status_code=403,
                    content={"error": "forbidden", "message": "Administrator role required"},
                )
            token = set_current_user(user.id, is_admin=user.role == "admin")
            try:
                return await call_next(request)
            finally:
                reset_current_user(token)

        if not is_auth_enabled():
            return await call_next(request)

        path = request.url.path
        if _path_exempt(path):
            return await call_next(request)

        if not path.startswith("/api/v1/"):
            return await call_next(request)

        cookie_val = request.cookies.get(COOKIE_NAME)
        if not cookie_val or not verify_session(cookie_val):
            return JSONResponse(
                status_code=401,
                content={
                    "error": "unauthorized",
                    "message": "Login required",
                },
            )

        return await call_next(request)


def add_auth_middleware(app):
    """Add auth middleware to protect API routes.

    The middleware is always registered; whether auth is enforced is determined
    at request time by is_auth_enabled() so the decision stays consistent across
    any runtime configuration reload.
    """
    app.add_middleware(AuthMiddleware)
