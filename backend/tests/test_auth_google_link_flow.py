import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from authlib.integrations.base_client.errors import OAuthError
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import RedirectResponse

import app.auth as auth
import app.routes_auth as routes_auth
from app.models import AuthSession, User


class FakeQuery:
    def __init__(self, rows, model, db):
        self.rows = list(rows)
        self.model = model
        self.db = db
        self.filters = {}
        self.locking = False

    def filter(self, *conditions):
        for condition in conditions:
            self.filters[getattr(condition.left, "key", "")] = getattr(condition.right, "value", None)
        return self

    def with_for_update(self):
        self.locking = True
        self.db.lock_order.append(self.model)
        return self

    def populate_existing(self):
        return self

    def first(self):
        row = next(
            (row for row in self.rows if all(getattr(row, key, None) == value for key, value in self.filters.items())),
            None,
        )
        if row is not None and self.locking and self.model is AuthSession and self.db.revoke_on_session_lock:
            # Deterministic stand-in for a revocation that acquired and
            # committed the row lock before the callback's locking read.
            row.revoked_at = datetime.now(timezone.utc).replace(tzinfo=None)
        return row


class FakeDb:
    def __init__(self, users, sessions):
        self.users = list(users)
        self.sessions = list(sessions)
        self.committed = False
        self.lock_order = []
        self.commit_lock_orders = []
        self.revoke_on_session_lock = False
        self.fail_next_commit_with_integrity_error = False
        self.rollback_count = 0
        self._user_identity_snapshot = [
            (user, getattr(user, "auth_provider", None), getattr(user, "provider_subject", None))
            for user in self.users
        ]

    def query(self, model):
        if model is User:
            return FakeQuery(self.users, model, self)
        if model is AuthSession:
            return FakeQuery(self.sessions, model, self)
        raise AssertionError(f"Unexpected model queried: {model}")

    def add(self, row):
        if isinstance(row, AuthSession):
            self.sessions.append(row)
        elif row not in self.users:
            self.users.append(row)

    def commit(self):
        if self.fail_next_commit_with_integrity_error:
            self.fail_next_commit_with_integrity_error = False
            raise IntegrityError("identity uniqueness", {}, Exception("duplicate"))
        self.committed = True
        self.commit_lock_orders.append(list(self.lock_order))

    def refresh(self, _row):
        return None

    def rollback(self):
        self.rollback_count += 1
        for user, auth_provider, provider_subject in self._user_identity_snapshot:
            user.auth_provider = auth_provider
            user.provider_subject = provider_subject


class FakeRedis:
    def __init__(self):
        self.now = 1000
        self.values = {}
        self.fail_set = False
        self.fail_eval = False

    def set(self, key, value, ex=None, nx=False):
        if self.fail_set:
            raise OSError("redis unavailable")
        self._expire(key)
        if nx and key in self.values:
            return False
        self.values[key] = (value, self.now + ex if ex else None)
        return True

    def eval(self, _script, _numkeys, key):
        if self.fail_eval:
            raise OSError("redis unavailable")
        self._expire(key)
        value = self.values.pop(key, None)
        return value[0] if value else None

    def delete(self, key):
        self.values.pop(key, None)

    def _expire(self, key):
        value = self.values.get(key)
        if value and value[1] is not None and value[1] <= self.now:
            self.values.pop(key, None)


class FakeGoogleClient:
    def __init__(self):
        self.state = None
        self.reject_state = False
        self.authorization_token = {
            "userinfo": {
                "sub": "google-subject-1",
                "email": "google@example.test",
                "email_verified": True,
                "name": "Google User",
            }
        }
        self.create_authorization_url = AsyncMock(side_effect=self._create_authorization_url)
        self.save_authorize_data = AsyncMock(side_effect=self._save_authorize_data)
        self.authorize_access_token = AsyncMock(side_effect=self._authorize_access_token)
        self.authorize_redirect = AsyncMock(side_effect=self._authorize_redirect)

    async def _create_authorization_url(self, _redirect_uri, **kwargs):
        self.state = kwargs["state"] if "state" in kwargs else "normal-oauth-state"
        return {
            "url": f"https://accounts.google.test/authorize?state={self.state}",
            "state": self.state,
        }

    async def _save_authorize_data(self, request, **kwargs):
        state = kwargs["state"]
        request.session[f"_state_google_{state}"] = {
            "redirect_uri": kwargs.get("redirect_uri"),
            "state": state,
        }

    async def _authorize_access_token(self, request):
        if request.query_params.get("error"):
            raise OAuthError(request.query_params.get("error"))
        state = request.query_params.get("state")
        if self.reject_state or not state or f"_state_google_{state}" not in request.session:
            raise OAuthError("state_mismatch")
        request.session.pop(f"_state_google_{state}", None)
        return self.authorization_token

    async def _authorize_redirect(self, request, redirect_uri, **kwargs):
        authorization = await self._create_authorization_url(redirect_uri, **kwargs)
        await self._save_authorize_data(request, redirect_uri=redirect_uri, **authorization)
        return RedirectResponse(authorization["url"])


class GoogleLinkFlowTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.user = SimpleNamespace(
            id=71,
            email="local@example.test",
            full_name="Local User",
            role="user",
            auth_provider="local",
            provider_subject=None,
            hashed_password="existing-password-hash",
            session_version=3,
            _session_id="auth-session-71",
        )
        self.auth_session = SimpleNamespace(
            session_id="auth-session-71",
            user_id=71,
            created_at=self.now,
            expires_at=self.now + timedelta(minutes=30),
            revoked_at=None,
        )
        self.db = FakeDb([self.user], [self.auth_session])
        self.redis = FakeRedis()
        self.google = FakeGoogleClient()
        self.app = FastAPI()
        self.app.add_middleware(SessionMiddleware, secret_key="test-session-secret-for-google-link")
        self.app.include_router(routes_auth.router)
        self.app.dependency_overrides[auth.get_current_user] = lambda: self.user
        self.app.dependency_overrides[auth.get_db] = lambda: self.db
        self.client = TestClient(self.app, follow_redirects=False)
        self.patches = [
            patch.object(routes_auth, "redis_client", self.redis),
            patch.object(routes_auth, "get_provider_client", return_value=self.google),
            patch.object(routes_auth, "record_activity"),
        ]
        for active_patch in self.patches:
            active_patch.start()

    def tearDown(self):
        for active_patch in reversed(self.patches):
            active_patch.stop()
        self.client.close()

    def start(self):
        return self.client.post("/auth/google/link/start", json={})

    def continue_flow(self, ticket, origin=None):
        headers = {"Origin": origin or routes_auth.FRONTEND_URL}
        return self.client.post(
            routes_auth.GOOGLE_LINK_CONTINUATION_PATH,
            data={"launch_ticket": ticket},
            headers=headers,
        )

    def callback(self, state=None):
        state = state or self.google.state
        return self.client.get(f"/auth/google/callback?code=mock-code&state={state}")

    def launch_and_continue(self):
        started = self.start()
        self.assertEqual(started.status_code, 200, started.text)
        ticket = started.json()["launch_ticket"]
        continued = self.continue_flow(ticket)
        self.assertEqual(continued.status_code, 302, continued.text)
        self.assertEqual(continued.headers["location"], f"https://accounts.google.test/authorize?state={self.google.state}")
        return ticket, self.google.state

    def test_successful_link_uses_top_level_ticket_and_binds_google_identity(self):
        started = self.start()
        self.assertEqual(started.status_code, 200)
        payload = started.json()
        self.assertEqual(payload["continuation_endpoint"], routes_auth.GOOGLE_LINK_CONTINUATION_PATH)
        self.assertNotIn("user_id", payload)
        ticket = payload["launch_ticket"]
        self.assertNotIn(ticket, " ".join(self.redis.values.keys()))
        continued = self.continue_flow(ticket)
        self.assertEqual(continued.status_code, 302, continued.text)
        state = self.google.state
        response = self.callback(state)
        self.assertEqual(response.status_code, 302, response.text)
        self.assertIn("/auth/callback?google_link=success#token=", response.headers["location"])
        self.assertEqual(self.user.provider_subject, "google-subject-1")
        self.assertEqual(self.user.auth_provider, "google")
        self.assertTrue(self.db.committed)
        self.assertEqual(self.db.commit_lock_orders[0], [AuthSession, User])

    def test_same_account_existing_google_identity_remains_linked(self):
        self.user.auth_provider = "google"
        self.user.provider_subject = "google-subject-1"
        self.db._user_identity_snapshot = [(self.user, "google", "google-subject-1")]

        _, state = self.launch_and_continue()
        response = self.callback(state)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.user.provider_subject, "google-subject-1")
        self.assertTrue(self.db.committed)

    def test_identity_uniqueness_commit_conflict_rolls_back_safely(self):
        _, state = self.launch_and_continue()
        self.db.fail_next_commit_with_integrity_error = True

        response = self.callback(state)

        self.assertEqual(response.status_code, 302)
        self.assertIn("google_link=already_linked", response.headers["location"])
        self.assertEqual(self.db.rollback_count, 1)
        self.assertIsNone(self.user.provider_subject)
        self.assertEqual(self.user.auth_provider, "local")
        self.assertIs(self.db.query(User).filter(User.id == self.user.id).first(), self.user)

    def test_launch_ticket_expiration_and_replay_fail_closed(self):
        started = self.start()
        ticket = started.json()["launch_ticket"]
        self.redis.now += routes_auth.GOOGLE_LINK_LAUNCH_TTL_SECONDS + 1
        expired = self.continue_flow(ticket)
        self.assertEqual(expired.status_code, 410)
        self.assertEqual(self.google.create_authorization_url.await_count, 0)

        self.redis.now = 1000
        ticket = self.start().json()["launch_ticket"]
        first = self.continue_flow(ticket)
        second = self.continue_flow(ticket)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 410)

    def test_link_transaction_expiration_and_replay_fail_closed(self):
        _, state = self.launch_and_continue()
        self.redis.now += routes_auth.GOOGLE_LINK_TRANSACTION_TTL_SECONDS + 1
        expired = self.callback(state)
        self.assertEqual(expired.status_code, 302)
        self.assertIn("google_link=failed", expired.headers["location"])
        self.assertEqual(self.user.provider_subject, None)

        self.redis.now = 1000
        _, state = self.launch_and_continue()
        first = self.callback(state)
        replay = self.callback(state)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(replay.status_code, 302)
        self.assertIn("google_link=failed", replay.headers["location"])
        self.assertEqual(self.user.provider_subject, "google-subject-1")

    def test_oauth_state_mismatch_does_not_consume_link_transaction(self):
        _, state = self.launch_and_continue()
        self.google.reject_state = True
        response = self.callback(state)
        self.assertEqual(response.status_code, 302)
        self.assertIn("google_link=failed", response.headers["location"])
        self.assertIn(routes_auth._google_link_key("state", state), self.redis.values)
        self.assertIsNone(self.user.provider_subject)

    def test_provider_cancellation_returns_to_settings_without_linking(self):
        _, state = self.launch_and_continue()
        response = self.client.get(
            f"/auth/google/callback?error=access_denied&state={state}"
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.headers["location"],
            f"{routes_auth.FRONTEND_URL}/dashboard/settings?google_link=cancelled",
        )
        self.assertIsNone(self.user.provider_subject)

    def test_wrong_user_session_binding_and_revoked_session_are_rejected(self):
        ticket = self.start().json()["launch_ticket"]
        key = routes_auth._google_link_key("launch", ticket)
        raw, expires = self.redis.values[key]
        record = json.loads(raw)
        record["user_id"] = 72
        self.redis.values[key] = (json.dumps(record), expires)
        response = self.continue_flow(ticket)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.google.create_authorization_url.await_count, 0)

        self.redis.values.clear()
        self.auth_session.revoked_at = self.now
        response = self.start()
        self.assertEqual(response.status_code, 401)

    def test_initiating_session_revoked_before_callback_is_rejected(self):
        _, state = self.launch_and_continue()
        self.auth_session.revoked_at = self.now
        response = self.callback(state)
        self.assertEqual(response.status_code, 302)
        self.assertIn("google_link=failed", response.headers["location"])
        self.assertIsNone(self.user.provider_subject)

    def test_revocation_winning_before_locked_callback_prevents_link_commit(self):
        _, state = self.launch_and_continue()
        self.db.revoke_on_session_lock = True

        response = self.callback(state)

        self.assertEqual(response.status_code, 302)
        self.assertIn("google_link=failed", response.headers["location"])
        self.assertEqual(self.db.lock_order[:2], [AuthSession, User])
        self.assertFalse(self.db.committed)
        self.assertIsNone(self.user.provider_subject)

    def test_missing_link_transaction_never_falls_back_to_normal_login(self):
        _, state = self.launch_and_continue()
        self.redis.values.pop(routes_auth._google_link_key("state", state), None)
        response = self.callback(state)
        self.assertEqual(response.status_code, 302)
        self.assertIn("google_link=failed", response.headers["location"])
        self.assertEqual(self.user.provider_subject, None)

    def test_redis_failures_fail_closed(self):
        self.redis.fail_set = True
        response = self.start()
        self.assertEqual(response.status_code, 503)

        self.redis.fail_set = False
        _, state = self.launch_and_continue()
        self.redis.fail_eval = True
        response = self.callback(state)
        self.assertEqual(response.status_code, 302)
        self.assertIn("google_link=failed", response.headers["location"])
        self.assertEqual(self.user.provider_subject, None)

    def test_google_identity_already_linked_to_another_user_is_rejected(self):
        other = SimpleNamespace(
            id=72,
            email="other@example.test",
            full_name="Other User",
            role="user",
            auth_provider="google",
            provider_subject="google-subject-1",
            hashed_password=None,
            session_version=0,
        )
        self.db.users.append(other)
        _, state = self.launch_and_continue()
        response = self.callback(state)
        self.assertEqual(response.status_code, 302)
        self.assertIn("google_link=already_linked", response.headers["location"])
        self.assertIsNone(self.user.provider_subject)

    def test_normal_google_login_and_existing_email_conflict_are_unchanged(self):
        self.google.authorization_token["userinfo"]["email"] = self.user.email
        login = self.client.get("/auth/google/login")
        self.assertEqual(login.status_code, 307)
        normal_state = self.google.state
        self.assertFalse(normal_state.startswith(routes_auth.GOOGLE_LINK_STATE_PREFIX))
        conflict = self.callback(normal_state)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(self.user.provider_subject, None)

    def test_normal_google_login_can_create_new_account(self):
        self.db.users.clear()
        login = self.client.get("/auth/google/login")
        self.assertEqual(login.status_code, 307)
        response = self.callback(self.google.state)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.db.users[0].auth_provider, "google")
        self.assertEqual(self.db.users[0].provider_subject, "google-subject-1")

    def test_continuation_rejects_untrusted_origin(self):
        ticket = self.start().json()["launch_ticket"]
        response = self.continue_flow(ticket, origin="https://attacker.invalid")
        self.assertEqual(response.status_code, 403)
        self.assertIn(routes_auth._google_link_key("launch", ticket), self.redis.values)
        self.assertEqual(self.google.create_authorization_url.await_count, 0)


if __name__ == "__main__":
    unittest.main()
