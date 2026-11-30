import json
import secrets
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.activity import ACTIVITY_COLLECTION, record_activity
from app.auth import get_current_user, get_db, verify_password
from app.models import FileShare, Folder, FolderShare, LinkedProvider, StoredFile, User, UserPreference
from app.rate_limit import client_address
from app.schemas import DeletionRequestConfirmation, ProfileUpdateRequest, PreferencesUpdateRequest
from app.database import mongo_db, redis_client


router = APIRouter(prefix="/account", tags=["User Settings"])

ACTIVITY_EXPORT_FIELDS = frozenset({
    "event_type", "description", "details", "created_at", "status",
    "provider", "file_id", "folder_id", "target_email", "target_name",
    "severity",
})


def account_activity_export_projection() -> dict[str, int]:
    """Return a MongoDB-valid, explicit inclusion projection."""
    projection = {"_id": 0, **{field: 1 for field in sorted(ACTIVITY_EXPORT_FIELDS)}}
    included = {key for key, value in projection.items() if value == 1}
    excluded = {key for key, value in projection.items() if value == 0 and key != "_id"}
    if included and excluded:
        raise ValueError("MongoDB projections cannot mix inclusion and exclusion fields.")
    return projection

DEFAULT_PREFERENCES = {
    "appearance": {"theme": "dark", "density": "comfortable", "sidebar_collapsed": False},
    "notifications": {"in_app": {"sharing": True, "collaboration": True, "expirations": True}},
    "files": {"view": "list", "sort_by": "created_at", "sort_direction": "desc", "confirm_delete": True},
    "accessibility": {"reduce_motion": None, "text_scale": 100, "high_contrast": False},
}


def _validate_preferences(incoming: dict) -> dict:
    if not isinstance(incoming, dict) or set(incoming) - set(DEFAULT_PREFERENCES):
        raise HTTPException(status_code=422, detail="Unsupported settings category.")
    result = json.loads(json.dumps(DEFAULT_PREFERENCES))
    for group, values in incoming.items():
        if not isinstance(values, dict):
            raise HTTPException(status_code=422, detail="Settings must be objects.")
        allowed = DEFAULT_PREFERENCES[group]
        if set(values) - set(allowed):
            raise HTTPException(status_code=422, detail=f"Unsupported {group} setting.")
        merged = {**allowed, **values}
        if group == "appearance":
            if merged["theme"] != "dark" or merged["density"] not in {"comfortable", "compact"} or not isinstance(merged["sidebar_collapsed"], bool):
                raise HTTPException(status_code=422, detail="Choose supported appearance settings.")
        elif group == "files":
            if merged["view"] not in {"list", "grid"} or merged["sort_by"] not in {"name", "created_at", "size"} or merged["sort_direction"] not in {"asc", "desc"} or not isinstance(merged["confirm_delete"], bool):
                raise HTTPException(status_code=422, detail="Choose supported file preferences.")
        elif group == "accessibility":
            if (merged["reduce_motion"] is not None and not isinstance(merged["reduce_motion"], bool)) or merged["text_scale"] not in {90, 100, 110, 120} or not isinstance(merged["high_contrast"], bool):
                raise HTTPException(status_code=422, detail="Choose supported accessibility preferences.")
        elif group == "notifications":
            if set(values) - {"in_app"} or not isinstance(merged.get("in_app"), dict) or set(merged["in_app"]) - set(DEFAULT_PREFERENCES["notifications"]["in_app"]) or any(not isinstance(value, bool) for value in merged["in_app"].values()):
                raise HTTPException(status_code=422, detail="Choose supported notification preferences.")
        result[group] = merged
    return result


def _preference_record(user_id: int, db: Session) -> UserPreference | None:
    return db.query(UserPreference).filter(UserPreference.user_id == user_id).first()


def _cache_notification_preferences(user_id: int, preferences: dict) -> None:
    try:
        redis_client.setex(
            f"user-notification-preferences:{user_id}",
            300,
            json.dumps(preferences, separators=(",", ":")),
        )
    except Exception:
        pass


@router.get("")
def get_account_settings(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _preference_record(current_user.id, db)
    preferences = json.loads(row.preferences_json) if row else DEFAULT_PREFERENCES
    providers = sorted({row.provider for row in db.query(LinkedProvider).filter(LinkedProvider.user_id == current_user.id).all()} | ({current_user.auth_provider} if current_user.auth_provider in {"google", "microsoft"} else set()))
    return {
        "profile": {"id": current_user.id, "full_name": current_user.full_name, "email": current_user.email, "role": current_user.role, "auth_provider": current_user.auth_provider, "password_configured": bool(current_user.hashed_password), "created_at": current_user.created_at, "status": "Not tracked"},
        "preferences": preferences,
        "connected_providers": providers,
    }


@router.patch("/profile")
def update_profile(data: ProfileUpdateRequest, request: Request, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    name = data.full_name.strip()
    if len(name) < 2:
        raise HTTPException(status_code=422, detail="Enter a name with at least two characters.")
    if name == current_user.full_name:
        return {"full_name": current_user.full_name}
    current_user.full_name = name
    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail="Profile could not be updated.") from exc
    record_activity("account_settings_changed", current_user.id, username=name, ip_address=client_address(request), details="Display name updated.")
    return {"full_name": current_user.full_name}


@router.put("/preferences")
def update_preferences(data: PreferencesUpdateRequest, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _preference_record(current_user.id, db)
    existing = json.loads(row.preferences_json) if row else DEFAULT_PREFERENCES
    preferences = _validate_preferences({**existing, **data.preferences})
    if row is None:
        row = UserPreference(user_id=current_user.id, preferences_json=json.dumps(preferences, separators=(",", ":")))
        db.add(row)
    else:
        row.preferences_json = json.dumps(preferences, separators=(",", ":"))
    db.commit()
    _cache_notification_preferences(current_user.id, preferences)
    record_activity("account_settings_changed", current_user.id, details="Personal preferences updated.")
    return {"preferences": preferences}


@router.post("/preferences/reset")
def reset_preferences(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _preference_record(current_user.id, db)
    if row is None:
        row = UserPreference(user_id=current_user.id, preferences_json=json.dumps(DEFAULT_PREFERENCES, separators=(",", ":")))
        db.add(row)
    else:
        row.preferences_json = json.dumps(DEFAULT_PREFERENCES, separators=(",", ":"))
    db.commit()
    _cache_notification_preferences(current_user.id, DEFAULT_PREFERENCES)
    record_activity("account_settings_changed", current_user.id, details="Personal preferences reset.")
    return {"preferences": DEFAULT_PREFERENCES}


@router.get("/export")
def export_account_data(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    files = db.query(StoredFile).filter(StoredFile.owner_id == current_user.id).all()
    folders = db.query(Folder).filter(Folder.owner_id == current_user.id).all()
    file_shares = db.query(FileShare).filter(FileShare.owner_id == current_user.id).all()
    folder_shares = db.query(FolderShare).filter(FolderShare.owner_id == current_user.id).all()
    activity_fields = account_activity_export_projection()
    activity = list(mongo_db[ACTIVITY_COLLECTION].find({"user_id": current_user.id}, activity_fields).sort("created_at", -1).limit(500))
    row = _preference_record(current_user.id, db)
    payload = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "profile": {"full_name": current_user.full_name, "email": current_user.email, "role": current_user.role, "auth_provider": current_user.auth_provider, "created_at": current_user.created_at.isoformat() if current_user.created_at else None},
        "preferences": json.loads(row.preferences_json) if row else DEFAULT_PREFERENCES,
        "files": [{"name": item.original_name, "content_type": item.content_type, "size_bytes": item.size_bytes, "created_at": item.created_at.isoformat() if item.created_at else None, "deleted": item.deleted_at is not None} for item in files],
        "folders": [{"name": item.name, "created_at": item.created_at.isoformat() if item.created_at else None} for item in folders],
        "shares_created": [{"file_id": share.file_id, "recipient_email": share.recipient_email, "permission": share.permission, "revoked": share.revoked, "created_at": share.created_at.isoformat() if share.created_at else None, "expires_at": share.expires_at.isoformat() if share.expires_at else None} for share in file_shares],
        "folder_shares_created": [{"folder_id": share.folder_id, "recipient_email": share.recipient_email, "permission": share.permission, "revoked": share.revoked, "created_at": share.created_at.isoformat() if share.created_at else None, "expires_at": share.expires_at.isoformat() if share.expires_at else None} for share in folder_shares],
        "recent_activity": [
            {
                key: (value.isoformat() if hasattr(value, "isoformat") else value)
                for key, value in event.items()
                if key in ACTIVITY_EXPORT_FIELDS
            }
            for event in activity
        ],
    }
    return JSONResponse(payload, headers={"Content-Disposition": "attachment; filename=trustshare-account-export.json", "Cache-Control": "no-store"})


@router.get("/deletion-request")
def get_deletion_request(current_user: User = Depends(get_current_user)):
    row = mongo_db["account_deletion_requests"].find_one(
        {"user_id": current_user.id, "status": "pending_manual_review"},
        {"_id": 0, "request_id": 1, "requested_at": 1, "status": 1},
    )
    return {"request": row}


@router.post("/deletion-request", status_code=202)
def request_account_deletion(data: DeletionRequestConfirmation, current_user: User = Depends(get_current_user)):
    if data.confirmation != "DELETE":
        raise HTTPException(status_code=422, detail="Type DELETE to confirm this request.")
    if not current_user.hashed_password:
        raise HTTPException(
            status_code=403,
            detail=(
                "This account has no password-based reauthentication method. "
                "Contact support to request manual account-deletion review."
            ),
        )
    if not data.current_password or not verify_password(data.current_password, current_user.hashed_password):
        raise HTTPException(status_code=403, detail="Current password is incorrect.")
    collection = mongo_db["account_deletion_requests"]
    existing = collection.find_one({"user_id": current_user.id, "status": "pending_manual_review"}, {"_id": 0})
    if existing:
        return {"request_id": existing["request_id"], "status": existing["status"], "message": "A request is already awaiting manual review. No account data has been deleted."}
    request_id = secrets.token_urlsafe(18)
    requested_at = datetime.now(timezone.utc)
    collection.insert_one({"request_id": request_id, "user_id": current_user.id, "status": "pending_manual_review", "requested_at": requested_at})
    record_activity("account_deletion_requested", current_user.id, details="Account deletion request submitted for manual review.")
    return {"request_id": request_id, "status": "pending_manual_review", "message": "Request submitted for manual review. No account data or files were deleted."}


@router.delete("/deletion-request/{request_id}")
def cancel_account_deletion_request(request_id: str, current_user: User = Depends(get_current_user)):
    result = mongo_db["account_deletion_requests"].update_one(
        {"request_id": request_id, "user_id": current_user.id, "status": "pending_manual_review"},
        {"$set": {"status": "cancelled", "cancelled_at": datetime.now(timezone.utc)}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="Pending deletion request not found.")
    record_activity("account_deletion_request_cancelled", current_user.id, details="Account deletion request cancelled.")
    return {"status": "cancelled"}
