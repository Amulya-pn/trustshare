import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

import app.routes_user_settings as settings
from app.models import UserPreference
from app.schemas import DeletionRequestConfirmation, PreferencesUpdateRequest


class Query:
    def __init__(self, rows): self.rows = rows
    def filter(self, *_conditions): return self
    def first(self): return self.rows[0] if self.rows else None
    def all(self): return list(self.rows)


class Database:
    def __init__(self): self.preferences=[]; self.committed=False
    def query(self, model):
        if model is UserPreference: return Query(self.preferences)
        return Query([])
    def add(self, row): self.preferences.append(row)
    def commit(self): self.committed=True


class ActivityCursor:
    def __init__(self, rows): self.rows=rows
    def sort(self, *_args): return self
    def limit(self, _limit): return self
    def __iter__(self): return iter(self.rows)


class ActivityCollection:
    def __init__(self, rows): self.rows=rows; self.projection=None
    def find(self, _query, projection):
        self.projection=projection
        included = {key for key, value in projection.items() if value == 1}
        excluded = {key for key, value in projection.items() if value == 0 and key != "_id"}
        if included and excluded:
            raise ValueError("MongoDB rejects mixed inclusion/exclusion projections")
        safe={key for key,value in projection.items() if value == 1}
        return ActivityCursor([{key:value for key,value in row.items() if key in safe} for row in self.rows])


class DeletionRequests:
    def __init__(self): self.rows=[]
    def find_one(self, query, *_args):
        return next((row for row in self.rows if all(row.get(k)==v for k,v in query.items())), None)
    def insert_one(self, row): self.rows.append(dict(row))
    def update_one(self, query, update):
        row=self.find_one(query)
        if row is None: return SimpleNamespace(matched_count=0)
        row.update(update["$set"])
        return SimpleNamespace(matched_count=1)


class UserSettingsTests(unittest.TestCase):
    def test_mongodb_fixture_rejects_mixed_projection_and_preserves_missing_null_fields(self):
        collection=ActivityCollection([{"event_type":"login_success","details":None}])
        with self.assertRaises(ValueError):
            collection.find({}, {"event_type":1,"ip_address":0})
        row=list(collection.find({},settings.account_activity_export_projection()))[0]
        self.assertEqual(row["event_type"],"login_success")
        self.assertIsNone(row["details"])
        self.assertNotIn("description",row)

    def test_account_export_projection_is_valid_and_explicitly_allowlisted(self):
        projection=settings.account_activity_export_projection()
        included={key for key,value in projection.items() if value==1}
        excluded={key for key,value in projection.items() if value==0 and key!="_id"}
        self.assertEqual(excluded,set())
        self.assertEqual(projection["_id"],0)
        self.assertEqual(included,settings.ACTIVITY_EXPORT_FIELDS)
        self.assertFalse({"password","access_token","refresh_token","ip_address","encryption_key","file_content"}&included)

    def test_preferences_are_validated_and_persisted(self):
        db=Database()
        user=SimpleNamespace(id=9, full_name="User")
        payload=PreferencesUpdateRequest(preferences={"appearance":{"density":"compact"}})
        with patch.object(settings, "_cache_notification_preferences"), patch.object(settings, "record_activity"):
            result=settings.update_preferences(payload, user, db)
        self.assertTrue(db.committed)
        self.assertEqual(json.loads(db.preferences[0].preferences_json)["appearance"]["density"], "compact")
        self.assertEqual(result["preferences"]["appearance"]["density"], "compact")

    def test_preferences_reject_unsupported_values(self):
        with self.assertRaises(HTTPException) as context:
            settings._validate_preferences({"files":{"view":"execute"}})
        self.assertEqual(context.exception.status_code, 422)

    def test_deletion_request_requires_exact_confirmation_and_password_then_stays_pending(self):
        collection=DeletionRequests()
        user=SimpleNamespace(id=9, full_name="User", hashed_password="stored-hash")
        with patch.object(settings, "mongo_db", {"account_deletion_requests":collection}), patch.object(settings, "verify_password", return_value=True), patch.object(settings, "record_activity") as activity:
            with self.assertRaises(HTTPException) as context:
                settings.request_account_deletion(DeletionRequestConfirmation(confirmation="delete",current_password="current password"), user)
            self.assertEqual(context.exception.status_code, 422)
            result=settings.request_account_deletion(DeletionRequestConfirmation(confirmation="DELETE",current_password="current password"), user)
        self.assertEqual(result["status"], "pending_manual_review")
        self.assertEqual(collection.rows[0]["status"], "pending_manual_review")
        self.assertNotIn("deleted", collection.rows[0])
        self.assertEqual(activity.call_args.args[0], "account_deletion_requested")

    def test_deletion_request_rejects_wrong_current_password(self):
        collection=DeletionRequests()
        user=SimpleNamespace(id=10, full_name="User", hashed_password="stored-hash")
        with patch.object(settings, "mongo_db", {"account_deletion_requests":collection}), patch.object(settings, "verify_password", return_value=False):
            with self.assertRaises(HTTPException) as context:
                settings.request_account_deletion(DeletionRequestConfirmation(confirmation="DELETE",current_password="wrong password"), user)
        self.assertEqual(context.exception.status_code, 403)
        self.assertEqual(collection.rows, [])

    def test_cancellation_marks_pending_request_cancelled(self):
        collection=DeletionRequests()
        collection.rows.append({"request_id":"request-1","user_id":9,"status":"pending_manual_review"})
        with patch.object(settings, "mongo_db", {"account_deletion_requests":collection}), patch.object(settings, "record_activity"):
            result=settings.cancel_account_deletion_request("request-1", SimpleNamespace(id=9))
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(collection.rows[0]["status"], "cancelled")

    def test_account_export_excludes_password_token_key_and_file_content_fields(self):
        activity=ActivityCollection([{
            "event_type":"login_success",
            "description":"Signed in",
            "created_at":datetime.now(timezone.utc),
            "password":"do not export",
            "access_token":"do not export",
            "encryption_key":"do not export",
            "file_content":"do not export",
            "ip_address":"203.0.113.5",
        }])
        user=SimpleNamespace(id=9,full_name="User",email="user@example.test",role="user",auth_provider="local",created_at=None)
        with patch.object(settings,"mongo_db",{"activity_logs":activity}):
            response=settings.export_account_data(user,Database())
        payload=json.loads(response.body)
        event=payload["recent_activity"][0]
        self.assertEqual(event["event_type"],"login_success")
        self.assertFalse({"password","access_token","encryption_key","file_content","ip_address"} & set(event))
        self.assertEqual(activity.projection, settings.account_activity_export_projection())

    def test_oauth_only_deletion_request_fails_closed_without_persisting(self):
        collection=DeletionRequests()
        user=SimpleNamespace(id=19, full_name="OAuth User", hashed_password=None)
        with patch.object(settings,"mongo_db",{"account_deletion_requests":collection}), patch.object(settings,"record_activity") as activity:
            with self.assertRaises(HTTPException) as context:
                settings.request_account_deletion(DeletionRequestConfirmation(confirmation="DELETE"),user)
        self.assertEqual(context.exception.status_code,403)
        self.assertIn("no password-based reauthentication",context.exception.detail)
        self.assertEqual(collection.rows,[])
        activity.assert_not_called()


if __name__ == "__main__":
    unittest.main()
