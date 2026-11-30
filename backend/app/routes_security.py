
import os
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.auth import get_current_user, get_db, hash_password, verify_password
from app.activity import ACTIVITY_COLLECTION, NOTIFICATION_COLLECTION, record_activity
from app.models import AuthSession, FileShare, Folder, FolderShare, StoredFile, User
from app.services.encryption_service import keyring_configured
from app.schemas import ChangePasswordRequest
from app.database import mongo_db
from app.rate_limit import client_address, enforce_auth_rate_limit


router = APIRouter(prefix="/security", tags=["Security"])


@router.get("/overview")
def security_overview(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    sessions = db.query(AuthSession).filter(
        AuthSession.user_id == current_user.id,
        AuthSession.revoked_at.is_(None),
        AuthSession.expires_at > now,
    ).count()
    file_shares = db.query(FileShare).filter(FileShare.owner_id == current_user.id).all()
    folder_shares = db.query(FolderShare).filter(FolderShare.owner_id == current_user.id).all()
    active_shares = 0
    expiring_shares = 0
    for share in [*file_shares, *folder_shares]:
        expiry = getattr(share, "expires_at", None)
        if share.revoked or (expiry is not None and expiry <= now):
            continue
        active_shares += 1
        if expiry is not None and expiry <= now + timedelta(days=7):
            expiring_shares += 1
    recent = list(mongo_db[ACTIVITY_COLLECTION].find(
        {"user_id": current_user.id, "event_type": {"$in": ["login_success", "login_failed", "logout", "password_changed", "session_revoked", "file_share_created", "file_share_revoked"]}},
        {"_id": 0, "event_type": 1, "description": 1, "created_at": 1, "status": 1, "provider": 1},
    ).sort("created_at", -1).limit(5))
    return {
        "account": {"role": current_user.role, "provider": current_user.auth_provider, "created_at": current_user.created_at},
        "password": {"configured": bool(current_user.hashed_password), "status": "Configured" if current_user.hashed_password else "OAuth only"},
        "two_factor": {"enabled": False, "status": "Unsupported", "details": "TOTP enrollment and secure secret storage are not implemented in this deployment."},
        "sessions": {"active_count": sessions, "current_session_id": getattr(current_user, "_session_id", None)},
        "sharing": {"active_count": active_shares, "expiring_within_7_days": expiring_shares},
        "recent_activity": recent,
    }


@router.post("/password")
def change_password(data: ChangePasswordRequest, request: Request, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    enforce_auth_rate_limit("password-change", request)
    if not current_user.hashed_password:
        raise HTTPException(status_code=409, detail="This OAuth-only account does not have a local password.")
    if not verify_password(data.current_password, current_user.hashed_password):
        record_activity("password_change_failed", current_user.id, ip_address=client_address(request), status="failed", severity="warning")
        raise HTTPException(status_code=403, detail="Current password is incorrect.")
    if data.new_password != data.confirm_password:
        raise HTTPException(status_code=422, detail="New password confirmation does not match.")
    if data.new_password == data.current_password:
        raise HTTPException(status_code=422, detail="Choose a password different from your current password.")
    # Lock sessions before changing the User row. Google-link callbacks use
    # the same AuthSession -> User order, so password changes serialize with
    # a callback without creating an inverted lock order.
    active_sessions = (
        db.query(AuthSession)
        .filter(AuthSession.user_id == current_user.id, AuthSession.revoked_at.is_(None))
        .order_by(AuthSession.session_id)
        .with_for_update()
        .all()
    )
    revoked_at = datetime.now(timezone.utc).replace(tzinfo=None)
    for auth_session in active_sessions:
        auth_session.revoked_at = revoked_at
    current_user.hashed_password = hash_password(data.new_password)
    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail="Password could not be updated.") from exc
    record_activity("password_changed", current_user.id, ip_address=client_address(request))
    return {"status": "password_changed", "sessions_revoked": True}


@router.get("/sessions")
def list_sessions(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = db.query(AuthSession).filter(
        AuthSession.user_id == current_user.id,
        AuthSession.revoked_at.is_(None),
        AuthSession.expires_at > now,
    ).order_by(AuthSession.last_active_at.desc()).all()
    return [{
        "session_id": row.session_id,
        "user_agent": row.user_agent or "Device unavailable",
        "ip_address": row.ip_address,
        "created_at": row.created_at,
        "last_active_at": row.last_active_at,
        "expires_at": row.expires_at,
        "is_current": row.session_id == getattr(current_user, "_session_id", None),
    } for row in rows]


@router.delete("/sessions/{session_id}")
def revoke_session(session_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    session = db.query(AuthSession).filter(AuthSession.session_id == session_id, AuthSession.user_id == current_user.id, AuthSession.revoked_at.is_(None)).with_for_update().first()
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    session.revoked_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    record_activity("session_revoked", current_user.id, details="A session was revoked.")
    return {"status": "revoked", "current_session": session_id == getattr(current_user, "_session_id", None)}


@router.post("/sessions/revoke-others")
def revoke_other_sessions(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    current_id = getattr(current_user, "_session_id", None)
    changed = db.query(AuthSession).filter(AuthSession.user_id == current_user.id, AuthSession.revoked_at.is_(None), AuthSession.session_id != current_id).update(
        {AuthSession.revoked_at: datetime.now(timezone.utc).replace(tzinfo=None)}, synchronize_session=False
    )
    db.commit()
    record_activity("sessions_revoked", current_user.id, details="Other active sessions were revoked.")
    return {"status": "revoked", "count": changed}


@router.post("/sessions/revoke-all")
def revoke_all_sessions(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    changed = db.query(AuthSession).filter(AuthSession.user_id == current_user.id, AuthSession.revoked_at.is_(None)).update(
        {AuthSession.revoked_at: datetime.now(timezone.utc).replace(tzinfo=None)}, synchronize_session=False
    )
    current_user.session_version = int(getattr(current_user, "session_version", 0) or 0) + 1
    db.commit()
    record_activity("sessions_revoked", current_user.id, details="All active sessions were revoked.")
    return {"status": "revoked", "count": changed}


@router.get("/activity")
def security_activity(category: str = "all", limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0), current_user: User = Depends(get_current_user)):
    categories = {
        "login": ["login_success", "login_failed", "logout"],
        "password": ["password_changed", "password_change_failed", "password_recovery_requested", "password_recovery_completed"],
        "session": ["session_created", "session_revoked", "sessions_revoked"],
        "sharing": ["file_share_created", "file_share_revoked", "file_share_changed", "folder_access_granted", "folder_access_changed", "folder_access_revoked"],
        "files": ["file_trashed", "file_restored", "file_permanently_deleted", "trash_emptied", "trash_partially_emptied", "trash_empty_failed", "file_password_validation_failed", "protected_file_operation_succeeded", "protected_file_operation_failed"],
    }
    query = {"user_id": current_user.id}
    if category != "all":
        if category not in categories:
            raise HTTPException(status_code=422, detail="Unsupported security activity filter.")
        query["event_type"] = {"$in": categories[category]}
    collection = mongo_db[ACTIVITY_COLLECTION]
    rows = list(collection.find(query, {"_id": 0, "user_id": 0, "ip_address": 0}).sort("created_at", -1).skip(offset).limit(limit))
    safe_fields = {"event_type", "status", "description", "details", "created_at", "severity", "target_name", "target_email", "provider", "file_id", "folder_id"}
    safe_rows = [{key: value for key, value in row.items() if key in safe_fields} for row in rows]
    return {"events": safe_rows, "total": collection.count_documents(query), "offset": offset, "limit": limit}


@router.get("/alerts")
def security_alerts(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0), unread_only: bool = False, current_user: User = Depends(get_current_user)):
    query = {"user_id": current_user.id, "notification_type": {"$in": ["security_alert", "share_expiring", "share_expiry_reminder", "file_share_revoked", "file_share_changed", "new_login"]}}
    if unread_only:
        query["read"] = False
    collection = mongo_db[NOTIFICATION_COLLECTION]
    rows = list(collection.find(query, {"_id": 0, "user_id": 0}).sort("created_at", -1).skip(offset).limit(limit))
    return {"alerts": rows, "total": collection.count_documents(query), "offset": offset, "limit": limit}


@router.post("/alerts/read-all")
def mark_security_alerts_read(current_user: User = Depends(get_current_user)):
    result = mongo_db[NOTIFICATION_COLLECTION].update_many(
        {"user_id": current_user.id, "read": False, "notification_type": {"$in": ["security_alert", "share_expiring", "share_expiry_reminder", "file_share_revoked", "file_share_changed", "new_login"]}},
        {"$set": {"read": True}},
    )
    return {"status": "read", "updated": result.modified_count}


@router.post("/alerts/{notification_id}/read")
def mark_security_alert_read(notification_id: str, current_user: User = Depends(get_current_user)):
    result = mongo_db[NOTIFICATION_COLLECTION].update_one(
        {"notification_id": notification_id, "user_id": current_user.id, "notification_type": {"$in": ["security_alert", "share_expiring", "share_expiry_reminder", "file_share_revoked", "file_share_changed", "new_login"]}},
        {"$set": {"read": True}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="Security alert not found.")
    return {"status": "read"}


@router.get("/sharing")
def sharing_security(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    entries = []
    for share in db.query(FileShare).filter(FileShare.owner_id == current_user.id).order_by(FileShare.created_at.desc()).all():
        file = db.query(StoredFile).filter(StoredFile.id == share.file_id, StoredFile.owner_id == current_user.id).first()
        if file is None:
            continue
        expiry = share.expires_at
        status = "Revoked" if share.revoked else "Expired" if expiry and expiry <= now else "Expiring" if expiry and expiry <= now + timedelta(days=7) else "Active"
        entries.append({"id": share.id, "kind": "file", "resource_id": file.id, "name": file.original_name, "recipient": share.recipient_email, "permission": share.permission, "created_at": share.created_at, "expires_at": expiry, "status": status})
    for share in db.query(FolderShare).filter(FolderShare.owner_id == current_user.id).order_by(FolderShare.created_at.desc()).all():
        folder = db.query(Folder).filter(Folder.id == share.folder_id, Folder.owner_id == current_user.id).first()
        if folder is None:
            continue
        expiry = share.expires_at
        status = "Revoked" if share.revoked else "Expired" if expiry and expiry <= now else "Expiring" if expiry and expiry <= now + timedelta(days=7) else "Active"
        entries.append({"id": share.id, "kind": "folder", "resource_id": folder.id, "name": folder.name, "recipient": share.recipient_email, "permission": share.permission, "created_at": share.created_at, "expires_at": expiry, "status": status})
    return {"shares": entries, "summary": {"active": sum(row["status"] in {"Active", "Expiring"} for row in entries), "expiring": sum(row["status"] == "Expiring" for row in entries)}}


@router.get("/status")
def security_status(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return safe feature metadata without exposing provider secrets."""
    del current_user

    google_configured = bool(
        os.getenv("GOOGLE_CLIENT_ID") and os.getenv("GOOGLE_CLIENT_SECRET")
    )
    microsoft_configured = bool(
        os.getenv("MICROSOFT_CLIENT_ID") and os.getenv("MICROSOFT_CLIENT_SECRET")
    )
    encryption_configured = keyring_configured()

    legacy_file_count = (
        db.query(StoredFile)
        .filter(StoredFile.encryption_version == 0)
        .count()
    )

    storage_backend = os.getenv(
        "FILE_STORAGE_BACKEND", "local"
    ).strip().lower()

    cloud_configured = False
    cloud_dependency_available = True
    cloud_details = ""

    if storage_backend == "azure":
        account_configured = bool(
            os.getenv("AZURE_STORAGE_ACCOUNT_URL", "").strip()
            or os.getenv("AZURE_STORAGE_ACCOUNT_NAME", "").strip()
        )
        container_configured = bool(
            os.getenv("AZURE_STORAGE_CONTAINER", "").strip()
        )
        cloud_configured = account_configured and container_configured

        try:
            import azure.identity  # noqa: F401
            import azure.storage.blob  # noqa: F401
        except ImportError:
            cloud_dependency_available = False

        if not cloud_configured:
            cloud_details = (
                "Configure AZURE_STORAGE_ACCOUNT_NAME (or "
                "AZURE_STORAGE_ACCOUNT_URL) and AZURE_STORAGE_CONTAINER."
            )
        elif not cloud_dependency_available:
            cloud_details = (
                "Install azure-identity and azure-storage-blob in the "
                "backend environment."
            )
        else:
            cloud_details = (
                "Azure Blob Storage is selected for new uploads. "
                "Azure authentication and private-container access have "
                "been verified separately; runtime operations still depend "
                "on the configured identity and blob permissions."
            )

    elif storage_backend == "s3":
        cloud_configured = bool(
            os.getenv("S3_BUCKET", "").strip()
            and os.getenv("AWS_REGION", "").strip()
        )

        try:
            import boto3  # noqa: F401
        except ImportError:
            cloud_dependency_available = False

        if not cloud_configured:
            cloud_details = (
                "Configure FILE_STORAGE_BACKEND=s3, S3_BUCKET, "
                "AWS_REGION, and AWS credentials or an appropriate role."
            )
        elif not cloud_dependency_available:
            cloud_details = "Install boto3 to use Amazon S3."
        else:
            cloud_details = (
                "Amazon S3 is selected for new uploads. Runtime access "
                "depends on the configured AWS credentials or role."
            )

    else:
        cloud_details = (
            "Local storage is selected. Cloud storage is not enabled "
            "for new uploads."
        )

    if storage_backend == "local":
        cloud_status = "Not selected"
    elif not cloud_configured:
        cloud_status = "Configuration required"
    elif not cloud_dependency_available:
        cloud_status = "Dependency required"
    else:
        cloud_status = "Configured"

    return {
        "features": {
            "file_encryption": {
                "status": (
                    "Active"
                    if encryption_configured and legacy_file_count == 0
                    else "Partial"
                    if encryption_configured
                    else "Configuration required"
                ),
                "details": (
                    f"New uploads use AES-256-GCM envelope encryption. "
                    f"{legacy_file_count} legacy file(s) still need "
                    "encryption migration."
                    if encryption_configured
                    else "Set FILE_KEY_ENCRYPTION_KEY before encrypted "
                    "uploads can be stored."
                ),
            },
            "cloud_storage": {
                "status": cloud_status,
                "details": cloud_details,
            },
            "https_tls": {
                "status": (
                    "Active"
                    if request.url.scheme == "https"
                    else "Deployment dependent"
                ),
                "details": (
                    "TLS is only verified for this request when its ASGI "
                    "URL scheme is HTTPS. Configure and trust the reverse "
                    "proxy explicitly in production."
                ),
            },
            "jwt": {
                "status": "Active",
                "details": (
                    "Bearer tokens are signature-validated with a "
                    "configured algorithm and expiry. Access-token "
                    "lifetime is controlled by ACCESS_TOKEN_EXPIRE_MINUTES."
                ),
            },
            "oauth": {
                "status": (
                    "Active"
                    if google_configured or microsoft_configured
                    else "Configuration required"
                ),
                "details": (
                    "Configured providers: "
                    + (
                        ", ".join(
                            name
                            for name, enabled in (
                                ("Google", google_configured),
                                ("Microsoft", microsoft_configured),
                            )
                            if enabled
                        )
                        or "none"
                    )
                ),
                "providers": {
                    "google": google_configured,
                    "microsoft": microsoft_configured,
                },
            },
            "rbac": {
                "status": "Active",
                "details": (
                    "Protected routes enforce backend roles; file and "
                    "folder routes separately check ownership, active "
                    "grants, and protected-folder unlocks."
                ),
            },
            "temporary_links": {
                "status": "Active",
                "details": (
                    "File and folder share grants can have a UTC expiration "
                    "time and are checked on every link access; owners can "
                    "revoke them before expiry."
                ),
            },
            "download_tracking": {
                "status": "Partial",
                "details": (
                    "Download events are recorded when a download response "
                    "is prepared. The activity store is best effort and "
                    "does not confirm client receipt."
                ),
            },
            "audit_logging": {
                "status": "Partial",
                "details": (
                    "Server-side activity events are written to MongoDB "
                    "on a best-effort basis; storage failures are logged "
                    "by the service."
                ),
            },
            "secure_tokens": {
                "status": "Active",
                "details": (
                    "Folder-unlock and recovery tokens use Python's "
                    "cryptographically secure secrets.token_urlsafe "
                    "generator."
                ),
            },
            "key_rotation": {
                "status": "Partial",
                "details": (
                    "Versioned wrapping-key IDs are stored with encrypted "
                    "file metadata. Rotation requires keeping old keys in "
                    "FILE_KEY_ENCRYPTION_KEYS until all file DEKs have "
                    "been rewrapped."
                ),
            },
        }
    }
