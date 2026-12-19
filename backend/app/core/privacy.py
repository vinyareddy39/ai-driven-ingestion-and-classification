"""Per-request/per-worker privacy scope for controlling outside AI service calls."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import os
from typing import Any, Iterator, Optional

_user_allow_external_ai: ContextVar[Optional[bool]] = ContextVar("user_allow_external_ai", default=None)


def server_external_ai_enabled() -> bool:
    """Return True if the server configuration permits external AI calls."""
    try:
        from app.core.settings import get_app_settings

        if bool(getattr(get_app_settings(), "ENABLE_EXTERNAL_AI", False)):
            return True
    except Exception:
        pass
    return os.getenv("ENABLE_EXTERNAL_AI", "false").strip().lower() in ("1", "true", "yes")


def is_external_ai_allowed() -> bool:
    """Return True only if both server config and the active user's privacy setting allow outside AI."""
    if not server_external_ai_enabled():
        return False
    user_pref = _user_allow_external_ai.get()
    if user_pref is False:
        return False
    return True


def set_user_external_ai(allow_external_ai: Optional[bool]) -> Any:
    """Set the external AI privacy preference in the current context and return the reset token."""
    return _user_allow_external_ai.set(allow_external_ai)


def reset_user_external_ai(token: Any) -> None:
    """Restore the previous external AI privacy preference from a token."""
    if token is not None:
        _user_allow_external_ai.reset(token)


@contextmanager
def external_ai_scope(allow_external_ai: Optional[bool]) -> Iterator[None]:
    """Bind the active user's external AI privacy preference to the current execution context."""
    token = _user_allow_external_ai.set(allow_external_ai)
    try:
        yield
    finally:
        _user_allow_external_ai.reset(token)
