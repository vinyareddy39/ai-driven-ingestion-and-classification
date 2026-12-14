"""Authentication interface and dependencies."""

from fastapi import Depends, HTTPException, status
from app.core.jwt_auth import get_current_user, hash_password, verify_password, create_token, decode_token
from app.models.db import UserModel

def require_role(role):
    allowed = {str(r).lower() for r in role} if isinstance(role, (list, tuple, set)) else {str(role).lower()}
    def role_checker(user: UserModel = Depends(get_current_user)):
        user_role = str(getattr(user, "role", "uploader") or "uploader").lower()
        if user_role not in allowed:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions")
        return user
    return role_checker

def get_configured_tokens():
    return []

__all__ = [
    "get_current_user",
    "hash_password",
    "verify_password",
    "create_token",
    "decode_token",
    "require_role",
    "get_configured_tokens",
    "UserModel",
]
