import tempfile
import unittest
import io
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import FileVersion, StoredFile, User
from fastapi import HTTPException, UploadFile
from app.routes_files import list_file_versions, restore_file_version, upload_file_version, _permanently_delete_trashed


class FileVersionLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.owner = User(full_name="Owner", email="owner@example.test", role="user")
        self.other = User(full_name="Other", email="other@example.test", role="user")
        self.db.add_all([self.owner, self.other])
        self.db.flush()
        self.file = StoredFile(
            original_name="report.txt", stored_name="current.upload", content_type="text/plain",
            size_bytes=12, owner_id=self.owner.id, encryption_version=1,
            wrapped_data_key="wrapped-current", encryption_key_id="key-1", storage_backend="local",
            version_number=2,
        )
        self.db.add(self.file)
        self.db.flush()
        self.previous = FileVersion(
            file_id=self.file.id, owner_id=self.owner.id, version_number=1,
            original_name="report.txt", content_type="text/plain", size_bytes=7,
            stored_name="previous.upload", encryption_version=1,
            wrapped_data_key="wrapped-previous", encryption_key_id="key-1", storage_backend="local",
        )
        self.db.add(self.previous)
        self.db.commit()
        self.temp = tempfile.TemporaryDirectory()
        self.old_upload_dir = __import__("app.routes_files", fromlist=["UPLOAD_DIR"]).UPLOAD_DIR
        import app.routes_files as routes_files
        self.routes_files = routes_files
        routes_files.UPLOAD_DIR = Path(self.temp.name)

    def tearDown(self):
        self.routes_files.UPLOAD_DIR = self.old_upload_dir
        self.db.close()
        self.engine.dispose()
        self.temp.cleanup()

    def test_history_is_owner_scoped(self):
        rows = list_file_versions(self.file.id, self.owner, self.db)
        self.assertEqual([row["version_number"] for row in rows], [2, 1])
        with self.assertRaises(Exception) as error:
            list_file_versions(self.file.id, self.other, self.db)
        self.assertEqual(getattr(error.exception, "status_code", None), 404)

    def test_restore_keeps_current_content_as_a_version_and_swaps_encrypted_metadata(self):
        result = restore_file_version(self.file.id, self.previous.id, None, self.owner, self.db)
        self.db.refresh(self.file)
        self.assertTrue(result["restored"])
        self.assertEqual(self.file.stored_name, "previous.upload")
        self.assertEqual(self.file.wrapped_data_key, "wrapped-previous")
        history = self.db.query(FileVersion).filter(FileVersion.file_id == self.file.id).all()
        self.assertEqual([(row.stored_name, row.size_bytes) for row in history], [("current.upload", 12)])

    def test_other_user_cannot_restore_a_version(self):
        with self.assertRaises(HTTPException) as error:
            restore_file_version(self.file.id, self.previous.id, None, self.other, self.db)
        self.assertEqual(error.exception.status_code, 404)

    def test_upload_creates_a_fresh_encrypted_version(self):
        from unittest.mock import patch

        policy = {"max_upload_size_bytes": 1000, "per_user_storage_quota_bytes": 1000,
                  "allowed_file_extensions": [".txt"]}
        with patch("app.routes_files.get_platform_settings", return_value=policy), \
             patch("app.routes_files.get_used_storage", return_value=19), \
             patch("app.routes_files.validate_file_content"), \
             patch("app.routes_files.encrypt_file", return_value=(b"authenticated-ciphertext", "new-wrapped-key", "key-1")), \
             patch("app.routes_files.storage_service.configured_backend", return_value="local"), \
             patch("app.routes_files.storage_service.put_object"):
            result = upload_file_version(
                self.file.id, UploadFile(file=io.BytesIO(b"new content"), filename="report.txt"),
                None, None, None, self.owner, self.db,
            )
        self.db.refresh(self.file)
        self.assertEqual(result["version_number"], 3)
        self.assertEqual(self.file.wrapped_data_key, "new-wrapped-key")
        history = self.db.query(FileVersion).filter(FileVersion.file_id == self.file.id).order_by(FileVersion.version_number).all()
        self.assertEqual([row.wrapped_data_key for row in history], ["wrapped-previous", "wrapped-current"])

    def test_permanent_trash_deletion_cleans_current_and_historical_objects(self):
        self.file.deleted_at = datetime.now(timezone.utc)
        (Path(self.temp.name) / "current.upload").write_bytes(b"encrypted-current")
        (Path(self.temp.name) / "previous.upload").write_bytes(b"encrypted-old")
        _permanently_delete_trashed(self.file, self.db)
        self.assertFalse((Path(self.temp.name) / "current.upload").exists())
        self.assertFalse((Path(self.temp.name) / "previous.upload").exists())
        self.assertIsNone(self.db.get(StoredFile, self.file.id))
        self.assertEqual(self.db.query(FileVersion).filter(FileVersion.file_id == self.file.id).count(), 0)


if __name__ == "__main__":
    unittest.main()
