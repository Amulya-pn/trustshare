import tempfile
import unittest
import io
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from unittest.mock import patch

from app.database import Base
from app.models import FileVersion, Folder, StoredFile, User
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient
import app.auth as auth
import app.routes_folders as routes_folders
from app.routes_files import list_file_versions, restore_file_version, upload_file_version, _permanently_delete_trashed


class FileVersionLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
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
        result = restore_file_version(self.file.id, self.previous.id, None, current_user=self.owner, db=self.db)
        self.db.refresh(self.file)
        self.assertTrue(result["restored"])
        self.assertEqual(self.file.stored_name, "previous.upload")
        self.assertEqual(self.file.wrapped_data_key, "wrapped-previous")
        history = self.db.query(FileVersion).filter(FileVersion.file_id == self.file.id).all()
        self.assertEqual([(row.stored_name, row.size_bytes) for row in history], [("current.upload", 12)])

    def test_other_user_cannot_restore_a_version(self):
        with self.assertRaises(HTTPException) as error:
            restore_file_version(self.file.id, self.previous.id, None, current_user=self.other, db=self.db)
        self.assertEqual(error.exception.status_code, 404)

    def test_http_version_restore_enforces_file_password_and_preserves_state(self):
        import app.routes_files as routes_files
        self.file.password_hash = routes_folders.hash_folder_password("file-secret")
        app = FastAPI()
        app.include_router(routes_files.router)
        app.dependency_overrides[auth.get_current_user] = lambda: self.owner
        app.dependency_overrides[auth.get_db] = lambda: self.db
        with patch("app.routes_files.enforce_auth_rate_limit"), patch("app.routes_files.record_activity"):
            with TestClient(app) as client:
                path=f"/files/{self.file.id}/versions/{self.previous.id}/restore"
                missing=client.post(path,json={})
                wrong=client.post(path,json={"password":"wrong"})
                self.db.refresh(self.file)
                self.assertEqual(missing.status_code,403)
                self.assertEqual(wrong.status_code,403)
                self.assertEqual(self.file.stored_name,"current.upload")
                self.assertIsNotNone(self.db.get(FileVersion,self.previous.id))
                valid=client.post(path,json={"password":"file-secret"})
        self.db.refresh(self.file)
        self.assertEqual(valid.status_code,200,valid.text)
        self.assertEqual(self.file.stored_name,"previous.upload")
        self.assertEqual(self.db.query(FileVersion).filter(FileVersion.file_id==self.file.id).count(),1)

    def test_http_version_restore_enforces_folder_password_and_owner(self):
        import app.routes_files as routes_files
        folder=Folder(name="Locked",owner_id=self.owner.id,password_hash=routes_folders.hash_folder_password("folder-secret"))
        self.db.add(folder); self.db.flush(); self.file.folder_id=folder.id; self.db.commit()
        active_user=[self.owner]
        app=FastAPI(); app.include_router(routes_files.router)
        app.dependency_overrides[auth.get_current_user]=lambda:active_user[0]
        app.dependency_overrides[auth.get_db]=lambda:self.db
        path=f"/files/{self.file.id}/versions/{self.previous.id}/restore"
        with TestClient(app) as client:
            denied=client.post(path,json={})
            self.db.refresh(self.file)
            self.assertEqual(denied.status_code,403)
            self.assertEqual(self.file.stored_name,"current.upload")
            active_user[0]=self.other
            unauthorized=client.post(path,json={"folder_password":"folder-secret"})
        self.assertEqual(unauthorized.status_code,404)
        active_user[0]=self.owner
        with TestClient(app) as client:
            allowed=client.post(path,json={"folder_password":"folder-secret"})
        self.assertEqual(allowed.status_code,200,allowed.text)

    def test_http_empty_trash_route_and_existing_file_delete_route(self):
        import app.routes_files as routes_files
        app=FastAPI(); app.include_router(routes_files.router)
        app.dependency_overrides[auth.get_current_user]=lambda:self.owner
        app.dependency_overrides[auth.get_db]=lambda:self.db
        with patch("app.routes_files._permanently_delete_trashed") as remove, patch("app.routes_files.record_activity"):
            with TestClient(app) as client:
                active=client.delete(f"/files/{self.file.id}")
                self.db.refresh(self.file)
                self.assertEqual(active.status_code,204)
                self.assertIsNotNone(self.file.deleted_at)
                emptied=client.delete("/files/trash")
        self.assertEqual(emptied.status_code,200,emptied.text)
        self.assertEqual(emptied.json()["deleted_count"],1)
        remove.assert_called_once()

    def test_empty_trash_retains_parent_folder_protected_file_but_deletes_plain_file(self):
        import app.routes_files as routes_files
        folder=Folder(name="Locked",owner_id=self.owner.id,password_hash=routes_folders.hash_folder_password("folder-secret"))
        self.db.add(folder); self.db.flush()
        self.file.folder_id=folder.id; self.file.deleted_at=datetime.now(timezone.utc).replace(tzinfo=None)
        plain=StoredFile(
            original_name="plain.txt",stored_name="plain.upload",content_type="text/plain",size_bytes=3,
            owner_id=self.owner.id,deleted_at=datetime.now(timezone.utc).replace(tzinfo=None),
            encryption_version=1,wrapped_data_key="plain-key",encryption_key_id="key-1",storage_backend="local",
        )
        self.db.add(plain); self.db.commit()
        (Path(self.temp.name)/self.file.stored_name).write_bytes(b"protected-ciphertext")
        (Path(self.temp.name)/plain.stored_name).write_bytes(b"plain-ciphertext")
        with patch("app.routes_files.record_activity"):
            result=routes_files.empty_trash(current_user=self.owner,db=self.db)
        self.db.expire_all()
        self.assertEqual(result["deleted_count"],1)
        self.assertEqual(result["protected_retained_count"],1)
        self.assertEqual(result["protected_retained"][0]["protection_reason"],"folder_password")
        self.assertIsNotNone(self.db.get(StoredFile,self.file.id))
        self.assertTrue((Path(self.temp.name)/self.file.stored_name).exists())
        self.assertIsNone(self.db.get(StoredFile,plain.id))
        self.assertFalse((Path(self.temp.name)/plain.stored_name).exists())

    def test_permanent_delete_of_folder_protected_trash_requires_folder_password(self):
        import app.routes_files as routes_files
        folder=Folder(name="Locked",owner_id=self.owner.id,password_hash=routes_folders.hash_folder_password("folder-secret"))
        self.db.add(folder); self.db.flush()
        self.file.folder_id=folder.id; self.file.deleted_at=datetime.now(timezone.utc).replace(tzinfo=None)
        (Path(self.temp.name)/self.file.stored_name).write_bytes(b"encrypted")
        self.db.commit()
        app=FastAPI(); app.include_router(routes_files.router)
        app.dependency_overrides[auth.get_current_user]=lambda:self.owner
        app.dependency_overrides[auth.get_db]=lambda:self.db
        path=f"/files/trash/{self.file.id}"
        with TestClient(app) as client:
            missing=client.request("DELETE",path,json={})
            wrong=client.request("DELETE",path,json={"folder_password":"wrong"})
            self.db.refresh(self.file)
            self.assertEqual(missing.status_code,403)
            self.assertEqual(wrong.status_code,403)
            self.assertIsNotNone(self.db.get(StoredFile,self.file.id))
            self.assertTrue((Path(self.temp.name)/self.file.stored_name).exists())
            deleted=client.request("DELETE",path,json={"folder_password":"folder-secret"})
        self.assertEqual(deleted.status_code,204,deleted.text)
        self.assertIsNone(self.db.get(StoredFile,self.file.id))
        self.assertFalse((Path(self.temp.name)/self.file.stored_name).exists())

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
