# -*- coding: utf-8 -*-
"""Authentication endpoints for Web admin login."""

from __future__ import annotations

import logging
import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from api.deps import get_system_config_service
from src.auth import (
    COOKIE_NAME,
    SESSION_MAX_AGE_HOURS_DEFAULT,
    change_password,
    check_rate_limit,
    clear_rate_limit,
    create_session,
    get_client_ip,
    has_stored_password,
    is_auth_enabled,
    is_password_changeable,
    is_password_set,
    record_login_failure,
    refresh_auth_state,
    rotate_session_secret,
    set_initial_password,
    verify_password,
    verify_stored_password,
    verify_session,
)
from src.config import Config, setup_env
from src.core.config_manager import ConfigManager
from src.saas import (
    SAAS_COOKIE_NAME,
    admin_create_plan,
    admin_list_plans,
    admin_list_users,
    admin_set_user_active,
    assign_subscription,
    admin_filter_bypass,
    admin_filter_bypass_context,
    consume_token,
    create_one_time_token,
    create_session as create_saas_session,
    delete_session as delete_saas_session,
    get_concurrent_task_limit,
    get_session_user,
    get_subscription_status,
    register_user,
    reset_current_user,
    require_active_subscription,
    reserve_usage,
    reset_admin_filter_bypass,
    saas_enabled,
    send_account_email,
    set_current_user,
    usage_summary,
    get_notification_config_for_user,
    update_notification_config,
    verify_password as verify_saas_password,
    _password_hash as hash_saas_password,
)

logger = logging.getLogger(__name__)

router = APIRouter()


class LoginRequest(BaseModel):
    """Login request body. For first-time setup use password + password_confirm."""

    model_config = {"populate_by_name": True}

    password: str = Field(default="", description="Admin password")
    password_confirm: str | None = Field(default=None, alias="passwordConfirm", description="Confirm (first-time)")
    email: str | None = None


class ChangePasswordRequest(BaseModel):
    """Change password request body."""

    model_config = {"populate_by_name": True}

    current_password: str = Field(default="", alias="currentPassword")
    new_password: str = Field(default="", alias="newPassword")
    new_password_confirm: str = Field(default="", alias="newPasswordConfirm")


class AuthSettingsRequest(BaseModel):
    """Update auth enablement and initial password settings."""

    model_config = {"populate_by_name": True}

    auth_enabled: bool = Field(alias="authEnabled")
    password: str = Field(default="")
    password_confirm: str | None = Field(default=None, alias="passwordConfirm")
    current_password: str = Field(default="", alias="currentPassword")


class SaaSRegisterRequest(BaseModel):
    email: str
    password: str


class SaaSEmailTokenRequest(BaseModel):
    token: str


class SaaSForgotPasswordRequest(BaseModel):
    email: str


class SaaSResetPasswordRequest(BaseModel):
    token: str
    password: str


class SaaSAdminAssignRequest(BaseModel):
    plan_id: str = Field(alias="planId")
    days: int = Field(default=31, ge=1, le=3660)


class SaaSPlanCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    monthly_token_limit: int = Field(alias="monthlyTokenLimit", ge=1)
    max_concurrent_tasks: int = Field(alias="maxConcurrentTasks", ge=1, le=100)


class NotificationConfigRequest(BaseModel):
    values: dict[str, object] = Field(default_factory=dict)


def _cookie_params(request: Request) -> dict:
    """Build cookie params including Secure based on request."""
    secure = False
    if os.getenv("TRUST_X_FORWARDED_FOR", "false").lower() == "true":
        proto = request.headers.get("X-Forwarded-Proto", "").lower()
        secure = proto == "https"
    else:
        # Check URL scheme when not behind proxy
        secure = request.url.scheme == "https"

    try:
        max_age_hours = int(os.getenv("ADMIN_SESSION_MAX_AGE_HOURS", str(SESSION_MAX_AGE_HOURS_DEFAULT)))
    except ValueError:
        max_age_hours = SESSION_MAX_AGE_HOURS_DEFAULT
    max_age = max_age_hours * 3600

    return {
        "httponly": True,
        "samesite": "lax",
        "secure": secure,
        "path": "/",
        "max_age": max_age,
    }


def _apply_auth_enabled(enabled: bool, request: Request | None = None) -> bool:
    """Persist auth toggle to .env and reload runtime config."""
    manager_applied = False
    if request is not None:
        try:
            service = get_system_config_service(request)
            service.apply_simple_updates(
                updates=[("ADMIN_AUTH_ENABLED", "true" if enabled else "false")],
                mask_token="******",
            )
            manager_applied = True
        except Exception as exc:
            logger.warning(
                "Failed to apply auth toggle via shared SystemConfigService, falling back: %s",
                exc,
                exc_info=True,
            )
            manager_applied = False

    if not manager_applied:
        try:
            manager = ConfigManager()
            manager.apply_updates(
                updates=[("ADMIN_AUTH_ENABLED", "true" if enabled else "false")],
                sensitive_keys=set(),
                mask_token="******",
            )
            manager_applied = True
        except Exception as exc:
            logger.error("Failed to apply auth toggle via ConfigManager: %s", exc, exc_info=True)
            manager_applied = False

    if not manager_applied:
        return False

    Config.capture_bootstrap_process_env()
    Config.reset_instance(preserve_bootstrap_process_env=True)
    setup_env(override=True)
    refresh_auth_state()
    return True


def _password_set_for_response(auth_enabled: bool) -> bool:
    """Avoid exposing stored-password state when auth is disabled."""
    return is_password_set() if auth_enabled else False


def _set_session_cookie(response: Response, session_value: str, request: Request) -> None:
    """Attach the admin session cookie to a response."""
    params = _cookie_params(request)
    response.set_cookie(
        key=COOKIE_NAME,
        value=session_value,
        httponly=params["httponly"],
        samesite=params["samesite"],
        secure=params["secure"],
        path=params["path"],
        max_age=params["max_age"],
    )


def _get_auth_status_dict(request: Request | None = None) -> dict:
    """Helper to build consistent auth status response body."""
    auth_enabled = is_auth_enabled()
    logged_in = False
    if auth_enabled and request:
        cookie_val = request.cookies.get(COOKIE_NAME)
        logged_in = verify_session(cookie_val) if cookie_val else False

    # setupState determination:
    # - enabled: auth is active
    # - password_retained: auth disabled but password exists
    # - no_password: auth disabled and no password exists
    if auth_enabled:
        setup_state = "enabled"
    elif has_stored_password():
        setup_state = "password_retained"
    else:
        setup_state = "no_password"

    return {
        "authEnabled": auth_enabled,
        "loggedIn": logged_in,
        "passwordSet": _password_set_for_response(auth_enabled),
        "passwordChangeable": is_password_changeable() if auth_enabled else False,
        "setupState": setup_state,
    }


def _saas_cookie(response: Response, raw_session: str, request: Request) -> None:
    response.set_cookie(
        key=SAAS_COOKIE_NAME,
        value=raw_session,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https"
        or (os.getenv("TRUST_X_FORWARDED_FOR", "false").lower() == "true"
            and request.headers.get("X-Forwarded-Proto", "").lower() == "https"),
        path="/",
        max_age=14 * 24 * 60 * 60,
    )


async def _require_saas_admin(request: Request) -> dict:
    user = getattr(request.state, "saas_user", None)
    if user is None or user.role != "admin":
        return JSONResponse(status_code=403, content={"error": "forbidden", "message": "Administrator role required"})
    return user


def _require_saas_mode() -> None:
    if not saas_enabled():
        raise HTTPException(status_code=404, detail={"error": "not_found", "message": "SaaS mode is disabled"})


@router.post("/register")
async def saas_register(body: SaaSRegisterRequest):
    if not saas_enabled():
        return JSONResponse(status_code=404, content={"error": "not_found", "message": "SaaS mode is disabled"})
    user = None
    try:
        _validate_public_base_url()
        user, raw_token = register_user(body.email, body.password)
        base_url = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")
        send_account_email(
            user.email,
            subject="Verify your DSA account",
            message=f"Open this link to verify your account. {base_url}/verify-email?token={raw_token}",
        )
        return JSONResponse(status_code=201, content={"ok": True, "email": user.email})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_registration", "message": str(exc)})
    except Exception as exc:
        from src.storage import DatabaseManager, SaaSUser
        from src.storage import SaaSToken, UserSubscription
        from sqlalchemy import delete, select
        try:
            with admin_filter_bypass_context(), DatabaseManager.get_instance().get_session() as session:
                if user is not None:
                    pending_user = session.execute(select(SaaSUser).where(
                        SaaSUser.id == user.id, SaaSUser.email_verified_at.is_(None),
                    )).scalar_one_or_none()
                else:
                    pending_user = None
                if pending_user is not None:
                    session.execute(delete(UserSubscription).where(UserSubscription.user_id == pending_user.id))
                    session.execute(delete(SaaSToken).where(SaaSToken.user_id == pending_user.id))
                    session.delete(pending_user)
                    session.commit()
        except Exception as cleanup_exc:
            logger.error("Failed to roll back unverified SaaS registration: %s", cleanup_exc)
        logger.error("SaaS registration email delivery failed: %s", exc)
        return JSONResponse(status_code=503, content={"error": "email_unavailable", "message": "Could not send verification email"})


@router.post("/verify-email")
async def saas_verify_email(body: SaaSEmailTokenRequest):
    if not saas_enabled():
        return JSONResponse(status_code=404, content={"error": "not_found", "message": "SaaS mode is disabled"})
    try:
        consume_token(body.token, "verify_email")
        return {"ok": True}
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_token", "message": str(exc)})


@router.post("/password/forgot")
async def saas_forgot_password(body: SaaSForgotPasswordRequest):
    if not saas_enabled():
        return JSONResponse(status_code=404, content={"error": "not_found", "message": "SaaS mode is disabled"})
    from src.storage import SaaSUser
    from src.storage import DatabaseManager
    from sqlalchemy import select
    db = DatabaseManager.get_instance()
    admin_token = admin_filter_bypass()
    try:
        with db.get_session() as session:
            user = session.execute(
                select(SaaSUser).where(SaaSUser.email == body.email.strip().lower())
            ).scalar_one_or_none()
            email = user.email if user and user.is_active else None
            user_id = user.id if email else None
    finally:
        reset_admin_filter_bypass(admin_token)
    if user_id:
        raw_token = create_one_time_token(user_id, "reset_password")
        try:
            _validate_public_base_url()
            base_url = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")
            send_account_email(
                email, subject="Reset your DSA password",
                message=f"Open this link to reset your password. {base_url}/reset-password?token={raw_token}",
            )
        except Exception as exc:
            logger.error("SaaS password-reset email delivery failed: %s", exc)
            return JSONResponse(status_code=503, content={"error": "email_unavailable", "message": "Could not send password reset email"})
    return {"ok": True}


def _validate_public_base_url() -> None:
    from urllib.parse import urlsplit

    base_url = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").strip()
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("PUBLIC_BASE_URL must be an absolute HTTP or HTTPS URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("PUBLIC_BASE_URL must not contain credentials, query parameters or fragments")


@router.post("/password/reset")
async def saas_reset_password(body: SaaSResetPasswordRequest):
    if not saas_enabled():
        return JSONResponse(status_code=404, content={"error": "not_found", "message": "SaaS mode is disabled"})
    try:
        consume_token(body.token, "reset_password", new_password=body.password)
        return {"ok": True}
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_token", "message": str(exc)})


@router.get("/account")
async def saas_account(request: Request):
    if not saas_enabled():
        return JSONResponse(status_code=404, content={"error": "not_found", "message": "SaaS mode is disabled"})
    user = getattr(request.state, "saas_user", None)
    if user is None:
        return JSONResponse(status_code=401, content={"error": "unauthorized", "message": "Login required"})
    return {"id": user.id, "email": user.email, "role": user.role, "emailVerified": user.email_verified_at is not None}


@router.get("/notification-config")
async def saas_notification_config(request: Request):
    _require_saas_mode()
    user = getattr(request.state, "saas_user", None)
    if user is None:
        return JSONResponse(status_code=401, content={"error": "unauthorized", "message": "Login required"})
    return {"values": get_notification_config_for_user(user.id)}


@router.patch("/notification-config")
async def update_saas_notification_config(body: NotificationConfigRequest, request: Request):
    _require_saas_mode()
    user = getattr(request.state, "saas_user", None)
    if user is None:
        return JSONResponse(status_code=401, content={"error": "unauthorized", "message": "Login required"})
    try:
        return {"values": update_notification_config(user.id, body.values)}
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_notification_config", "message": str(exc)})


@router.get("/account/subscription")
async def saas_account_subscription(request: Request):
    _require_saas_mode()
    user = getattr(request.state, "saas_user", None)
    if user is None:
        return JSONResponse(status_code=401, content={"error": "unauthorized", "message": "Login required"})
    return get_subscription_status(user.id)


@router.get("/account/usage")
async def saas_account_usage(request: Request):
    _require_saas_mode()
    user = getattr(request.state, "saas_user", None)
    if user is None:
        return JSONResponse(status_code=401, content={"error": "unauthorized", "message": "Login required"})
    return usage_summary(user.id)


@router.get("/admin/users")
async def saas_admin_users(request: Request, limit: int = 100, search: str | None = None):
    _require_saas_mode()
    user = await _require_saas_admin(request)
    if isinstance(user, JSONResponse):
        return user
    token = admin_filter_bypass()
    try:
        return {"users": admin_list_users(limit=limit, search=search)}
    finally:
        reset_admin_filter_bypass(token)


@router.patch("/admin/users/{user_id}")
async def saas_admin_user_active(user_id: str, request: Request, active: bool):
    _require_saas_mode()
    user = await _require_saas_admin(request)
    if isinstance(user, JSONResponse):
        return user
    try:
        token = admin_filter_bypass()
        try:
            return admin_set_user_active(user_id, active)
        finally:
            reset_admin_filter_bypass(token)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_user_update", "message": str(exc)})


@router.get("/admin/plans")
async def saas_admin_plans(request: Request):
    _require_saas_mode()
    user = await _require_saas_admin(request)
    if isinstance(user, JSONResponse):
        return user
    token = admin_filter_bypass()
    try:
        return {"plans": admin_list_plans()}
    finally:
        reset_admin_filter_bypass(token)


@router.post("/admin/plans", status_code=201)
async def saas_admin_create_plan(body: SaaSPlanCreateRequest, request: Request):
    _require_saas_mode()
    user = await _require_saas_admin(request)
    if isinstance(user, JSONResponse):
        return user
    try:
        token = admin_filter_bypass()
        try:
            return admin_create_plan(body.name, body.monthly_token_limit, body.max_concurrent_tasks)
        finally:
            reset_admin_filter_bypass(token)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_plan", "message": str(exc)})


@router.get("/admin/users/{user_id}/usage")
async def saas_admin_user_usage(user_id: str, request: Request):
    _require_saas_mode()
    user = await _require_saas_admin(request)
    if isinstance(user, JSONResponse):
        return user
    with admin_filter_bypass_context():
        return usage_summary(user_id)


@router.post("/admin/users/{user_id}/subscription")
async def saas_admin_assign_subscription(user_id: str, body: SaaSAdminAssignRequest, request: Request):
    _require_saas_mode()
    user = await _require_saas_admin(request)
    if isinstance(user, JSONResponse):
        return user
    try:
        token = admin_filter_bypass()
        try:
            return assign_subscription(user_id, body.plan_id, body.days)
        finally:
            reset_admin_filter_bypass(token)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_subscription", "message": str(exc)})


@router.get(
    "/status",
    summary="Get auth status",
    description="Returns whether auth is enabled and if the current request is logged in.",
)
async def auth_status(request: Request):
    """Return authEnabled, loggedIn, passwordSet, passwordChangeable, setupState without requiring auth."""
    if saas_enabled():
        user = get_session_user(request.cookies.get(SAAS_COOKIE_NAME))
        if user is None:
            return {
                "authEnabled": True,
                "loggedIn": False,
                "passwordSet": True,
                "passwordChangeable": False,
                "setupState": "enabled",
                "saasMode": True,
                "user": None,
                "subscription": None,
            }
        request.state.saas_user = user
        token = set_current_user(user.id, is_admin=user.role == "admin")
        try:
            subscription = get_subscription_status(user.id)
            if subscription is not None:
                subscription["maxConcurrentTasks"] = get_concurrent_task_limit(user.id)
            return {
                "authEnabled": True, "loggedIn": True, "passwordSet": True,
                "passwordChangeable": True, "setupState": "enabled", "saasMode": True,
                "user": {"id": user.id, "email": user.email, "role": user.role},
                "subscription": subscription,
            }
        finally:
            reset_current_user(token)
    return _get_auth_status_dict(request)


@router.post(
    "/settings",
    summary="Update auth settings",
    description=(
        "Enable or disable password login. "
        "When enabling without an existing password, password + passwordConfirm are required. "
        "When re-enabling with a stored password, currentPassword is required. "
        "When disabling auth (authEnabled=false) while auth is currently enabled, "
        "currentPassword is required to re-authenticate the admin — a valid session cookie "
        "alone is NOT enough for this high-risk action (CSRF / session-hijacking hardening "
        "for Issue #1970)."
    ),
)
async def auth_update_settings(request: Request, body: AuthSettingsRequest):
    """Manage auth enablement from the settings page."""
    if saas_enabled():
        return JSONResponse(status_code=404, content={
            "error": "not_available", "message": "Self-hosted authentication settings are unavailable in SaaS mode",
        })
    target_enabled = body.auth_enabled
    current_enabled = is_auth_enabled()
    stored_password_exists = has_stored_password()

    password = (body.password or "").strip()
    confirm = (body.password_confirm or "").strip()
    current_password = (body.current_password or "").strip()

    if target_enabled:
        if password or confirm:
            if stored_password_exists:
                return JSONResponse(
                    status_code=400,
                    content={
                        "error": "password_already_set",
                        "message": "已存在管理员密码，请启用认证后通过修改密码功能更新",
                    },
                )
            if not password:
                return JSONResponse(
                    status_code=400,
                    content={"error": "password_required", "message": "请输入要设置的管理员密码"},
                )
            if password != confirm:
                return JSONResponse(
                    status_code=400,
                    content={"error": "password_mismatch", "message": "两次输入的密码不一致"},
                )
            if has_stored_password():
                return JSONResponse(
                    status_code=400,
                    content={
                        "error": "password_already_set",
                        "message": "已存在管理员密码，请启用认证后通过修改密码功能更新",
                    },
                )
            err = set_initial_password(password)
            if err:
                return JSONResponse(
                    status_code=400,
                    content={"error": "invalid_password", "message": err},
                )
        elif not stored_password_exists:
            return JSONResponse(
                status_code=400,
                content={"error": "password_required", "message": "开启密码登录前请先设置密码"},
            )
        else:
            # P1 Vulnerability Fix: Enforce current-password check independent of global cached flag
            # We must verify they actually possess a valid admin session, otherwise an attacker
            # could hit a race condition when auth becomes enabled mid-flight.
            # This triggers whenever trying to enable/keep enabled an existing auth setup.
            cookie_val = request.cookies.get(COOKIE_NAME)
            # if target_enabled is True here, they are requesting to enable or keep auth enabled
            is_valid_session = cookie_val and verify_session(cookie_val)
            
            if not is_valid_session:
                if not current_password:
                    return JSONResponse(
                        status_code=400,
                        content={"error": "current_required", "message": "重新开启认证前请输入当前密码"},
                    )
                ip = get_client_ip(request)
                if not check_rate_limit(ip):
                    return JSONResponse(
                        status_code=429,
                        content={
                            "error": "rate_limited",
                            "message": "Too many failed attempts. Please try again later.",
                        },
                    )
                if not verify_stored_password(current_password):
                    record_login_failure(ip)
                    return JSONResponse(
                        status_code=401,
                        content={"error": "invalid_password", "message": "当前密码错误"},
                    )
                clear_rate_limit(ip)
    else:
        # target_enabled is False here: caller wants to disable auth.
        # High-risk action: require current admin password re-authentication even when
        # the request carries a cryptographically valid session cookie. A leaked session
        # cookie must never be enough to flip the system into an unauthenticated state
        # (CSRF / session-hijacking hardening for Issue #1970).
        if current_enabled:
            if not current_password:
                return JSONResponse(
                    status_code=400,
                    content={"error": "current_required", "message": "关闭认证前请输入当前密码"},
                )
            ip = get_client_ip(request)
            if not check_rate_limit(ip):
                return JSONResponse(
                    status_code=429,
                    content={
                        "error": "rate_limited",
                        "message": "Too many failed attempts. Please try again later.",
                    },
                )
            if not verify_stored_password(current_password):
                record_login_failure(ip)
                return JSONResponse(
                    status_code=401,
                    content={"error": "invalid_password", "message": "当前密码错误"},
                )
            clear_rate_limit(ip)

    if target_enabled != current_enabled:
        if not _apply_auth_enabled(target_enabled, request=request):
            return JSONResponse(
                status_code=500,
                content={"error": "internal_error", "message": "Failed to update auth settings"},
            )
        if not rotate_session_secret():
            rollback_ok = _apply_auth_enabled(current_enabled, request=request)
            if not rollback_ok:
                logger.error("Failed to roll back auth state after session secret rotation failure")
            return JSONResponse(
                status_code=500,
                content={"error": "internal_error", "message": "Failed to rotate session secret"},
            )
    else:
        if not _apply_auth_enabled(target_enabled, request=request):
            return JSONResponse(
                status_code=500,
                content={"error": "internal_error", "message": "Failed to update auth settings"},
            )

    if target_enabled:
        session_val = create_session()
        if not session_val:
            rollback_ok = _apply_auth_enabled(current_enabled, request=request)
            if not rollback_ok:
                logger.error("Failed to roll back auth state after session creation failure")
            return JSONResponse(
                status_code=500,
                content={"error": "internal_error", "message": "Failed to create session"},
            )
        # We manually set loggedIn=True because the cookie is being set in this response
        # and won't be visible in request.cookies until the NEXT request.
        content = _get_auth_status_dict(request)
        content["loggedIn"] = True
        resp = JSONResponse(content=content)
        _set_session_cookie(resp, session_val, request)
        return resp

    resp = JSONResponse(content=_get_auth_status_dict(request))
    resp.delete_cookie(key=COOKIE_NAME, path="/")
    return resp



@router.post(
    "/login",
    summary="Login or set initial password",
    description="Verify password and set session cookie. If password not set yet, accepts password+passwordConfirm.",
)
async def auth_login(request: Request, body: LoginRequest):
    """Verify password or set initial password, set cookie on success. Returns 401 or 429 on failure."""
    if saas_enabled():
        ip = get_client_ip(request)
        if not check_rate_limit(ip):
            return JSONResponse(status_code=429, content={
                "error": "rate_limited", "message": "Too many failed attempts. Please try again later.",
            })
        try:
            user, raw_session = create_saas_session(body.email or "", body.password)
        except PermissionError as exc:
            record_login_failure(ip)
            return JSONResponse(status_code=403, content={"error": "email_unverified", "message": str(exc)})
        except ValueError as exc:
            record_login_failure(ip)
            return JSONResponse(status_code=401, content={"error": "invalid_credentials", "message": str(exc)})
        clear_rate_limit(ip)
        response = JSONResponse(content={
            "ok": True, "user": {"id": user.id, "email": user.email, "role": user.role},
        })
        _saas_cookie(response, raw_session, request)
        return response
    if not is_auth_enabled():
        return JSONResponse(
            status_code=400,
            content={"error": "auth_disabled", "message": "Authentication is not configured"},
        )

    password = (body.password or "").strip()
    if not password:
        return JSONResponse(
            status_code=400,
            content={"error": "password_required", "message": "请输入密码"},
        )

    ip = get_client_ip(request)
    if not check_rate_limit(ip):
        return JSONResponse(
            status_code=429,
            content={
                "error": "rate_limited",
                "message": "Too many failed attempts. Please try again later.",
            },
        )

    password_set = is_password_set()

    if not password_set:
        # First-time setup: require passwordConfirm
        confirm = (body.password_confirm or "").strip()
        if password != confirm:
            record_login_failure(ip)
            return JSONResponse(
                status_code=400,
                content={"error": "password_mismatch", "message": "Passwords do not match"},
            )
        err = set_initial_password(password)
        if err:
            record_login_failure(ip)
            return JSONResponse(
                status_code=400,
                content={"error": "invalid_password", "message": err},
            )
    else:
        if not verify_password(password):
            record_login_failure(ip)
            return JSONResponse(
                status_code=401,
                content={"error": "invalid_password", "message": "密码错误"},
            )

    clear_rate_limit(ip)
    session_val = create_session()
    if not session_val:
        return JSONResponse(
            status_code=500,
            content={"error": "internal_error", "message": "Failed to create session"},
        )

    resp = JSONResponse(content={"ok": True})
    _set_session_cookie(resp, session_val, request)
    return resp


@router.post(
    "/change-password",
    summary="Change password",
    description="Change password. Requires valid session.",
)
async def auth_change_password(body: ChangePasswordRequest, request: Request = None):
    """Change password. Requires login."""
    if saas_enabled():
        user = getattr(getattr(request, "state", None), "saas_user", None)
        if user is None:
            return JSONResponse(status_code=401, content={"error": "unauthorized", "message": "Login required"})
        try:
            current = (body.current_password or "").strip()
            new_password = (body.new_password or "").strip()
            if new_password != (body.new_password_confirm or "").strip():
                return JSONResponse(status_code=400, content={"error": "password_mismatch", "message": "Passwords do not match"})
            from src.storage import DatabaseManager, SaaSUser
            from sqlalchemy import select
            with DatabaseManager.get_instance().get_session() as session:
                account = session.execute(select(SaaSUser).where(SaaSUser.id == user.id)).scalar_one_or_none()
                if account is None or not verify_saas_password(current, account.password_hash):
                    return JSONResponse(status_code=401, content={"error": "invalid_password", "message": "Current password is incorrect"})
                if len(new_password) < 10:
                    return JSONResponse(status_code=400, content={"error": "invalid_password", "message": "Password must be at least 10 characters"})
                account.password_hash = hash_saas_password(new_password)
                from src.storage import SaaSSession
                session.query(SaaSSession).filter_by(user_id=user.id).delete(synchronize_session=False)
                session.commit()
            response = Response(status_code=204)
            response.delete_cookie(key=SAAS_COOKIE_NAME, path="/")
            return response
        except Exception as exc:
            logger.error("Failed to change SaaS account password: %s", exc)
            return JSONResponse(status_code=500, content={"error": "internal_error", "message": "Password change failed"})
    if not is_password_changeable():
        return JSONResponse(
            status_code=400,
            content={"error": "not_changeable", "message": "Password cannot be changed via web"},
        )

    current = (body.current_password or "").strip()
    new_pwd = (body.new_password or "").strip()
    new_confirm = (body.new_password_confirm or "").strip()

    if not current:
        return JSONResponse(
            status_code=400,
            content={"error": "current_required", "message": "请输入当前密码"},
        )
    if new_pwd != new_confirm:
        return JSONResponse(
            status_code=400,
            content={"error": "password_mismatch", "message": "两次输入的新密码不一致"},
        )

    err = change_password(current, new_pwd)
    if err:
        return JSONResponse(
            status_code=400,
            content={"error": "invalid_password", "message": err},
        )
    return Response(status_code=204)


@router.post(
    "/logout",
    summary="Logout",
    description="Clear session cookie.",
)
async def auth_logout(request: Request):
    """Clear session cookie."""
    if saas_enabled():
        delete_saas_session(request.cookies.get(SAAS_COOKIE_NAME))
        resp = Response(status_code=204)
        resp.delete_cookie(key=SAAS_COOKIE_NAME, path="/")
        return resp
    if is_auth_enabled() and not rotate_session_secret():
        return JSONResponse(
            status_code=500,
            content={"error": "internal_error", "message": "Failed to invalidate session"},
        )
    resp = Response(status_code=204)
    resp.delete_cookie(key=COOKIE_NAME, path="/")
    return resp
