"""SaaS identity, subscription, and request-scope helpers."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
import re
import secrets
import uuid
from copy import copy

from fastapi import HTTPException
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session, with_loader_criteria

from src.storage import (
    SaaSSession,
    SaaSToken,
    SaaSUser,
    SubscriptionPlan,
    UsageReservation,
    UserSubscription,
    DatabaseManager,
)

SAAS_COOKIE_NAME = "dsa_saas_session"
SAAS_SESSION_MAX_AGE_SECONDS = 60 * 60 * 24 * 14
DEFAULT_MONTHLY_TOKEN_LIMIT = 100_000
DEFAULT_MAX_CONCURRENT_TASKS = 1
USAGE_RESERVATION_TOKENS = 20_000
_EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

_CURRENT_USER_ID: ContextVar[str | None] = ContextVar("dsa_saas_user_id", default=None)
_CURRENT_USER_IS_ADMIN: ContextVar[bool] = ContextVar("dsa_saas_user_is_admin", default=False)
_BYPASS_TENANT_FILTER: ContextVar[bool] = ContextVar("dsa_saas_admin_filter_bypass", default=False)
_CURRENT_USAGE_RESERVATION: ContextVar[str | None] = ContextVar("dsa_saas_usage_reservation", default=None)

_NOTIFICATION_CONFIG_KEYS = frozenset({
    "WECHAT_WEBHOOK_URL", "FEISHU_WEBHOOK_URL", "FEISHU_WEBHOOK_SECRET", "FEISHU_WEBHOOK_KEYWORD",
    "DINGTALK_WEBHOOK_URL", "DINGTALK_SECRET", "FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_CHAT_ID",
    "FEISHU_RECEIVE_ID_TYPE", "FEISHU_DOMAIN",
    "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_MESSAGE_THREAD_ID", "EMAIL_SENDER", "EMAIL_SENDER_NAME",
    "EMAIL_PASSWORD", "EMAIL_RECEIVERS", "PUSHOVER_USER_KEY", "PUSHOVER_API_TOKEN", "NTFY_URL", "NTFY_TOKEN",
    "GOTIFY_URL", "GOTIFY_TOKEN", "PUSHPLUS_TOKEN", "PUSHPLUS_TOPIC", "SERVERCHAN3_SENDKEY",
    "CUSTOM_WEBHOOK_URLS", "CUSTOM_WEBHOOK_BEARER_TOKEN", "CUSTOM_WEBHOOK_BODY_TEMPLATE", "WEBHOOK_VERIFY_SSL",
    "DISCORD_BOT_TOKEN", "DISCORD_MAIN_CHANNEL_ID", "DISCORD_WEBHOOK_URL", "SLACK_WEBHOOK_URL", "SLACK_BOT_TOKEN",
    "SLACK_CHANNEL_ID", "ASTRBOT_URL", "ASTRBOT_TOKEN", "WECOM_AIBOT_ENABLED", "WECOM_AIBOT_BOT_ID",
    "WECOM_AIBOT_SECRET", "WECOM_AIBOT_REPLY_STREAM", "WECOM_AIBOT_PUSH_ENABLED", "WECOM_AIBOT_PUSH_CHAT_ID",
    "NOTIFICATION_REPORT_CHANNELS", "NOTIFICATION_ALERT_CHANNELS",
    "NOTIFICATION_SYSTEM_ERROR_CHANNELS", "NOTIFICATION_TRADING_SIGNAL_CHANNELS", "TRADING_SIGNALS_ENABLED", "NOTIFICATION_DEDUP_TTL_SECONDS", "NOTIFICATION_COOLDOWN_SECONDS",
    "NOTIFICATION_QUIET_HOURS", "NOTIFICATION_TIMEZONE", "NOTIFICATION_MIN_SEVERITY", "NOTIFICATION_DAILY_DIGEST_ENABLED",
    "SINGLE_STOCK_NOTIFY", "REPORT_TYPE", "REPORT_LANGUAGE", "REPORT_SUMMARY_ONLY", "REPORT_SHOW_LLM_MODEL",
    "MARKDOWN_TO_IMAGE_CHANNELS", "MARKDOWN_TO_IMAGE_MAX_CHARS", "FEISHU_MAX_BYTES", "FEISHU_SEND_AS_FILE",
    "WECHAT_MAX_BYTES", "WECHAT_MSG_TYPE", "DISCORD_MAX_WORDS", "MERGE_EMAIL_NOTIFICATION",
})
_NOTIFICATION_SECRET_KEY_PARTS = ("TOKEN", "SECRET", "PASSWORD", "SENDKEY", "BEARER", "API_KEY", "WEBHOOK_URL")
_NOTIFICATION_CHANNEL_KEYS = frozenset({
    key for key in _NOTIFICATION_CONFIG_KEYS
    if key not in {
        "REPORT_TYPE", "REPORT_LANGUAGE", "REPORT_SUMMARY_ONLY", "REPORT_SHOW_LLM_MODEL",
        "MARKDOWN_TO_IMAGE_MAX_CHARS", "FEISHU_MAX_BYTES", "WECHAT_MAX_BYTES", "DISCORD_MAX_WORDS",
        "MERGE_EMAIL_NOTIFICATION", "SINGLE_STOCK_NOTIFY",
    }
})


def _notification_key_to_attr(key: str) -> str:
    return key.strip().lower()


def _load_user_notification_values(user_id: str | None = None) -> dict[str, object]:
    if not saas_enabled():
        return {}
    owner_id = user_id or current_user_id()
    if not owner_id:
        return {}
    db = DatabaseManager.get_instance()
    with admin_filter_bypass_context(), db.get_session() as session:
        user = session.get(SaaSUser, owner_id)
        if user is None:
            return {}
        try:
            payload = json.loads(user.notification_config or "{}")
        except (TypeError, ValueError):
            return {}
    return {str(key).upper(): value for key, value in payload.items() if str(key).upper() in _NOTIFICATION_CONFIG_KEYS}


def _is_admin_account(user_id: str | None) -> bool:
    if not user_id:
        return False
    if user_id == current_user_id() and current_user_is_admin():
        return True
    db = DatabaseManager.get_instance()
    with admin_filter_bypass_context(), db.get_session() as session:
        user = session.get(SaaSUser, user_id)
        return bool(user is not None and user.is_active and user.role == "admin")


def get_effective_notification_config(base_config=None):
    """Return config with the current SaaS account's notification settings applied.

    Each SaaS account gets an isolated notification namespace.  This keeps
    credentials and destinations from leaking between accounts.
    """
    if not saas_enabled() or current_user_id() is None:
        return base_config
    from src.config import get_config
    from src.notification_routing import parse_notification_route_channels
    stored_values = _load_user_notification_values()
    # The SaaS administrator owns the global system configuration. Preserve it
    # until the administrator explicitly saves account-level channels.
    if _is_admin_account(current_user_id()) and not stored_values:
        return base_config
    config = copy(base_config or get_config())
    # Every SaaS account has its own notification namespace. Clear the
    # process-level destinations before applying the account values so an
    # account never receives another account's credentials or messages.
    for raw_key in _NOTIFICATION_CHANNEL_KEYS:
        attr = _notification_key_to_attr(raw_key)
        current = getattr(config, attr, None)
        if isinstance(current, list):
            setattr(config, attr, [])
        elif isinstance(current, bool):
            setattr(config, attr, False)
        elif isinstance(current, int):
            setattr(config, attr, 0)
        else:
            setattr(config, attr, "")

    list_fields = {
        "EMAIL_RECEIVERS", "CUSTOM_WEBHOOK_URLS", "MARKDOWN_TO_IMAGE_CHANNELS",
    }
    route_fields = {
        "NOTIFICATION_REPORT_CHANNELS", "NOTIFICATION_ALERT_CHANNELS",
        "NOTIFICATION_SYSTEM_ERROR_CHANNELS", "NOTIFICATION_TRADING_SIGNAL_CHANNELS",
    }
    bool_fields = {
        "WEBHOOK_VERIFY_SSL", "NOTIFICATION_DAILY_DIGEST_ENABLED", "SINGLE_STOCK_NOTIFY",
        "REPORT_SUMMARY_ONLY", "REPORT_SHOW_LLM_MODEL", "FEISHU_SEND_AS_FILE", "WECOM_AIBOT_ENABLED",
        "WECOM_AIBOT_REPLY_STREAM", "WECOM_AIBOT_PUSH_ENABLED",
        "TRADING_SIGNALS_ENABLED",
    }
    int_fields = {
        "NOTIFICATION_DEDUP_TTL_SECONDS", "NOTIFICATION_COOLDOWN_SECONDS",
        "MARKDOWN_TO_IMAGE_MAX_CHARS", "FEISHU_MAX_BYTES", "WECHAT_MAX_BYTES",
        "DISCORD_MAX_WORDS",
    }
    for key, value in stored_values.items():
        if key in list_fields:
            parsed = value if isinstance(value, list) else str(value or "").split(",")
            value = [str(item).strip() for item in parsed if str(item).strip()]
        elif key in route_fields:
            value = parse_notification_route_channels(str(value or ""))
        elif key in bool_fields:
            value = str(value).strip().lower() in {"1", "true", "yes", "on"}
        elif key in int_fields:
            try:
                value = int(str(value).strip())
            except (TypeError, ValueError):
                continue
        setattr(config, _notification_key_to_attr(key), value)
    return config


def get_notification_config_for_user(user_id: str | None = None) -> dict[str, object]:
    values = _load_user_notification_values(user_id)
    result: dict[str, object] = {}
    for key, value in values.items():
        if any(part in key for part in _NOTIFICATION_SECRET_KEY_PARTS) and value:
            result[key] = "******"
        else:
            result[key] = value
    return result


def update_notification_config(user_id: str, values: dict[str, object]) -> dict[str, object]:
    if not user_id:
        raise ValueError("Login required")
    normalized: dict[str, object] = {}
    for raw_key, value in (values or {}).items():
        key = str(raw_key).strip().upper()
        if key not in _NOTIFICATION_CONFIG_KEYS:
            raise ValueError(f"Unsupported notification setting: {key}")
        if isinstance(value, (dict, list)):
            normalized[key] = ",".join(str(item).strip() for item in value if str(item).strip())
        elif value is None:
            normalized[key] = ""
        else:
            normalized[key] = str(value).strip()
    db = DatabaseManager.get_instance()
    with admin_filter_bypass_context(), db.get_session() as session:
        user = session.get(SaaSUser, user_id)
        if user is None:
            raise ValueError("User not found")
        existing = _load_user_notification_values(user_id)
        for key, value in normalized.items():
            if value == "******":
                continue
            existing[key] = value
        user.notification_config = json.dumps(existing, ensure_ascii=False)
        user.updated_at = _utcnow()
        session.commit()
    return get_notification_config_for_user(user_id)


def saas_enabled() -> bool:
    return os.getenv("SAAS_MODE", "false").strip().lower() in {"true", "1", "yes"}


def current_user_is_admin() -> bool:
    return _CURRENT_USER_IS_ADMIN.get()


def current_user_id() -> str | None:
    return _CURRENT_USER_ID.get()


def set_current_user(user_id: str | None, *, is_admin: bool = False) -> tuple[Token, Token]:
    return _CURRENT_USER_ID.set(user_id), _CURRENT_USER_IS_ADMIN.set(bool(is_admin))


def reset_current_user(token: tuple[Token, Token] | Token) -> None:
    if isinstance(token, tuple):
        user_token, admin_token = token
        _CURRENT_USER_ID.reset(user_token)
        _CURRENT_USER_IS_ADMIN.reset(admin_token)
        return
    _CURRENT_USER_ID.reset(token)


def admin_filter_bypass() -> Token:
    return _BYPASS_TENANT_FILTER.set(True)


def reset_admin_filter_bypass(token: Token) -> None:
    _BYPASS_TENANT_FILTER.reset(token)


class admin_filter_bypass_context:
    def __enter__(self):
        self.token = admin_filter_bypass()
        return self

    def __exit__(self, exc_type, exc, traceback):
        reset_admin_filter_bypass(self.token)
        return False


@contextmanager
def tenant_filter_bypass_context():
    """Temporarily suppress tenant scoping for trusted shared/admin reads."""
    token = admin_filter_bypass()
    try:
        yield
    finally:
        reset_admin_filter_bypass(token)


def enable_admin_filter_bypass() -> Token:
    return admin_filter_bypass()


def disable_admin_filter_bypass(token: Token) -> None:
    reset_admin_filter_bypass(token)


def current_usage_reservation() -> str | None:
    return _CURRENT_USAGE_RESERVATION.get()


def set_usage_reservation(reservation_id: str | None) -> Token:
    return _CURRENT_USAGE_RESERVATION.set(reservation_id)


def reset_usage_reservation(token: Token) -> None:
    _CURRENT_USAGE_RESERVATION.reset(token)


@contextmanager
def usage_reservation_context(user_id: str | None, task_id: str | None = None):
    """Reserve one request's model budget and expose it to usage recording."""
    if not saas_enabled() or not user_id:
        yield None
        return

    reservation_id = reserve_usage(user_id, task_id or str(uuid.uuid4()))
    user_token = set_current_user(user_id)
    reservation_token = set_usage_reservation(reservation_id)
    status = "completed"
    try:
        yield reservation_id
    except BaseException:
        status = "failed"
        raise
    finally:
        reset_usage_reservation(reservation_token)
        reset_current_user(user_token)
        release_usage(reservation_id, status=status)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _password_hash(password: str, salt: bytes | None = None) -> str:
    actual_salt = salt or secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), actual_salt, 310_000)
    return f"{actual_salt.hex()}:{derived.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        salt_hex, expected_hex = encoded.split(":", 1)
        return hmac.compare_digest(_password_hash(password, bytes.fromhex(salt_hex)), f"{salt_hex}:{expected_hex}")
    except (ValueError, TypeError):
        return False


def _token_hash(token: str) -> str:
    secret = os.getenv("SAAS_TOKEN_SECRET", "").strip()
    if len(secret) < 32:
        raise RuntimeError("SAAS_TOKEN_SECRET must contain at least 32 characters")
    return hmac.new(secret.encode("utf-8"), token.encode("utf-8"), hashlib.sha256).hexdigest()


def validate_saas_configuration() -> None:
    """Fail early when SaaS is enabled without a stable token secret."""
    secret = os.getenv("SAAS_TOKEN_SECRET", "").strip()
    if len(secret) < 32:
        raise ValueError("SAAS_TOKEN_SECRET must contain at least 32 characters")


def ensure_default_plan() -> None:
    db = DatabaseManager.get_instance()
    with admin_filter_bypass_context(), db.get_session() as session:
        if db._is_sqlite_engine:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        plan = session.execute(select(SubscriptionPlan).where(SubscriptionPlan.name == "Free")).scalar_one_or_none()
        if plan is None:
            session.add(SubscriptionPlan(
                id=str(uuid.uuid4()), name="Free", monthly_token_limit=DEFAULT_MONTHLY_TOKEN_LIMIT,
                max_concurrent_tasks=DEFAULT_MAX_CONCURRENT_TASKS, is_active=True,
            ))
            session.commit()


def _user_dict(user: SaaSUser) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "role": user.role,
        "isActive": bool(user.is_active),
        "emailVerified": user.email_verified_at is not None,
    }


def register_user(email: str, password: str) -> tuple[SaaSUser, str]:
    validate_saas_configuration()
    normalized_email = email.strip().lower()
    if not _EMAIL_PATTERN.fullmatch(normalized_email) or len(normalized_email) > 320:
        raise ValueError("A valid email address is required")
    if len(password) < 10:
        raise ValueError("Password must be at least 10 characters")
    ensure_default_plan()
    db = DatabaseManager.get_instance()
    with db.get_session() as session:
        if db._is_sqlite_engine:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        existing = session.execute(select(SaaSUser).where(SaaSUser.email == normalized_email)).scalar_one_or_none()
        if existing:
            raise ValueError("An account with this email already exists")
        user = SaaSUser(
            id=str(uuid.uuid4()),
            email=normalized_email,
            password_hash=_password_hash(password),
            role="user",
            is_active=True,
        )
        session.add(user)
        session.flush()
        plan = session.execute(select(SubscriptionPlan).where(SubscriptionPlan.name == "Free")).scalar_one_or_none()
        if plan is None:
            plan = SubscriptionPlan(
                id=str(uuid.uuid4()),
                name="Free",
                monthly_token_limit=DEFAULT_MONTHLY_TOKEN_LIMIT,
                max_concurrent_tasks=DEFAULT_MAX_CONCURRENT_TASKS,
                is_active=True,
            )
            session.add(plan)
            session.flush()
        now = _utcnow()
        subscription = UserSubscription(
            id=str(uuid.uuid4()), user_id=user.id, plan_id=plan.id, status="pending_verification",
            period_start=now, period_end=now + timedelta(days=3650),
        )
        raw_token = secrets.token_urlsafe(32)
        token = SaaSToken(
            token_hash=_token_hash(raw_token), user_id=user.id, purpose="verify_email",
            expires_at=now + timedelta(hours=24),
        )
        session.add_all([subscription, token])
        user_payload = {"id": user.id, "email": user.email, "role": user.role,
                        "is_active": user.is_active, "email_verified_at": user.email_verified_at,
                        "password_hash": user.password_hash}
        session.commit()
        return SaaSUser(**user_payload), raw_token


def create_session(email: str, password: str) -> tuple[SaaSUser, str]:
    validate_saas_configuration()
    db = DatabaseManager.get_instance()
    with db.get_session() as session:
        user = session.execute(select(SaaSUser).where(SaaSUser.email == email.strip().lower())).scalar_one_or_none()
        if user is None or not user.is_active or not verify_password(password, user.password_hash):
            raise ValueError("Email or password is incorrect")
        if user.email_verified_at is None:
            raise PermissionError("Verify your email address before signing in")
        raw_session = secrets.token_urlsafe(32)
        session.add(SaaSSession(
            id=_token_hash(raw_session), user_id=user.id,
            expires_at=_utcnow() + timedelta(seconds=SAAS_SESSION_MAX_AGE_SECONDS),
        ))
        # Return a detached value object. The session context closes before the
        # caller serializes the user, so returning the ORM instance directly
        # would raise DetachedInstanceError when attributes are accessed.
        user_payload = {
            "id": user.id,
            "email": user.email,
            "password_hash": user.password_hash,
            "role": user.role,
            "is_active": user.is_active,
            "email_verified_at": user.email_verified_at,
        }
        session.commit()
        return SaaSUser(**user_payload), raw_session


def get_session_user(raw_session: str | None) -> SaaSUser | None:
    if not raw_session:
        return None
    db = DatabaseManager.get_instance()
    now = _utcnow()
    token_hash = _token_hash(raw_session)
    with db.get_session() as session:
        record = session.execute(select(SaaSSession).where(
            SaaSSession.id == token_hash, SaaSSession.expires_at > now,
        )).scalar_one_or_none()
        if record is None:
            return None
        user = session.get(SaaSUser, record.user_id)
        if user is None or not user.is_active:
            return None
        return SaaSUser(
            id=user.id, email=user.email, password_hash=user.password_hash,
            role=user.role, is_active=user.is_active,
            email_verified_at=user.email_verified_at,
        )


def delete_session(raw_session: str | None) -> None:
    if not raw_session:
        return
    db = DatabaseManager.get_instance()
    with db.get_session() as session:
        record = session.get(SaaSSession, _token_hash(raw_session))
        if record is not None:
            session.delete(record)
            session.commit()


def consume_token(raw_token: str, purpose: str, new_password: str | None = None) -> None:
    db = DatabaseManager.get_instance()
    now = _utcnow()
    with admin_filter_bypass_context(), db.get_session() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE") if db._is_sqlite_engine else None
        token = session.get(SaaSToken, _token_hash(raw_token))
        if token is None or token.purpose != purpose or token.expires_at <= now:
            raise ValueError("This link is invalid or expired")
        user = session.get(SaaSUser, token.user_id)
        if user is None or not user.is_active:
            raise ValueError("This link is invalid or expired")
        if purpose == "verify_email":
            user.email_verified_at = now
            subscription = session.execute(select(UserSubscription).where(
                UserSubscription.user_id == user.id,
                UserSubscription.status == "pending_verification",
            )).scalar_one_or_none()
            if subscription is not None:
                subscription.status = "active"
        elif purpose == "reset_password" and new_password is not None:
            if len(new_password) < 10:
                raise ValueError("Password must be at least 10 characters")
            user.password_hash = _password_hash(new_password)
            session.query(SaaSSession).filter(SaaSSession.user_id == user.id).delete(synchronize_session=False)
        session.delete(token)
        session.commit()


def create_one_time_token(user_id: str, purpose: str) -> str:
    validate_saas_configuration()
    raw_token = secrets.token_urlsafe(32)
    db = DatabaseManager.get_instance()
    now = _utcnow()
    with admin_filter_bypass_context(), db.get_session() as session:
        session.add(SaaSToken(
            token_hash=_token_hash(raw_token), user_id=user_id, purpose=purpose,
            expires_at=now + timedelta(hours=1),
        ))
        session.commit()
    return raw_token


def send_account_email(email: str, *, subject: str, message: str) -> None:
    from src.config import get_config
    from src.notification_sender.email_sender import EmailSender

    sender = EmailSender(get_config())
    if not sender.send_to_email(message, subject=subject, receivers=[email]):
        raise RuntimeError("Account email delivery failed")


def ensure_first_admin(email: str, password: str) -> SaaSUser:
    validate_saas_configuration()
    normalized_email = email.strip().lower()
    if not _EMAIL_PATTERN.fullmatch(normalized_email) or len(normalized_email) > 320 or len(password) < 10:
        raise ValueError("A valid email and a password of at least 10 characters are required")
    db = DatabaseManager.get_instance()
    with admin_filter_bypass_context(), db.get_session() as session:
        if db._is_sqlite_engine:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        if session.execute(select(SaaSUser.id).where(SaaSUser.role == "admin")).first():
            raise ValueError("A SaaS administrator already exists")
        user = SaaSUser(
            id=str(uuid.uuid4()), email=normalized_email, password_hash=_password_hash(password),
            role="admin", is_active=True, email_verified_at=_utcnow(),
        )
        session.add(user)
        if session.execute(select(SubscriptionPlan.id).where(SubscriptionPlan.name == "Free")).scalar_one_or_none() is None:
            session.add(SubscriptionPlan(
                id=str(uuid.uuid4()), name="Free", monthly_token_limit=DEFAULT_MONTHLY_TOKEN_LIMIT,
                max_concurrent_tasks=DEFAULT_MAX_CONCURRENT_TASKS, is_active=True,
            ))
        session.flush()
        plan = session.execute(select(SubscriptionPlan).where(SubscriptionPlan.name == "Free")).scalar_one()
        now = _utcnow()
        session.add(UserSubscription(
            id=str(uuid.uuid4()), user_id=user.id, plan_id=plan.id, status="active",
            period_start=now, period_end=now + timedelta(days=3650),
        ))
        user_payload = {"id": user.id, "email": user.email, "role": user.role,
                        "is_active": user.is_active, "email_verified_at": user.email_verified_at,
                        "password_hash": user.password_hash}
        session.commit()
    backfill_legacy_user_data(user_payload["id"])
    return SaaSUser(**user_payload)


def backfill_legacy_user_data(user_id: str) -> int:
    """Assign existing self-hosted records to the first SaaS administrator."""
    from src.storage import (
        AgentProviderTurn, AlertCooldownRecord, AlertNotificationRecord, AlertRuleRecord,
        AlertTriggerRecord, AnalysisHistory, BacktestResult, BacktestSummary,
        ConversationMessage, ConversationSessionState, ConversationSummary,
        DecisionSignalFeedbackRecord, DecisionSignalOutcomeRecord, DecisionSignalRecord,
        LLMUsage, PortfolioAccount, ScreeningRun, SkillOpinionOutcomeRecord,
        SkillOpinionSampleRecord,
    )

    models = (
        AgentProviderTurn, AlertCooldownRecord, AlertNotificationRecord, AlertRuleRecord,
        AlertTriggerRecord, AnalysisHistory, BacktestResult, BacktestSummary,
        ConversationMessage, ConversationSessionState, ConversationSummary,
        DecisionSignalFeedbackRecord, DecisionSignalOutcomeRecord, DecisionSignalRecord,
        LLMUsage, PortfolioAccount, ScreeningRun, SkillOpinionOutcomeRecord,
        SkillOpinionSampleRecord,
    )
    db = DatabaseManager.get_instance()
    updated = 0
    with admin_filter_bypass_context(), db.get_session() as session:
        for model in models:
            updated += session.query(model).filter(model.user_id.is_(None)).update(
                {model.user_id: user_id}, synchronize_session=False,
            )
        session.query(PortfolioAccount).filter(
            PortfolioAccount.user_id == user_id,
        ).update({PortfolioAccount.owner_id: user_id}, synchronize_session=False)
        session.commit()
    return updated


def get_subscription_status(user_id: str) -> dict | None:
    db = DatabaseManager.get_instance()
    now = _utcnow()
    with db.get_session() as session:
        row = session.execute(
            select(UserSubscription, SubscriptionPlan)
            .join(SubscriptionPlan, SubscriptionPlan.id == UserSubscription.plan_id)
            .where(UserSubscription.user_id == user_id)
            .order_by(UserSubscription.created_at.desc())
            .limit(1)
        ).first()
        if row is None:
            return None
        subscription, plan = row
        period_start = subscription.period_start
        period_end = subscription.period_end
        if subscription.status == "active" and period_start <= now < period_end:
            from calendar import monthrange
            elapsed_months = (now.year - period_start.year) * 12 + now.month - period_start.month
            while True:
                usage_start_month = period_start.month - 1 + elapsed_months
                usage_start_year = period_start.year + usage_start_month // 12
                usage_start_month = usage_start_month % 12 + 1
                usage_start = period_start.replace(
                    year=usage_start_year,
                    month=usage_start_month,
                    day=min(period_start.day, monthrange(usage_start_year, usage_start_month)[1]),
                )
                if usage_start <= now:
                    break
                elapsed_months -= 1
        else:
            usage_start = period_start
        return {
            "status": subscription.status,
            "plan": plan.name,
            "monthlyTokenLimit": plan.monthly_token_limit,
            "maxConcurrentTasks": plan.max_concurrent_tasks,
            "periodStart": subscription.period_start.isoformat(),
            "periodEnd": subscription.period_end.isoformat(),
            "usagePeriodStart": usage_start.isoformat(),
            "isActive": subscription.status == "active" and subscription.period_start <= now < subscription.period_end,
        }


def require_active_subscription(user_id: str) -> dict:
    if _is_admin_account(user_id):
        return {"isActive": True, "unlimited": True}
    subscription = get_subscription_status(user_id)
    if not subscription or not subscription["isActive"]:
        raise HTTPException(status_code=403, detail={
            "error": "subscription_inactive", "message": "An active subscription is required",
        })
    return subscription


def get_concurrent_task_limit(user_id: str) -> int:
    db = DatabaseManager.get_instance()
    with db.get_session() as session:
        row = session.execute(
            select(UserSubscription, SubscriptionPlan)
            .join(SubscriptionPlan, SubscriptionPlan.id == UserSubscription.plan_id)
            .where(
                UserSubscription.user_id == user_id,
                UserSubscription.status == "active",
                UserSubscription.period_start <= _utcnow(),
                UserSubscription.period_end > _utcnow(),
            )
            .order_by(UserSubscription.created_at.desc()).limit(1)
        ).first()
        return row[1].max_concurrent_tasks if row else 0


def reserve_usage(user_id: str, task_id: str, reserved_tokens: int = USAGE_RESERVATION_TOKENS) -> str | None:
    if _is_admin_account(user_id):
        return None
    db = DatabaseManager.get_instance()
    now = _utcnow()
    with db.get_session() as session:
        if db._is_sqlite_engine:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        joined = session.execute(
            select(UserSubscription, SubscriptionPlan)
            .join(SubscriptionPlan, SubscriptionPlan.id == UserSubscription.plan_id)
            .where(
                UserSubscription.user_id == user_id,
                UserSubscription.status == "active",
                UserSubscription.period_start <= now,
                UserSubscription.period_end > now,
            )
            .order_by(UserSubscription.created_at.desc()).limit(1)
        ).first()
        if joined is None:
            raise HTTPException(status_code=403, detail={
                "error": "subscription_inactive", "message": "An active subscription is required",
            })
        subscription, plan = joined
        if subscription.period_start > now or subscription.period_end <= now:
            raise HTTPException(status_code=403, detail={
                "error": "subscription_inactive", "message": "The subscription period has ended",
            })
        period_start = subscription.period_start
        from calendar import monthrange
        elapsed_months = (now.year - period_start.year) * 12 + now.month - period_start.month
        usage_period_start = period_start
        while elapsed_months >= 0:
            month_index = period_start.month - 1 + elapsed_months
            period_year = period_start.year + month_index // 12
            period_month = month_index % 12 + 1
            candidate = period_start.replace(
                year=period_year,
                month=period_month,
                day=min(period_start.day, monthrange(period_year, period_month)[1]),
            )
            if candidate <= now:
                usage_period_start = candidate
                break
            elapsed_months -= 1
        reserved_tokens = min(max(1, int(reserved_tokens)), plan.monthly_token_limit)
        active_reservations = session.execute(select(func.count(UsageReservation.id)).where(
            UsageReservation.user_id == user_id,
            UsageReservation.status == "active",
            UsageReservation.period_start == usage_period_start,
        )).scalar_one()
        if int(active_reservations or 0) >= plan.max_concurrent_tasks:
            raise HTTPException(status_code=429, detail={
                "error": "concurrency_limit_exceeded", "message": "The plan's active task limit has been reached",
            })
        period_tokens = _used_tokens(session, user_id, usage_period_start)
        reserved = session.execute(select(func.coalesce(func.sum(UsageReservation.reserved_tokens), 0)).where(
            UsageReservation.user_id == user_id, UsageReservation.status == "active",
            UsageReservation.period_start == usage_period_start,
        )).scalar_one()
        if int(period_tokens or 0) + int(reserved or 0) + reserved_tokens > plan.monthly_token_limit:
            raise HTTPException(status_code=429, detail={
                "error": "usage_limit_exceeded", "message": "Monthly model usage limit reached",
            })
        reservation = UsageReservation(
            id=str(uuid.uuid4()), user_id=user_id, task_id=task_id,
            period_start=usage_period_start, reserved_tokens=reserved_tokens,
            status="active",
        )
        session.add(reservation)
        session.commit()
        return reservation.id


def release_usage(reservation_id: str | None, *, status: str = "released") -> None:
    if not reservation_id:
        return
    db = DatabaseManager.get_instance()
    with db.get_session() as session:
        reservation = session.get(UsageReservation, reservation_id)
        if reservation is not None and reservation.status == "active":
            reservation.status = status
            session.commit()


def consume_usage(reservation_id: str, tokens: int) -> None:
    db = DatabaseManager.get_instance()
    with db.get_session() as session:
        reservation = session.get(UsageReservation, reservation_id)
        if reservation is not None and reservation.status == "active":
            reservation.actual_tokens += max(0, tokens)
            reservation.reserved_tokens = max(0, reservation.reserved_tokens - max(0, tokens))
            session.commit()


def bind_reservation_task(reservation_id: str, task_id: str) -> None:
    db = DatabaseManager.get_instance()
    with db.get_session() as session:
        reservation = session.get(UsageReservation, reservation_id)
        if reservation is not None and reservation.status == "active":
            reservation.task_id = task_id
            session.commit()


def _used_tokens(session: Session, user_id: str, period_start: datetime) -> int:
    from src.storage import LLMUsage

    # Scope the aggregate to the quota owner even in a worker or an admin's request.
    statement = select(func.coalesce(func.sum(LLMUsage.total_tokens), 0)).where(
        LLMUsage.user_id == user_id,
        LLMUsage.called_at >= period_start,
    ).execution_options(saas_unscoped=True)
    return int(session.execute(statement).scalar_one())


def usage_summary(user_id: str) -> dict:
    unlimited = _is_admin_account(user_id)
    subscription = get_subscription_status(user_id)
    active = subscription is not None and subscription["isActive"]
    if not active and not unlimited:
        return {"usedTokens": 0, "reservedTokens": 0, "remainingTokens": 0,
                "monthlyTokenLimit": 0, "unlimited": False}
    period_start = (datetime.fromisoformat(subscription["usagePeriodStart"])
                    if active else _utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0))
    db = DatabaseManager.get_instance()
    with db.get_session() as session:
        used = _used_tokens(session, user_id, period_start)
        reserved = 0
        if not unlimited:
            reserved = session.execute(select(func.coalesce(func.sum(UsageReservation.reserved_tokens), 0)).where(
                UsageReservation.user_id == user_id,
                UsageReservation.status == "active",
                UsageReservation.period_start == period_start,
            )).scalar_one()
    limit = 0 if unlimited else subscription["monthlyTokenLimit"]
    return {
        "usedTokens": int(used or 0), "reservedTokens": int(reserved or 0),
        "remainingTokens": 0 if unlimited else max(0, limit - int(used or 0) - int(reserved or 0)),
        "monthlyTokenLimit": limit,
        "unlimited": unlimited,
    }


def assign_subscription(user_id: str, plan_id: str, days: int = 31) -> dict:
    db = DatabaseManager.get_instance()
    now = _utcnow()
    with admin_filter_bypass_context(), db.get_session() as session:
        user = session.get(SaaSUser, user_id)
        plan = session.get(SubscriptionPlan, plan_id)
        if user is None or plan is None or not plan.is_active:
            raise ValueError("User or active plan not found")
        for old in session.execute(select(UserSubscription).where(
            UserSubscription.user_id == user_id, UserSubscription.status == "active",
        )).scalars():
            old.status = "cancelled"
        row = UserSubscription(
            id=str(uuid.uuid4()), user_id=user_id, plan_id=plan_id,
            status="active", period_start=now, period_end=now + timedelta(days=days),
        )
        session.add(row)
        session.commit()
        return {"id": row.id, "userId": user_id, "planId": plan_id, "status": row.status,
                "periodStart": row.period_start.isoformat(), "periodEnd": row.period_end.isoformat()}


def admin_list_users(*, limit: int = 100, search: str | None = None) -> list[dict]:
    db = DatabaseManager.get_instance()
    with admin_filter_bypass_context(), db.get_session() as session:
        statement = select(SaaSUser).order_by(SaaSUser.created_at.desc()).limit(max(1, min(limit, 500)))
        if search:
            statement = statement.where(SaaSUser.email.contains(search.strip().lower()))
        users = session.execute(statement).scalars().all()
        return [_user_dict(user) for user in users]


def admin_set_user_active(user_id: str, active: bool) -> dict:
    db = DatabaseManager.get_instance()
    with admin_filter_bypass_context(), db.get_session() as session:
        user = session.get(SaaSUser, user_id)
        if user is None:
            raise ValueError("User not found")
        if user.role == "admin" and not active:
            admin_count = session.execute(select(func.count(SaaSUser.id)).where(
                SaaSUser.role == "admin", SaaSUser.is_active.is_(True),
            )).scalar_one()
            if admin_count <= 1:
                raise ValueError("The last active administrator cannot be disabled")
        user.is_active = active
        user.updated_at = _utcnow()
        if not active:
            session.query(SaaSSession).filter(SaaSSession.user_id == user_id).delete(synchronize_session=False)
        session.commit()
        return _user_dict(user)


def admin_list_plans() -> list[dict]:
    db = DatabaseManager.get_instance()
    with admin_filter_bypass_context(), db.get_session() as session:
        rows = session.execute(select(SubscriptionPlan).order_by(SubscriptionPlan.name)).scalars().all()
        return [{
            "id": row.id, "name": row.name,
            "monthlyTokenLimit": row.monthly_token_limit,
            "maxConcurrentTasks": row.max_concurrent_tasks,
            "isActive": row.is_active,
        } for row in rows]


def admin_create_plan(name: str, monthly_token_limit: int, max_concurrent_tasks: int) -> dict:
    if not name.strip() or monthly_token_limit < 1 or max_concurrent_tasks < 1:
        raise ValueError("Name, positive token limit and positive concurrency are required")
    db = DatabaseManager.get_instance()
    with admin_filter_bypass_context(), db.get_session() as session:
        normalized_name = name.strip()
        if session.execute(select(SubscriptionPlan.id).where(
            func.lower(SubscriptionPlan.name) == normalized_name.lower(),
        )).first():
            raise ValueError("A plan with this name already exists")
        row = SubscriptionPlan(
            id=str(uuid.uuid4()), name=normalized_name, monthly_token_limit=monthly_token_limit,
            max_concurrent_tasks=max_concurrent_tasks, is_active=True,
        )
        session.add(row)
        session.commit()
        return {"id": row.id, "name": row.name, "monthlyTokenLimit": row.monthly_token_limit,
                "maxConcurrentTasks": row.max_concurrent_tasks, "isActive": row.is_active}


@event.listens_for(Session, "do_orm_execute")
def _apply_saas_tenant_filter(execute_state) -> None:
    if (not saas_enabled() or execute_state.is_column_load or execute_state.is_relationship_load
            or execute_state.execution_options.get("saas_unscoped", False)):
        return
    user_id = current_user_id()
    if _BYPASS_TENANT_FILTER.get():
        return
    from src.storage import SaaSUserOwnedMixin
    scoped_user_id = user_id if user_id is not None else "__dsa_unauthenticated__"
    execute_state.statement = execute_state.statement.options(
        with_loader_criteria(
            SaaSUserOwnedMixin,
            lambda entity: entity.user_id == scoped_user_id,
            include_aliases=True,
        )
    )


@event.listens_for(Session, "before_flush")
def _apply_saas_tenant_owner(session: Session, _flush_context, _instances) -> None:
    if not saas_enabled():
        return
    user_id = current_user_id()
    if user_id is None or _BYPASS_TENANT_FILTER.get():
        return
    from src.storage import SaaSUserOwnedMixin
    for instance in session.new:
        if isinstance(instance, SaaSUserOwnedMixin):
            instance.user_id = user_id


def main() -> int:
    import argparse
    import getpass

    parser = argparse.ArgumentParser(description="SaaS account administration")
    subparsers = parser.add_subparsers(dest="command", required=True)
    create_admin = subparsers.add_parser("create-admin", help="Create the first SaaS administrator")
    create_admin.add_argument("--email", required=True)
    args = parser.parse_args()
    if args.command == "create-admin":
        from src.config import setup_env
        setup_env()
        os.environ["SAAS_MODE"] = "true"
        password = getpass.getpass("New administrator password (minimum 10 characters): ")
        confirmation = getpass.getpass("Confirm password: ")
        if password != confirmation:
            parser.error("Passwords do not match")
        user = ensure_first_admin(args.email, password)
        print(f"SaaS administrator created for {args.email.strip().lower()}")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
