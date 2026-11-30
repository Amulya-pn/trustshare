import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

import app.routes_files as routes_files


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *_args):
        return self

    def skip(self, _offset):
        return self

    def limit(self, _limit):
        return self

    def __iter__(self):
        return iter(self.rows)


class FakeActivityCollection:
    def __init__(self, rows):
        self.rows = rows
        self.query = None

    def find(self, query, *_args):
        self.query = query
        allowed = query.get("event_type", {}).get("$in", [])
        rows = [row for row in self.rows if row.get("user_id") == query["user_id"] and row.get("event_type") in allowed]
        if "status" in query:
            rows = [row for row in rows if row.get("status") == query["status"]]
        return FakeCursor(rows)


class FakeMongo:
    def __init__(self, collection):
        self.collection = collection

    def __getitem__(self, name):
        assert name == "activity_logs"
        return self.collection


class UserActivityLogTests(unittest.TestCase):
    def test_partial_trash_activity_is_included_and_status_filter_is_accurate(self):
        collection = FakeActivityCollection([
            {
                "activity_id": "event-1",
                "user_id": 7,
                "event_type": "trash_partially_emptied",
                "status": "partial",
                "description": "3 deleted, 2 retained",
                "details": "safe internal metadata",
                "password": "must not be returned",
                "created_at": "2026-01-01T00:00:00Z",
            },
            {"activity_id": "event-2", "user_id": 7, "event_type": "file_trashed", "status": "success"},
            {"activity_id": "event-3", "user_id": 8, "event_type": "trash_partially_emptied", "status": "partial"},
        ])
        with patch.object(routes_files, "mongo_db", FakeMongo(collection)):
            rows = routes_files.dashboard_activity(
                current_user=SimpleNamespace(id=7),
                db=SimpleNamespace(),
                category="files",
                status="partial",
            )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action"], "Trash partially emptied")
        self.assertEqual(rows[0]["result"], "Partial")
        self.assertEqual(collection.query["user_id"], 7)
        self.assertEqual(collection.query["status"], "partial")
        self.assertNotIn("password", rows[0])
        self.assertNotIn("details", rows[0])

    def test_activity_filter_rejects_unsupported_values(self):
        with self.assertRaises(HTTPException) as context:
            routes_files.dashboard_activity(
                current_user=SimpleNamespace(id=7),
                db=SimpleNamespace(),
                category="arbitrary mongo query",
            )
        self.assertEqual(context.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
