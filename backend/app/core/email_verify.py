"""Provider-neutral recipient email verification, 24h DB cache, MX check, and signed webhook verification."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

import httpx
from sqlalchemy.orm import Session

from app.models.db import EmailVerificationModel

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

_CHECK_RATE_WINDOW = float(os.getenv("EMAIL_CHECK_RATE_WINDOW_SEC", "300") or "300")
_CHECK_USER_MAX = int(os.getenv("EMAIL_CHECK_USER_MAX", "30") or "30")
_CHECK_ADDR_MAX = int(os.getenv("EMAIL_CHECK_ADDR_MAX", "10") or "10")
_check_user_hits: Dict[str, deque] = defaultdict(deque)
_check_addr_hits: Dict[str, deque] = defaultdict(deque)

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


def _call_external_provider(email: str, provider: str, api_key: str) -> Tuple[str, str]:
    """
    Call the configured email verification API sending ONLY the email address.
    Returns (status, reason) where status in {'deliverable', 'undeliverable', 'disposable', 'unknown'}.
    """
    if not api_key:
        return "unknown", "Email domain can receive mail, but mailbox delivery could not be checked automatically."

    try:
        if provider == "abstract":
            resp = httpx.get(
                "https://emailvalidation.abstractapi.com/v1/",
                params={"api_key": api_key, "email": email},
                timeout=6.0,
            )
            if resp.status_code in (402, 429):
                return "unknown", "Mailbox check limit reached for now. You can still tick 'Send anyway'."
            if resp.status_code in (401, 403):
                return "unknown", "Mailbox check is temporarily unavailable. You can still tick 'Send anyway'."
            if resp.status_code >= 500:
                return "unknown", "Verification service is temporarily unavailable."
            resp.raise_for_status()
            data = resp.json()
            if (data.get("is_disposable_email") or {}).get("value") is True:
                return "disposable", "Throwaway email domains are not allowed."
            deliv = str(data.get("deliverability") or "").upper()
            is_catchall = (data.get("is_catchall_email") or {}).get("value") is True
            if deliv == "UNDELIVERABLE":
                return "undeliverable", "Mailbox was reported undeliverable."
            if deliv == "DELIVERABLE" and not is_catchall:
                return "deliverable", "Verified deliverable by Abstract API."
            if is_catchall:
                return "unknown", "This domain accepts all emails, so individual mailboxes can't be confirmed."
            return "unknown", f"Address status is {deliv.lower() or 'unknown'}."

        if provider == "zerobounce":
            resp = httpx.get(
                "https://api.zerobounce.net/v2/validate",
                params={"api_key": api_key, "email": email},
                timeout=6.0,
            )
            if resp.status_code in (402, 429):
                return "unknown", "Mailbox check limit reached for now. You can still tick 'Send anyway'."
            if resp.status_code in (401, 403):
                return "unknown", "Mailbox check is temporarily unavailable. You can still tick 'Send anyway'."
            resp.raise_for_status()
            data = resp.json()
            st = str(data.get("status") or "").lower()
            if st == "invalid":
                return "undeliverable", "Mailbox was reported undeliverable."
            if st == "valid":
                return "deliverable", "Verified deliverable by ZeroBounce."
            if st == "catch-all":
                return "unknown", "Domain accepts all mail (catch-all)."
            return "unknown", f"ZeroBounce returned status: {st or 'unknown'}."

        if provider == "kickbox":
            resp = httpx.get(
                "https://api.kickbox.com/v2/verify",
                params={"email": email, "apikey": api_key},
                timeout=6.0,
            )
            if resp.status_code in (402, 429):
                return "unknown", "Verification service free limit reached."
            if resp.status_code in (401, 403):
                return "unknown", "Verification service API key was rejected."
            resp.raise_for_status()
            data = resp.json()
            res = str(data.get("result") or "").lower()
            if data.get("disposable") is True:
                return "disposable", "Throwaway email domains are not allowed."
            if res == "undeliverable":
                return "undeliverable", "Mailbox was reported undeliverable."
            if res == "deliverable" and not data.get("accept_all"):
                return "deliverable", "Verified deliverable by Kickbox."
            if data.get("accept_all"):
                return "unknown", "Domain accepts all mail (catch-all)."
            return "unknown", f"Kickbox returned status: {res or 'unknown'}."

        return "unknown", f"Unsupported verification provider '{provider}'."
    except httpx.TimeoutException:
        return "unknown", "Verification service timed out."
    except Exception:
        return "unknown", "Verification service unavailable."


def _format_verify_response(
    email: str,
    status: str,
    reason: str,
    suggestion: Optional[str],
    provider: str,
    cached: bool = False,
) -> Dict[str, Any]:
    if status == "deliverable":
        msg = "✓ This email address exists"
        can_send = True
        requires_override = False
    elif status == "undeliverable":
        msg = "✗ This email address does not exist"
        can_send = False
        requires_override = False
    elif status == "hard_bounced":
        msg = "✗ This email address does not exist (previous hard bounce)"
        can_send = False
        requires_override = False
    elif status == "no_mx":
        msg = "✗ This email domain can't receive emails"
        can_send = False
        requires_override = False
    elif status == "disposable":
        msg = "✗ Throwaway email addresses are not allowed"
        can_send = False
        requires_override = False
    else:
        status = "unknown"
        msg = "⚠ We can't confirm this address"
        can_send = True
        requires_override = True

    return {
        "email": email,
        "status": status,
        "message": msg,
        "reason": reason,
        "suggestion": suggestion,
        "can_send": can_send,
        "requires_send_anyway": requires_override,
        "provider": provider,
        "cached": cached,
    }


def check_recipient_email(
    raw_email: str,
    user_id: str,
    db: Session,
    force_recheck: bool = False,
    apply_rate_limit: bool = True,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Verify recipient email existence with local checks, 24h DB cache, hard-bounce block, and provider API.
    Returns (result_dict, http_error_message_if_bad_input_or_rate_limited).
    """
    norm_email, syn_err = normalize_and_validate_email(raw_email)
    if syn_err:
        return None, syn_err

    if apply_rate_limit:
        now_m = time.monotonic()
        uq = _check_user_hits[user_id]
        while uq and (now_m - uq[0]) > _CHECK_RATE_WINDOW:
            uq.popleft()
        aq = _check_addr_hits[f"{user_id}:{norm_email}"]
        while aq and (now_m - aq[0]) > _CHECK_RATE_WINDOW:
            aq.popleft()
        if len(uq) >= _CHECK_USER_MAX or len(aq) >= _CHECK_ADDR_MAX:
            return None, "Too many email checks. Please wait a few minutes."
        uq.append(now_m)
        aq.append(now_m)

    local, domain = norm_email.rsplit("@", 1)
    suggestion = f"{local}@{COMMON_DOMAIN_TYPOS[domain]}" if domain in COMMON_DOMAIN_TYPOS else None
    provider = os.getenv("EMAIL_VERIFY_PROVIDER", "abstract").strip().lower() or "abstract"
    api_key = os.getenv("EMAIL_VERIFY_API_KEY", "").strip()

    if domain in DISPOSABLE_DOMAINS:
        return _format_verify_response(
            norm_email, "disposable", "Throwaway email domains are not allowed.", suggestion, "local"
        ), None

    # Check DB cache / hard bounce
    existing = db.query(EmailVerificationModel).filter(EmailVerificationModel.email == norm_email).first()
    now_utc = datetime.now(timezone.utc)
    if existing:
        if existing.hard_bounced and not force_recheck:
            return _format_verify_response(
                norm_email, "hard_bounced", "Marked not valid after a hard bounce.", suggestion, existing.provider or "bounce_log", cached=True
            ), None
        chk_dt = existing.checked_at if existing.checked_at.tzinfo else existing.checked_at.replace(tzinfo=timezone.utc)
        if not force_recheck and (now_utc - chk_dt) < timedelta(hours=24) and existing.status in ("deliverable", "undeliverable", "no_mx", "disposable"):
            return _format_verify_response(
                norm_email, existing.status, existing.reason or "", suggestion or existing.suggestion, existing.provider or provider, cached=True
            ), None

    mx_ok, mx_reason = check_mx_records(domain)
    if not mx_ok:
        _upsert_verification(db, norm_email, "no_mx", mx_reason, suggestion, "mx_dns", hard_bounced=existing.hard_bounced if existing else False)
        return _format_verify_response(norm_email, "no_mx", mx_reason, suggestion, "mx_dns"), None

    ext_status, ext_reason = _call_external_provider(norm_email, provider, api_key)

    # If previously hard-bounced, only clear the block if the external provider explicitly confirms deliverable
    if existing and existing.hard_bounced and ext_status != "deliverable":
        return _format_verify_response(
            norm_email, "hard_bounced", "Blocked due to previous hard bounce.", suggestion, provider
        ), None

    clear_bounce = (ext_status == "deliverable")
    _upsert_verification(
        db,
        norm_email,
        ext_status,
        ext_reason,
        suggestion,
        provider,
        hard_bounced=False if clear_bounce else (existing.hard_bounced if existing else False),
    )
    return _format_verify_response(norm_email, ext_status, ext_reason, suggestion, provider), None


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
