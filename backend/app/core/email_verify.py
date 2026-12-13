"""Provider-neutral recipient email verification, 24h DB cache, MX check, and signed webhook verification."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

import httpx
from sqlalchemy.orm import Session

from app.models.db import EmailVerificationModel

logger = logging.getLogger("email_verify")

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")

DISPOSABLE_DOMAINS = {
    "mailinator.com", "tempmail.com", "temp-mail.org", "10minutemail.com",
    "guerrillamail.com", "guerrillamail.net", "sharklasers.com", "yopmail.com",
    "trashmail.com", "getnada.com", "throwawaymail.com", "dispostable.com",
    "fakeinbox.com", "maildrop.cc", "mintemail.com", "mohmal.com",
    "tempail.com", "emailondeck.com", "burnermail.io", "inboxbear.com",
    "trashmail.net", "mytemp.email", "tempr.email", "dropmail.me",
}

COMMON_DOMAIN_TYPOS = {
    "gmial.com": "gmail.com",
    "gmal.com": "gmail.com",
    "gamil.com": "gmail.com",
    "gnail.com": "gmail.com",
    "gmaill.com": "gmail.com",
    "gmail.con": "gmail.com",
    "gmail.co": "gmail.com",
    "gmail.cm": "gmail.com",
    "gmail.om": "gmail.com",
    "yaho.com": "yahoo.com",
    "yahooo.com": "yahoo.com",
    "yahoo.con": "yahoo.com",
    "yhoo.com": "yahoo.com",
    "hotmal.com": "hotmail.com",
    "hotmial.com": "hotmail.com",
    "hotmail.con": "hotmail.com",
    "outlok.com": "outlook.com",
    "outloo.com": "outlook.com",
    "outlook.con": "outlook.com",
    "icloud.con": "icloud.com",
    "icoud.com": "icloud.com",
    "protonmal.com": "protonmail.com",
    "protonmail.con": "protonmail.com",
}

_CHECK_RATE_WINDOW = float(os.getenv("EMAIL_CHECK_RATE_WINDOW_SEC", "60") or "60")
_CHECK_USER_MAX = int(os.getenv("EMAIL_CHECK_PER_MIN_MAX", "20") or "20")
_check_user_hits: Dict[str, deque] = defaultdict(deque)
_last_provider_diag: Dict[str, Any] = {"status": "ok", "detail": "Healthy", "checked_at": None}

PROVIDER_INFO = {
    "abstract": {
        "name": "Abstract API Email Validation",
        "free_limit": "100 requests/month (free plan)",
        "paid_price": "Starter $17/mo for 5,000 requests",
    },
    "zerobounce": {
        "name": "ZeroBounce",
        "free_limit": "100 validation credits/month (free plan)",
        "paid_price": "Pay-as-you-go from $39 for 2,000 credits",
    },
    "kickbox": {
        "name": "Kickbox",
        "free_limit": "100 free verifications (one-time signup)",
        "paid_price": "Pay-as-you-go from $5 for 500 credits",
    },
}


def get_configured_provider_name() -> str:
    prov = os.getenv("EMAIL_VERIFY_PROVIDER", "abstract").strip().lower() or "abstract"
    return PROVIDER_INFO.get(prov, {}).get("name", prov.title())


def normalize_and_validate_email(raw_email: str) -> Tuple[str, Optional[str]]:
    """Strict syntax check & header-injection guard. Returns (normalized_email, error_msg)."""
    em = (raw_email or "").strip()
    if not em:
        return "", "Email address is required."
    if any(ch in em for ch in ("\r", "\n", "\x00")) or any(ch.isspace() for ch in em) or "," in em or ";" in em:
        return "", "Enter a single valid email address with no spaces."
    if len(em) > 254:
        return "", "Email address is too long."
    if not EMAIL_REGEX.match(em):
        return "", "Enter a valid email address."
    local, domain = em.rsplit("@", 1)
    return f"{local}@{domain.lower()}", None


def check_mx_records(domain: str, timeout: float = 3.0) -> Tuple[bool, str]:
    """Check whether domain has MX mail servers (dnspython first, DoH fallback)."""
    try:
        import dns.resolver  # type: ignore

        resolver = dns.resolver.Resolver()
        resolver.lifetime = timeout
        resolver.timeout = timeout
        answers = resolver.resolve(domain, "MX")
        if len(answers) > 0:
            return True, "MX records found"
        return False, "No MX mail servers found for this domain"
    except ImportError:
        pass
    except Exception as exc:
        err_name = type(exc).__name__
        if err_name in ("NXDOMAIN", "NoAnswer", "NoNameservers"):
            return False, "Domain does not exist or has no mail servers"
        # Timeout or transient DNS error -> try DoH fallback below
    try:
        resp = httpx.get(
            "https://dns.google/resolve",
            params={"name": domain, "type": "MX"},
            timeout=timeout,
        )
        if resp.status_code == 200:
            data = resp.json()
            status_code = data.get("Status", 0)
            answers = data.get("Answer") or []
            if status_code == 3 or not answers:
                return False, "Domain has no MX mail servers"
            return True, "MX records found"
    except Exception:
        pass
    # If DNS itself timed out, treat as unconfirmed rather than falsely blocking
    return True, "MX lookup timed out"


def get_last_provider_diagnostic() -> Dict[str, Any]:
    return dict(_last_provider_diag)


def _record_diag(status: str, detail: str) -> None:
    _last_provider_diag["status"] = status
    _last_provider_diag["detail"] = detail
    _last_provider_diag["checked_at"] = datetime.now(timezone.utc).isoformat()
    if status != "ok":
        logger.warning(f"Email verification diagnostic [{status}]: {detail}")


def _call_external_provider(email: str, provider: str, api_key: str) -> Tuple[str, str, bool]:
    """
    Call the configured email verification API sending ONLY the email address.
    Returns (status, admin_reason, is_provider_error).
    """
    if not api_key:
        _record_diag("missing_key", "EMAIL_VERIFY_API_KEY is not configured in server environment.")
        return "unknown", "EMAIL_VERIFY_API_KEY is not configured in server environment.", True

    try:
        if provider == "abstract":
            resp = httpx.get(
                "https://emailreputation.abstractapi.com/v1/",
                params={"api_key": api_key, "email": email},
                timeout=6.0,
            )
            if resp.status_code in (401, 403):
                # Fallback to legacy Abstract Email Validation endpoint if key is for that product
                resp = httpx.get(
                    "https://emailvalidation.abstractapi.com/v1/",
                    params={"api_key": api_key, "email": email},
                    timeout=6.0,
                )
            if resp.status_code in (402, 429):
                _record_diag("rate_limited", f"Abstract API returned HTTP {resp.status_code} (free/plan quota reached).")
                return "unknown", f"Abstract API HTTP {resp.status_code} (quota/rate limit reached).", True
            if resp.status_code in (401, 403):
                _record_diag("auth_error", f"Abstract API rejected API key (HTTP {resp.status_code}).")
                return "unknown", f"Abstract API rejected API key (HTTP {resp.status_code}).", True
            if resp.status_code >= 500:
                _record_diag("provider_down", f"Abstract API returned HTTP {resp.status_code}.")
                return "unknown", f"Abstract API server error (HTTP {resp.status_code}).", True
            resp.raise_for_status()
            data = resp.json()
            if "email_deliverability" in data:
                qual = data.get("email_quality") or {}
                is_disp = bool(qual.get("is_disposable"))
                is_catchall = bool(qual.get("is_catchall"))
                deliv = str((data.get("email_deliverability") or {}).get("status") or "").upper()
            else:
                is_disp = (data.get("is_disposable_email") or {}).get("value") is True
                is_catchall = (data.get("is_catchall_email") or {}).get("value") is True
                deliv = str(data.get("deliverability") or "").upper()
            if is_disp:
                _record_diag("ok", "Healthy")
                return "disposable", "Disposable domain", False
            _record_diag("ok", "Healthy")
            if deliv == "UNDELIVERABLE":
                return "undeliverable", "Abstract API reported UNDELIVERABLE.", False
            if deliv == "DELIVERABLE" and not is_catchall:
                return "deliverable", "Abstract API reported DELIVERABLE.", False
            if is_catchall:
                return "unknown", "Domain is catch-all.", False
            return "unknown", f"Abstract API returned {deliv or 'UNKNOWN'}.", False

        if provider == "zerobounce":
            resp = httpx.get(
                "https://api.zerobounce.net/v2/validate",
                params={"api_key": api_key, "email": email},
                timeout=6.0,
            )
            if resp.status_code in (402, 429):
                _record_diag("rate_limited", f"ZeroBounce returned HTTP {resp.status_code}.")
                return "unknown", f"ZeroBounce HTTP {resp.status_code} (quota reached).", True
            if resp.status_code in (401, 403):
                _record_diag("auth_error", f"ZeroBounce rejected API key (HTTP {resp.status_code}).")
                return "unknown", f"ZeroBounce rejected API key (HTTP {resp.status_code}).", True
            resp.raise_for_status()
            data = resp.json()
            st = str(data.get("status") or "").lower()
            _record_diag("ok", "Healthy")
            if st == "invalid":
                return "undeliverable", "ZeroBounce reported invalid.", False
            if st == "valid":
                return "deliverable", "ZeroBounce reported valid.", False
            return "unknown", f"ZeroBounce returned {st or 'unknown'}.", False

        if provider == "kickbox":
            resp = httpx.get(
                "https://api.kickbox.com/v2/verify",
                params={"email": email, "apikey": api_key},
                timeout=6.0,
            )
            if resp.status_code in (402, 429):
                _record_diag("rate_limited", f"Kickbox returned HTTP {resp.status_code}.")
                return "unknown", f"Kickbox HTTP {resp.status_code} (quota reached).", True
            if resp.status_code in (401, 403):
                _record_diag("auth_error", f"Kickbox rejected API key (HTTP {resp.status_code}).")
                return "unknown", f"Kickbox rejected API key (HTTP {resp.status_code}).", True
            resp.raise_for_status()
            data = resp.json()
            res = str(data.get("result") or "").lower()
            _record_diag("ok", "Healthy")
            if data.get("disposable") is True:
                return "disposable", "Disposable domain", False
            if res == "undeliverable":
                return "undeliverable", "Kickbox reported undeliverable.", False
            if res == "deliverable" and not data.get("accept_all"):
                return "deliverable", "Kickbox reported deliverable.", False
            return "unknown", f"Kickbox returned {res or 'unknown'}.", False

        _record_diag("bad_provider", f"Unsupported provider '{provider}'.")
        return "unknown", f"Unsupported provider '{provider}'.", True
    except httpx.TimeoutException:
        _record_diag("timeout", f"Provider '{provider}' timed out.")
        return "unknown", f"Provider '{provider}' timed out.", True
    except Exception as exc:
        _record_diag("error", f"Provider '{provider}' error: {type(exc).__name__}")
        return "unknown", f"Provider '{provider}' error: {type(exc).__name__}", True


def _format_verify_response(
    email: str,
    status: str,
    admin_reason: str,
    suggestion: Optional[str],
    provider: str,
    cached: bool = False,
    is_admin: bool = False,
) -> Dict[str, Any]:
    if status == "deliverable":
        msg = "✓ This email address exists"
        can_send = True
    elif status in ("undeliverable", "hard_bounced"):
        msg = "✗ This email address does not exist"
        can_send = False
    elif status == "no_mx":
        msg = "✗ This domain can't receive emails"
        can_send = False
    elif status == "disposable":
        msg = "✗ Throwaway email addresses are not allowed"
        can_send = False
    else:
        status = "unknown"
        msg = "Looks valid. We'll tell you if it doesn't arrive."
        can_send = True

    out: Dict[str, Any] = {
        "email": email,
        "status": status,
        "message": msg,
        "suggestion": suggestion,
        "can_send": can_send,
        "requires_send_anyway": False,
        "provider": get_configured_provider_name(),
        "cached": cached,
    }
    if is_admin:
        out["admin_reason"] = admin_reason
    return out


def check_recipient_email(
    raw_email: str,
    user_id: str,
    db: Session,
    force_recheck: bool = False,
    apply_rate_limit: bool = True,
    is_admin: bool = False,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Verify recipient email existence with local checks, 24h DB cache, hard-bounce block, and provider API.
    Cached answers and provider errors do NOT count toward the per-minute check limit.
    """
    norm_email, syn_err = normalize_and_validate_email(raw_email)
    if syn_err:
        return None, syn_err

    local, domain = norm_email.rsplit("@", 1)
    suggestion = f"{local}@{COMMON_DOMAIN_TYPOS[domain]}" if domain in COMMON_DOMAIN_TYPOS else None
    provider = os.getenv("EMAIL_VERIFY_PROVIDER", "abstract").strip().lower() or "abstract"
    api_key = os.getenv("EMAIL_VERIFY_API_KEY", "").strip()

    if domain in DISPOSABLE_DOMAINS:
        return _format_verify_response(
            norm_email, "disposable", "Throwaway domain.", suggestion, "local", is_admin=is_admin
        ), None

    # Check DB cache / hard bounce BEFORE rate-limiting (cached answers do not count!)
    existing = db.query(EmailVerificationModel).filter(EmailVerificationModel.email == norm_email).first()
    now_utc = datetime.now(timezone.utc)
    if existing:
        if existing.hard_bounced and not force_recheck:
            return _format_verify_response(
                norm_email, "hard_bounced", "Marked invalid after hard bounce.", suggestion, existing.provider or "bounce_log", cached=True, is_admin=is_admin
            ), None
        chk_dt = existing.checked_at if existing.checked_at.tzinfo else existing.checked_at.replace(tzinfo=timezone.utc)
        if not force_recheck and (now_utc - chk_dt) < timedelta(hours=24) and existing.status in ("deliverable", "undeliverable", "no_mx", "disposable"):
            return _format_verify_response(
                norm_email, existing.status, existing.reason or "", suggestion or existing.suggestion, existing.provider or provider, cached=True, is_admin=is_admin
            ), None

    # Check rate limit (20/min per user) before live lookup
    now_m = time.monotonic()
    uq = _check_user_hits[user_id]
    while uq and (now_m - uq[0]) > _CHECK_RATE_WINDOW:
        uq.popleft()
    if apply_rate_limit and len(uq) >= _CHECK_USER_MAX:
        wait_s = max(1, int(_CHECK_RATE_WINDOW - (now_m - uq[0])))
        return None, f"You can check {_CHECK_USER_MAX} email addresses per minute. Try again in {wait_s} seconds."

    mx_ok, mx_reason = check_mx_records(domain)
    if not mx_ok:
        _upsert_verification(db, norm_email, "no_mx", mx_reason, suggestion, "mx_dns", hard_bounced=existing.hard_bounced if existing else False)
        return _format_verify_response(norm_email, "no_mx", mx_reason, suggestion, "mx_dns", is_admin=is_admin), None

    ext_status, ext_reason, is_provider_err = _call_external_provider(norm_email, provider, api_key)

    # Only count live non-error checks toward rate limit
    if apply_rate_limit and not is_provider_err:
        uq.append(now_m)

    if existing and existing.hard_bounced and ext_status != "deliverable":
        return _format_verify_response(
            norm_email, "hard_bounced", "Blocked due to previous hard bounce.", suggestion, provider, is_admin=is_admin
        ), None

    clear_bounce = (ext_status == "deliverable")
    if not is_provider_err:
        _upsert_verification(
            db,
            norm_email,
            ext_status,
            ext_reason,
            suggestion,
            provider,
            hard_bounced=False if clear_bounce else (existing.hard_bounced if existing else False),
        )
    return _format_verify_response(norm_email, ext_status, ext_reason, suggestion, provider, is_admin=is_admin), None


def _upsert_verification(
    db: Session,
    email: str,
    status: str,
    reason: str,
    suggestion: Optional[str],
    provider: str,
    hard_bounced: bool = False,
) -> None:
    row = db.query(EmailVerificationModel).filter(EmailVerificationModel.email == email).first()
    now_utc = datetime.now(timezone.utc)
    if row:
        row.status = status
        row.reason = reason
        row.suggestion = suggestion
        row.provider = provider
        row.hard_bounced = hard_bounced
        row.checked_at = now_utc
    else:
        db.add(
            EmailVerificationModel(
                email=email,
                status=status,
                reason=reason,
                suggestion=suggestion,
                provider=provider,
                hard_bounced=hard_bounced,
                checked_at=now_utc,
            )
        )
    try:
        db.commit()
    except Exception:
        db.rollback()


def mark_address_hard_bounced(db: Session, email: str, detail: str = "Hard bounce: address not found") -> None:
    norm = (email or "").strip().lower()
    if not norm:
        return
    _upsert_verification(db, norm, "hard_bounced", detail, None, "webhook", hard_bounced=True)


def verify_webhook_signature(raw_body: bytes, signature_header: Optional[str], timestamp_header: Optional[str]) -> Tuple[bool, str]:
    """Verify HMAC-SHA256 webhook signature and 5-minute replay window."""
    secret = os.getenv("EMAIL_WEBHOOK_SECRET", "").strip()
    if not secret:
        return False, "Webhook secret is not configured"
    if not signature_header or not timestamp_header:
        return False, "Missing webhook signature or timestamp"
    try:
        ts = int(timestamp_header)
    except ValueError:
        return False, "Invalid webhook timestamp"
    if abs(int(time.time()) - ts) > 300:
        return False, "Webhook timestamp expired"

    signed_payload = f"{ts}.".encode("utf-8") + raw_body
    expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    provided = signature_header.replace("sha256=", "").strip()
    if not hmac.compare_digest(expected, provided):
        return False, "Invalid webhook signature"
    return True, ""
