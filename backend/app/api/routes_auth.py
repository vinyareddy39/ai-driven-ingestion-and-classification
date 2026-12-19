"""User registration, login, Google Sign-In, account linking, logout, and current user profile routes."""

import hashlib
import os
import re
import secrets
import time
from collections import defaultdict, deque
import json
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.jwt_auth import (
    create_token,
    get_current_user,
    hash_password,
    verify_password,
)
from app.models.db import AuditEventModel, UserModel, get_db

router = APIRouter(prefix="/api", tags=["auth"])


def _parse_json_dict(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _serialize_user(user: UserModel) -> Dict[str, Any]:
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.role,
        "auth_provider": user.auth_provider,
        "google_linked": bool(user.google_sub),
        "allow_external_ai": user.allow_external_ai,
        "tour_state": _parse_json_dict(getattr(user, "tour_state", None)),
        "tips_seen": _parse_json_dict(getattr(user, "tips_seen", None)) or {},
    }


def _record_auth_audit(db: Session, user_id: str, email: str, method: str, action: str, detail: str = "") -> None:
    """Write a non-secret auth audit entry (never logs passwords or tokens)."""
    import json
    import uuid
    try:
        db.add(
            AuditEventModel(
                event_id=str(uuid.uuid4()),
                document_uid=f"auth:{user_id}",
                sha256=hashlib.sha256(email.encode("utf-8")).hexdigest(),
                event_type=action,
                stage_name=method,
                status="SUCCESS",
                payload_json=json.dumps({"user_id": user_id, "email": email, "method": method, "detail": detail}),
            )
        )
        db.commit()
    except Exception:
        db.rollback()


class RegisterRequest(BaseModel):
    name: str
    email: str
    password: str


class LoginRequest(BaseModel):
    email: str
    password: str


class UserResponse(BaseModel):
    id: str
    name: str
    email: str


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(req: RegisterRequest, db: Session = Depends(get_db)):
    name = req.name.strip()
    email = req.email.strip().lower()
    password = req.password

    if not name:
        raise HTTPException(status_code=400, detail="Enter your name.")
    if not re.match(r"^\S+@\S+\.\S+$", email):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="Password needs at least 6 characters.")

    existing = db.query(UserModel).filter(UserModel.email == email, UserModel.auth_provider == "password").first()
    if existing:
        raise HTTPException(status_code=400, detail="An account with this email already exists.")

    pw_hash = hash_password(password)
    user = UserModel(name=name, email=email, password_hash=pw_hash, auth_provider="password", role="uploader", email_verified=False)
    db.add(user)
    db.commit()
    db.refresh(user)
    _record_auth_audit(db, user.id, user.email, "password", "auth_register")

    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "message": "Registered. Now sign in.",
    }


_FAILED_LOGIN_WINDOW_SEC = 300.0
_FAILED_LOGIN_MAX = 5
_failed_login_attempts: dict[str, deque[float]] = defaultdict(deque)
_used_google_tokens: dict[str, float] = {}


def _verify_google_id_token(credential: str, expected_nonce: str) -> Dict[str, Any]:
    """Verify Google ID token signature, issuer, audience, expiry, nonce, email_verified, and replay."""
    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    if not client_id:
        raise HTTPException(status_code=503, detail="Google Sign-In is not configured on the server.")
    if not credential or not credential.strip():
        raise HTTPException(status_code=400, detail="Missing Google credential.")
    if not expected_nonce or not expected_nonce.strip():
        raise HTTPException(status_code=400, detail="Missing sign-in nonce.")

    token_hash = hashlib.sha256(credential.encode("utf-8")).hexdigest()
    now_ts = time.time()
    # Prune expired replay entries (> 1 hour)
    for k in [k for k, exp_ts in _used_google_tokens.items() if exp_ts < now_ts]:
        _used_google_tokens.pop(k, None)
    if token_hash in _used_google_tokens:
        raise HTTPException(status_code=401, detail="Google sign-in token has already been used.")

    try:
        from google.oauth2 import id_token as google_id_token  # type: ignore
        from google.auth.transport import requests as google_requests  # type: ignore

        idinfo = google_id_token.verify_oauth2_token(
            credential,
            google_requests.Request(),
            audience=client_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=f"Invalid Google sign-in token: {exc}")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=401, detail="Could not verify Google sign-in token.")

    iss = str(idinfo.get("iss") or "")
    if iss not in ("accounts.google.com", "https://accounts.google.com"):
        raise HTTPException(status_code=401, detail="Invalid Google token issuer.")
    if idinfo.get("aud") != client_id:
        raise HTTPException(status_code=401, detail="Google token audience mismatch.")
    if str(idinfo.get("nonce") or "") != expected_nonce.strip():
        raise HTTPException(status_code=401, detail="Google sign-in nonce mismatch.")
    if idinfo.get("email_verified") is not True:
        raise HTTPException(status_code=403, detail="Your Google email address is not verified.")
    sub = str(idinfo.get("sub") or "").strip()
    email = str(idinfo.get("email") or "").strip().lower()
    if not sub or not email:
        raise HTTPException(status_code=401, detail="Google token is missing required account claims.")

    exp_val = float(idinfo.get("exp") or (now_ts + 3600))
    _used_google_tokens[token_hash] = exp_val
    return idinfo


class GoogleLoginRequest(BaseModel):
    credential: str
    nonce: str


class LinkGoogleRequest(BaseModel):
    current_password: str
    credential: str
    nonce: str


@router.post("/login")
def login(req: LoginRequest, response: Response, db: Session = Depends(get_db)):
    email = req.email.strip().lower()
    password = req.password

    now = time.monotonic()
    q = _failed_login_attempts[email or "__empty__"]
    while q and (now - q[0]) > _FAILED_LOGIN_WINDOW_SEC:
        q.popleft()
    if len(q) >= _FAILED_LOGIN_MAX:
        raise HTTPException(
            status_code=429,
            detail="Too many failed login attempts. Please wait a few minutes and try again.",
        )

    user = db.query(UserModel).filter(UserModel.email == email, UserModel.auth_provider == "password").first()
    if not user or not verify_password(password, user.password_hash):
        q.append(now)
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    if user.disabled:
        raise HTTPException(status_code=403, detail="Account is disabled.")
    q.clear()

    token = create_token({"sub": user.id, "email": user.email, "name": user.name, "role": user.role, "auth_provider": "password"})
    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        samesite="lax",
        max_age=86400 * 7,
    )
    _record_auth_audit(db, user.id, user.email, "password", "auth_login")

    return {
        "token": token,
        "user": _serialize_user(user),
    }


@router.post("/auth/google")
def google_login(req: GoogleLoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    """Sign in with Google ID token. Always keys by Google 'sub' and never merges with password accounts."""
    client_ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    q = _failed_login_attempts[f"google:{client_ip}"]
    while q and (now - q[0]) > _FAILED_LOGIN_WINDOW_SEC:
        q.popleft()
    if len(q) >= _FAILED_LOGIN_MAX * 2:
        raise HTTPException(status_code=429, detail="Too many Google sign-in attempts. Please wait a few minutes.")

    try:
        idinfo = _verify_google_id_token(req.credential, req.nonce)
    except HTTPException:
        q.append(now)
        raise
    q.clear()

    sub = str(idinfo["sub"]).strip()
    email = str(idinfo["email"]).strip().lower()
    name = str(idinfo.get("name") or email.split("@")[0]).strip()

    user = db.query(UserModel).filter(UserModel.google_sub == sub).first()
    if not user:
        # Separate account keyed by google_sub with lowest permission ('uploader')
        user = UserModel(
            name=name,
            email=email,
            password_hash=hash_password(secrets.token_urlsafe(32)),
            role="uploader",
            google_sub=sub,
            auth_provider="google",
            email_verified=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    else:
        if user.disabled:
            raise HTTPException(status_code=403, detail="Account is disabled.")
        if user.email != email or user.name != name:
            user.email = email
            user.name = name
            db.commit()

    token = create_token({"sub": user.id, "email": user.email, "name": user.name, "role": user.role, "auth_provider": user.auth_provider})
    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        samesite="lax",
        max_age=86400 * 7,
    )
    _record_auth_audit(db, user.id, user.email, "google", "auth_login", f"sub={sub[:8]}...")

    return {
        "token": token,
        "user": _serialize_user(user),
    }


@router.post("/auth/link-google")
def link_google_account(
    req: LinkGoogleRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Safely link a verified Google account to an already signed-in password account after confirming password."""
    if user.auth_provider != "password":
        raise HTTPException(status_code=400, detail="Only password accounts can link a Google sign-in.")
    if not verify_password(req.current_password, user.password_hash):
        raise HTTPException(status_code=401, detail="Current password is incorrect.")

    idinfo = _verify_google_id_token(req.credential, req.nonce)
    sub = str(idinfo["sub"]).strip()
    existing_google = db.query(UserModel).filter(UserModel.google_sub == sub, UserModel.id != user.id).first()
    if existing_google:
        raise HTTPException(status_code=409, detail="This Google account is already linked to another user.")

    user.google_sub = sub
    user.email_verified = True
    db.commit()
    _record_auth_audit(db, user.id, user.email, "google_link", "auth_link_google")
    return {"ok": True, "google_linked": True, "linked_email": str(idinfo["email"]).lower()}


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie("access_token")
    return {"message": "Logged out"}


@router.get("/me")
def get_me(user: UserModel = Depends(get_current_user)):
    return _serialize_user(user)


class OnboardingStateRequest(BaseModel):
    tour_name: Optional[str] = "welcome_tour"
    tour_version: Optional[int] = 1
    tour_status: Optional[str] = None  # "completed" | "skipped"
    tip_key: Optional[str] = None
    reset_tips: Optional[bool] = False


@router.put("/me/onboarding")
def update_my_onboarding(
    req: OnboardingStateRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if req.tour_status in ("completed", "skipped"):
        state = {
            "tour_name": req.tour_name or "welcome_tour",
            "version": int(req.tour_version or 1),
            "status": req.tour_status,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        user.tour_state = json.dumps(state)

    if req.reset_tips:
        user.tips_seen = json.dumps({})
    elif req.tip_key:
        current_tips = _parse_json_dict(getattr(user, "tips_seen", None)) or {}
        current_tips[str(req.tip_key)] = True
        user.tips_seen = json.dumps(current_tips)

    db.commit()
    return {
        "ok": True,
        "tour_state": _parse_json_dict(user.tour_state),
        "tips_seen": _parse_json_dict(user.tips_seen) or {},
    }


class PrivacyPreferenceRequest(BaseModel):
    allow_external_ai: bool


@router.put("/me/privacy")
def update_my_privacy(
    req: PrivacyPreferenceRequest,
    user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    user.allow_external_ai = bool(req.allow_external_ai)
    db.commit()
    _record_auth_audit(
        db,
        user.id,
        user.email,
        "privacy",
        "privacy_preference_updated",
        detail=f"allow_external_ai={user.allow_external_ai}",
    )
    return {"ok": True, "allow_external_ai": user.allow_external_ai}
