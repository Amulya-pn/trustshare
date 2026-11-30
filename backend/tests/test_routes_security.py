import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

import app.auth as auth
import app.routes_security as routes_security
from app.models import AuthSession, StoredFile
from app.schemas import ChangePasswordRequest


class FakeStoredFileQuery:
    def __init__(self, legacy_count=0):
        self.legacy_count = legacy_count

    def filter(self, *_conditions):
        return self

    def count(self):
        return self.legacy_count


class FakeDatabase:
    def __init__(self, legacy_count=0):
        self.legacy_count = legacy_count

    def query(self, model):
        if model is not StoredFile:
            raise AssertionError("Unexpected database model")
        return FakeStoredFileQuery(self.legacy_count)


class FakeActivityCursor:
    def __init__(self, rows): self.rows=rows
    def sort(self, *_args): return self
    def skip(self, _offset): return self
    def limit(self, _limit): return self
    def __iter__(self): return iter(self.rows)


class FakeSecurityActivityCollection:
    def __init__(self, rows): self.rows=rows; self.query=None
    def find(self, query, *_args):
        self.query=query
        return FakeActivityCursor([row for row in self.rows if row.get("user_id")==query["user_id"] and row.get("event_type") in query.get("event_type",{}).get("$in",[])])
    def count_documents(self, query):
        return sum(row.get("user_id")==query["user_id"] and row.get("event_type") in query.get("event_type",{}).get("$in",[]) for row in self.rows)


class FakeSecurityMongo:
    def __init__(self, collection): self.collection=collection
    def __getitem__(self, _name): return self.collection


class SecurityStatusRouteTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(routes_security.router)
        self.db = FakeDatabase()

        self.app.dependency_overrides[auth.get_db] = lambda: self.db

    def tearDown(self):
        self.app.dependency_overrides.clear()

    def authenticate(self, role="user"):
        self.app.dependency_overrides[auth.get_current_user] = (
            lambda: SimpleNamespace(id=1, role=role)
        )

    def test_security_status_requires_authentication(self):
        with TestClient(self.app) as client:
            response = client.get("/security/status")

        self.assertEqual(response.status_code, 401)

    def test_authenticated_user_receives_security_feature_statuses(self):
        self.authenticate()

        with (
            patch.object(routes_security, "keyring_configured", return_value=True),
            patch.dict(os.environ, {
                "FILE_STORAGE_BACKEND": "local",
                "GOOGLE_CLIENT_ID": "",
                "GOOGLE_CLIENT_SECRET": "",
                "MICROSOFT_CLIENT_ID": "",
                "MICROSOFT_CLIENT_SECRET": "",
            }, clear=False),
            TestClient(self.app) as client,
        ):
            response = client.get("/security/status")

        self.assertEqual(response.status_code, 200)

        features = response.json()["features"]

        expected_features = {
            "file_encryption",
            "cloud_storage",
            "https_tls",
            "jwt",
            "oauth",
            "rbac",
            "temporary_links",
            "download_tracking",
            "audit_logging",
            "secure_tokens",
            "key_rotation",
        }

        self.assertEqual(set(features), expected_features)
        self.assertEqual(features["file_encryption"]["status"], "Active")
        self.assertEqual(features["cloud_storage"]["status"], "Not selected")
        self.assertEqual(features["oauth"]["status"], "Configuration required")
        self.assertEqual(features["https_tls"]["status"], "Deployment dependent")

    def test_encryption_status_requires_keyring_configuration(self):
        self.authenticate()

        with (
            patch.object(routes_security, "keyring_configured", return_value=False),
            patch.dict(os.environ, {"FILE_STORAGE_BACKEND": "local"}, clear=False),
            TestClient(self.app) as client,
        ):
            response = client.get("/security/status")

        self.assertEqual(response.status_code, 200)
        encryption = response.json()["features"]["file_encryption"]
        self.assertEqual(encryption["status"], "Configuration required")

    def test_azure_status_reports_configuration_without_exposing_secrets(self):
        self.authenticate()

        with (
            patch.object(routes_security, "keyring_configured", return_value=True),
            patch.dict(os.environ, {
                "FILE_STORAGE_BACKEND": "azure",
                "AZURE_STORAGE_ACCOUNT_NAME": "test-account",
                "AZURE_STORAGE_CONTAINER": "test-container",
            }, clear=False),
            TestClient(self.app) as client,
        ):
            response = client.get("/security/status")

        self.assertEqual(response.status_code, 200)

        cloud = response.json()["features"]["cloud_storage"]
        self.assertIn(
            cloud["status"],
            {"Configured", "Dependency required"},
        )

        response_text = response.text.lower()
        self.assertNotIn("account_key", response_text)
        self.assertNotIn("connection_string", response_text)

    def test_security_activity_includes_file_lifecycle_without_sensitive_fields(self):
        collection=FakeSecurityActivityCollection([
            {"user_id":1,"event_type":"trash_partially_emptied","status":"partial","details":"3 deleted, 2 retained","password":"never expose","ip_address":"203.0.113.2"},
            {"user_id":2,"event_type":"trash_partially_emptied","status":"partial"},
        ])
        with patch.object(routes_security, "mongo_db", FakeSecurityMongo(collection)):
            result=routes_security.security_activity(category="files", current_user=SimpleNamespace(id=1), limit=50, offset=0)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["events"][0]["status"], "partial")
        self.assertNotIn("password", result["events"][0])
        self.assertNotIn("ip_address", result["events"][0])

    def test_security_activity_rejects_unknown_category(self):
        with self.assertRaises(HTTPException) as context:
            routes_security.security_activity(category="unknown", current_user=SimpleNamespace(id=1))
        self.assertEqual(context.exception.status_code, 422)

    def test_password_change_locks_sessions_before_mutating_user(self):
        events = []

        class TrackedUser:
            def __init__(self):
                object.__setattr__(self, "events", events)
                object.__setattr__(self, "id", 1)
                object.__setattr__(self, "hashed_password", "old-hash")

            def __setattr__(self, name, value):
                if name == "hashed_password":
                    self.events.append("user_password_changed")
                object.__setattr__(self, name, value)

        class SessionRow:
            def __init__(self):
                self.revoked_at = None

        sessions = [SessionRow(), SessionRow()]

        class SessionQuery:
            def filter(self, *_conditions):
                return self

            def order_by(self, *_columns):
                events.append("sessions_ordered")
                return self

            def with_for_update(self):
                events.append("sessions_locked")
                return self

            def all(self):
                events.append("sessions_loaded")
                return sessions

        class PasswordChangeDatabase:
            def query(self, model):
                if model is not AuthSession:
                    raise AssertionError("Password change should lock AuthSession rows before changing User")
                return SessionQuery()

            def commit(self):
                events.append("committed")

            def rollback(self):
                events.append("rolled_back")

        request = Request({
            "type": "http",
            "method": "POST",
            "path": "/security/password",
            "headers": [],
            "query_string": b"",
            "client": ("127.0.0.1", 12345),
        })
        current_user = TrackedUser()
        db = PasswordChangeDatabase()

        with (
            patch.object(routes_security, "enforce_auth_rate_limit"),
            patch.object(routes_security, "verify_password", return_value=True),
            patch.object(routes_security, "hash_password", return_value="new-hash"),
            patch.object(routes_security, "record_activity"),
        ):
            result = routes_security.change_password(
                ChangePasswordRequest(
                    current_password="old-password",
                    new_password="new-password",
                    confirm_password="new-password",
                ),
                request,
                current_user,
                db,
            )

        self.assertLess(events.index("sessions_locked"), events.index("user_password_changed"))
        self.assertLess(events.index("sessions_loaded"), events.index("committed"))
        self.assertTrue(all(session.revoked_at is not None for session in sessions))
        self.assertEqual(current_user.hashed_password, "new-hash")
        self.assertEqual(result, {"status": "password_changed", "sessions_revoked": True})


if __name__ == "__main__":
    unittest.main()
