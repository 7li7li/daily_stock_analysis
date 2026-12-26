"""Focused tests for SaaS account lifecycle, ownership, and quota behavior."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import select

from src.saas import (
    _utcnow,
    consume_token,
    ensure_first_admin,
    get_subscription_status,
    register_user,
    require_active_subscription,
    release_usage,
    reserve_usage,
    reset_current_user,
    set_current_user,
    usage_summary,
    usage_reservation_context,
    update_notification_config,
)
from src.storage import AnalysisHistory, DatabaseManager, UsageReservation


class SaaSCoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.database_path = tempfile.mktemp(suffix=".db")
        self.env_patch = patch.dict(os.environ, {
            "SAAS_MODE": "true",
            "SAAS_TOKEN_SECRET": "test-secret-value-with-at-least-32-chars",
        }, clear=False)
        self.env_patch.start()
        DatabaseManager.reset_instance()
        self.db = DatabaseManager(f"sqlite:///{self.database_path}")

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        self.env_patch.stop()
        try:
            os.remove(self.database_path)
        except FileNotFoundError:
            pass

    def test_registration_verification_and_first_admin_are_persisted(self) -> None:
        admin = ensure_first_admin("admin@example.com", "administrator-password")
        user, token = register_user("user@example.com", "ordinary-user-password")

        self.assertEqual(admin.role, "admin")
        self.assertEqual(get_subscription_status(user.id)["status"], "pending_verification")
        consume_token(token, "verify_email")
        self.assertTrue(get_subscription_status(user.id)["isActive"])

        with self.assertRaises(ValueError):
            ensure_first_admin("second-admin@example.com", "administrator-password")

    def test_owned_history_is_isolated_between_users(self) -> None:
        first, _ = register_user("first@example.com", "first-user-password")
        second, _ = register_user("second@example.com", "second-user-password")
        for user, query_id in ((first, "first-report"), (second, "second-report")):
            token = set_current_user(user.id)
            try:
                with self.db.get_session() as session:
                    session.add(AnalysisHistory(query_id=query_id, code="AAPL", raw_result="{}"))
                    session.commit()
            finally:
                reset_current_user(token)

        for user, expected in ((first, "first-report"), (second, "second-report")):
            token = set_current_user(user.id)
            try:
                with self.db.get_session() as session:
                    reports = session.execute(select(AnalysisHistory)).scalars().all()
                    self.assertEqual([report.query_id for report in reports], [expected])
            finally:
                reset_current_user(token)

    def test_admin_can_use_models_above_plan_limit_and_usage_is_recorded(self) -> None:
        admin = ensure_first_admin("admin@example.com", "administrator-password")
        limit = get_subscription_status(admin.id)["monthlyTokenLimit"]
        with usage_reservation_context(admin.id, "first") as reservation:
            self.assertIsNone(reservation)
            self.db.record_llm_usage("agent", "test", limit, 1, limit + 1)
            with usage_reservation_context(admin.id, "second") as concurrent:
                self.assertIsNone(concurrent)
            self.assertEqual(usage_summary(admin.id)["usedTokens"], limit + 1)
        self.assertIsNone(reserve_usage(admin.id, "after-limit"))
        with self.db.get_session() as session:
            self.assertIsNone(session.execute(select(UsageReservation)).first())

    def test_admin_exemption_does_not_apply_to_other_accounts(self) -> None:
        admin = ensure_first_admin("admin@example.com", "administrator-password")
        user, email_token = register_user("user@example.com", "ordinary-user-password")
        consume_token(email_token, "verify_email")
        limit = get_subscription_status(user.id)["monthlyTokenLimit"]
        with usage_reservation_context(user.id, "first"):
            self.db.record_llm_usage("agent", "test", limit, 0, limit)
        token = set_current_user(admin.id, is_admin=True)
        try:
            self.assertTrue(usage_summary(admin.id)["unlimited"])
            self.assertFalse(usage_summary(user.id)["unlimited"])
            self.assertEqual(usage_summary(user.id)["usedTokens"], limit)
            with self.assertRaises(HTTPException) as context:
                reserve_usage(user.id, "after-limit")
            self.assertEqual(context.exception.detail["error"], "usage_limit_exceeded")
        finally:
            reset_current_user(token)

    def test_admin_without_active_subscription_can_use_models(self) -> None:
        from src.storage import UserSubscription

        admin = ensure_first_admin("admin@example.com", "administrator-password")
        with self.db.get_session() as session:
            session.execute(select(UserSubscription)).scalar_one().status = "cancelled"
            session.commit()
        self.assertTrue(require_active_subscription(admin.id)["isActive"])
        with usage_reservation_context(admin.id, "chat"):
            self.db.record_llm_usage("agent", "test", 4, 1, 5)
            self.assertEqual(usage_summary(admin.id)["usedTokens"], 5)

    def test_concurrent_reservations_enforce_plan_limit_and_release(self) -> None:
        user, email_token = register_user("quota@example.com", "quota-user-password")
        consume_token(email_token, "verify_email")
        token = set_current_user(user.id)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(reserve_usage, user.id, f"task-{index}") for index in range(2)]
                successes = []
                failures = []
                for future in futures:
                    try:
                        successes.append(future.result())
                    except HTTPException as exc:
                        failures.append(exc)
            self.assertEqual(len(successes), 1)
            self.assertEqual(len(failures), 1)
            self.assertEqual(failures[0].status_code, 429)
            self.assertEqual(usage_summary(user.id)["reservedTokens"], 20_000)
            release_usage(successes[0])
            self.assertEqual(usage_summary(user.id)["reservedTokens"], 0)
        finally:
            reset_current_user(token)

    def test_expired_subscription_cannot_reserve_usage(self) -> None:
        user, _ = register_user("expired@example.com", "expired-user-password")
        from src.storage import UserSubscription

        with self.db.get_session() as session:
            subscription = session.execute(
                select(UserSubscription).where(UserSubscription.user_id == user.id)
            ).scalar_one()
            subscription.status = "active"
            subscription.period_start = _utcnow() - timedelta(days=60)
            subscription.period_end = _utcnow() - timedelta(days=1)
            session.commit()

        with self.assertRaises(HTTPException) as context:
            reserve_usage(user.id, "expired-task")
        self.assertEqual(context.exception.status_code, 403)

    def test_first_admin_backfills_unowned_legacy_records(self) -> None:
        with self.db.get_session() as session:
            session.add(AnalysisHistory(query_id="legacy-report", code="600519", raw_result="{}"))
            session.commit()

        admin = ensure_first_admin("legacy-admin@example.com", "administrator-password")
        token = set_current_user(admin.id)
        try:
            with self.db.get_session() as session:
                records = session.execute(select(AnalysisHistory)).scalars().all()
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0].user_id, admin.id)
        finally:
            reset_current_user(token)

    def test_notification_channels_are_isolated_per_account(self) -> None:
        first, first_token = register_user("notify-first@example.com", "first-user-password")
        second, second_token = register_user("notify-second@example.com", "second-user-password")
        consume_token(first_token, "verify_email")
        consume_token(second_token, "verify_email")
        update_notification_config(first.id, {"PUSHPLUS_TOKEN": "first-token"})
        update_notification_config(second.id, {"PUSHPLUS_TOKEN": "second-token"})

        from src.notification import NotificationService

        for user, expected in ((first, "first-token"), (second, "second-token")):
            token = set_current_user(user.id)
            try:
                self.assertEqual(NotificationService()._config.pushplus_token, expected)
            finally:
                reset_current_user(token)

    def test_regular_account_does_not_inherit_global_notification_channels(self) -> None:
        user, email_token = register_user("notify-empty@example.com", "empty-user-password")
        consume_token(email_token, "verify_email")
        with patch.dict(os.environ, {"PUSHPLUS_TOKEN": "global-token"}, clear=False):
            from src.notification import NotificationService

            token = set_current_user(user.id)
            try:
                self.assertNotIn("pushplus", [channel.value for channel in NotificationService().get_available_channels()])
            finally:
                reset_current_user(token)


if __name__ == "__main__":
    unittest.main()
