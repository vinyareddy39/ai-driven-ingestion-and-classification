"""In-memory AES-256 encrypted Personal Information PDF builder and verified-TLS SMTP sender."""

from __future__ import annotations

import html as html_lib
import io
import os
import re
import secrets
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any, Dict, List, Optional, Tuple

import fitz

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
MAX_EMAIL_ATTACHMENT_MB = int(os.getenv("SMTP_MAX_ATTACHMENT_MB", "25") or "25")


def validate_send_inputs(email_addr: str, password: str) -> Tuple[str, Optional[str]]:
    """Validate recipient email (single address, no spaces) and password (>= 8 chars, unmodified)."""
    em = (email_addr or "").strip()
    if not em:
        return "", "Email address is required."
    if any(ch.isspace() for ch in em) or "," in em or ";" in em:
        return "", "Enter a single valid email address with no spaces."
    if not EMAIL_REGEX.match(em):
        return "", "Enter a valid email address."
    if not password:
        return "", "Password is required."
    if len(password) < 8:
        return "", "Password must be at least 8 characters."
    if len(password) > 40:
        return "", "Password must be at most 40 characters."
    return em, None


def build_encrypted_personal_pdf(
    batch_name: str,
    created_at_str: str,
    total_files: int,
    personal_files: List[Dict[str, Any]],
    password: str,
    incomplete_files_count: int = 0,
) -> Tuple[bytes, int]:
    """
    Build a clean, paginated Personal Information PDF purely in memory and lock it with AES-256.
    Returns (encrypted_pdf_bytes, total_item_count). Never touches disk and never stores password.
    """
    total_items = sum(len(fl.get("items") or []) for fl in personal_files)

    incomplete_banner = ""
    if incomplete_files_count > 0:
        noun = "file" if incomplete_files_count == 1 else "files"
        incomplete_banner = (
            f"<div style='background-color:#fef3c7;border:1pt solid #f59e0b;color:#92400e;"
            f"padding:6pt 9pt;margin-bottom:10pt;font-weight:bold;font-size:9.5pt;'>"
            f"Warning: {incomplete_files_count} {noun} could not be read, so this report is incomplete."
            f"</div>"
        )

    html_parts = [
        """<style>
        body { font-family: sans-serif; font-size: 9.5pt; color: #0f172a; line-height: 1.4; }
        h1 { font-size: 16pt; margin: 0 0 4pt 0; color: #0f172a; }
        .meta { font-size: 9pt; color: #475569; margin-bottom: 14pt; border-bottom: 1px solid #cbd5e1; padding-bottom: 8pt; }
        .doc-card { margin-top: 12pt; margin-bottom: 10pt; page-break-inside: avoid; }
        .doc-hdr { background-color: #f1f5f9; padding: 5pt 8pt; font-weight: bold; font-size: 10.5pt; border-left: 3pt solid #0284c7; }
        .person-hdr { font-weight: bold; color: #1e293b; margin: 6pt 0 3pt 4pt; font-size: 9.5pt; }
        .cat-hdr { font-weight: bold; color: #0369a1; font-size: 8.5pt; text-transform: uppercase; margin: 5pt 0 2pt 8pt; }
        table { width: 100%; border-collapse: collapse; margin-bottom: 4pt; }
        td { padding: 3pt 6pt; border-bottom: 0.5pt solid #e2e8f0; vertical-align: top; word-wrap: break-word; overflow-wrap: anywhere; }
        td.lbl { width: 34%; color: #475569; font-weight: bold; }
        td.val { width: 66%; color: #0f172a; }
        </style>""",
        f"<h1>Personal Information Report</h1>",
        (
            f"<div class='meta'>"
            f"<strong>Batch:</strong> {html_lib.escape(batch_name)} &nbsp;|&nbsp; "
            f"<strong>Created:</strong> {html_lib.escape(created_at_str)} &nbsp;|&nbsp; "
            f"<strong>Files:</strong> {total_files} &nbsp;|&nbsp; "
            f"<strong>Items:</strong> {total_items}"
            f"</div>"
        ),
        incomplete_banner,
    ]

    for fl in personal_files:
        items = fl.get("items") or []
        if not items:
            continue
        fname = html_lib.escape(str(fl.get("file_name") or "Document"))
        dtype = html_lib.escape(str(fl.get("doc_type") or "Document"))
        html_parts.append(f"<div class='doc-card'><div class='doc-hdr'>{fname} ({dtype})</div>")

        # Group by person_group -> category
        by_person: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
        for it in items:
            person = str(it.get("person_group") or "General / Unassigned").strip()
            cat = str(it.get("personal_category") or it.get("category") or "Other").strip()
            by_person.setdefault(person, {}).setdefault(cat, []).append(it)

        for person, cats in by_person.items():
            html_parts.append(f"<div class='person-hdr'>Individual: {html_lib.escape(person)}</div>")
            for cat, cat_items in cats.items():
                html_parts.append(f"<div class='cat-hdr'>{html_lib.escape(cat)}</div><table>")
                for ci in cat_items:
                    lbl = html_lib.escape(str(ci.get("label") or ci.get("type") or "Detail"))
                    val = html_lib.escape(str(ci.get("value") or ""))
                    html_parts.append(f"<tr><td class='lbl'>{lbl}</td><td class='val'>{val}</td></tr>")
                html_parts.append("</table>")
        html_parts.append("</div>")

    story = fitz.Story(html="\n".join(html_parts))
    mediabox = fitz.paper_rect("letter")
    where = mediabox + (36, 40, -36, -44)

    buf = io.BytesIO()
    writer = fitz.DocumentWriter(buf)
    more = 1
    while more:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev, None)
        writer.end_page()
    writer.close()

    # Re-open from memory to add page numbers, strip hidden metadata, and encrypt with AES-256
    buf.seek(0)
    doc = fitz.open(stream=buf.getvalue(), filetype="pdf")
    total_pages = len(doc)
    for idx in range(total_pages):
        page = doc[idx]
        footer = f"Page {idx + 1} of {total_pages}"
        page.insert_text(
            fitz.Point(mediabox.width / 2 - 28, mediabox.height - 20),
            footer,
            fontsize=8.5,
            color=(0.45, 0.5, 0.58),
        )

    doc.set_metadata({})
    out_buf = io.BytesIO()
    perms = fitz.PDF_PERM_PRINT | fitz.PDF_PERM_COPY | fitz.PDF_PERM_ACCESSIBILITY
    doc.save(
        out_buf,
        encryption=fitz.PDF_ENCRYPT_AES_256,
        user_pw=password,
        owner_pw=secrets.token_urlsafe(24),
        permissions=perms,
    )
    doc.close()
    return out_buf.getvalue(), total_items


def send_encrypted_pdf_email(
    recipient_email: str,
    pdf_bytes: bytes,
    attachment_name: str,
    batch_name: str,
    created_at_str: str,
    message_id: Optional[str] = None,
) -> Optional[str]:
    """
    Send the AES-256 PDF via verified-TLS SMTP. Returns None on success, or a plain-English error string.
    Never logs or embeds the password or any personal value.
    """
    host = os.getenv("SMTP_HOST", "").strip()
    port = int(os.getenv("SMTP_PORT", "587") or "587")
    user = os.getenv("SMTP_USER", "").strip()
    smtp_pw = os.getenv("SMTP_PASSWORD", "")
    from_email = os.getenv("SMTP_FROM_EMAIL", "").strip() or user
    from_name = os.getenv("SMTP_FROM_NAME", "Document Reader").strip()

    if not host or not from_email:
        return "Email service is not configured on the server (missing SMTP_HOST or SMTP_FROM_EMAIL)."

    max_bytes = MAX_EMAIL_ATTACHMENT_MB * 1024 * 1024
    if len(pdf_bytes) > max_bytes:
        return f"PDF attachment ({len(pdf_bytes) // (1024*1024)} MB) exceeds the {MAX_EMAIL_ATTACHMENT_MB} MB email limit."

    msg = EmailMessage()
    msg["Subject"] = f"Password-protected Personal Information PDF — {batch_name} ({created_at_str})"
    msg["From"] = formataddr((from_name, from_email))
    msg["To"] = recipient_email
    if message_id:
        msg["Message-ID"] = message_id
    msg.set_content(
        f"Hello,\n\n"
        f"Attached is a password-protected PDF containing the personal information summary for:\n"
        f"  Batch: {batch_name}\n"
        f"  Date: {created_at_str}\n\n"
        f"For security, the password is not included in this email. Please obtain it separately from the sender.\n"
    )
    msg.add_attachment(
        pdf_bytes,
        maintype="application",
        subtype="pdf",
        filename=attachment_name,
    )

    tls_ctx = ssl.create_default_context()
    last_err = "Unable to send email."
    for attempt in range(3):
        try:
            if port == 465:
                with smtplib.SMTP_SSL(host, port, timeout=15, context=tls_ctx) as srv:
                    if user and smtp_pw:
                        srv.login(user, smtp_pw)
                    srv.send_message(msg)
            else:
                with smtplib.SMTP(host, port, timeout=15) as srv:
                    srv.ehlo()
                    srv.starttls(context=tls_ctx)
                    srv.ehlo()
                    if user and smtp_pw:
                        srv.login(user, smtp_pw)
                    srv.send_message(msg)
            return None
        except smtplib.SMTPAuthenticationError:
            return "Mail service authentication failed. Check SMTP username and key."
        except smtplib.SMTPRecipientsRefused:
            return f"Recipient address {recipient_email} was rejected by the mail server."
        except ssl.SSLError:
            return "TLS certificate verification failed when connecting to the mail server."
        except (TimeoutError, smtplib.SMTPServerDisconnected, OSError):
            last_err = "Mail service timed out or is unreachable. Please try again later."
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
        except Exception:
            return "Mail delivery failed due to a mail server error."
    return last_err


def send_confirm_code_email(recipient_email: str, code: str, batch_name: str) -> Optional[str]:
    """Email a single-use 6-digit confirmation code to the recipient (no password, no personal values)."""
    host = os.getenv("SMTP_HOST", "").strip()
    port = int(os.getenv("SMTP_PORT", "587") or "587")
    user = os.getenv("SMTP_USER", "").strip()
    smtp_pw = os.getenv("SMTP_PASSWORD", "")
    from_email = os.getenv("SMTP_FROM_EMAIL", "").strip() or user
    from_name = os.getenv("SMTP_FROM_NAME", "Document Reader").strip()
    if not host or not from_email:
        return "Email service is not configured on the server."

    msg = EmailMessage()
    msg["Subject"] = f"Confirmation code to receive Personal Information PDF — {batch_name}"
    msg["From"] = formataddr((from_name, from_email))
    msg["To"] = recipient_email
    msg.set_content(
        f"Hello,\n\n"
        f"Please share this 6-digit confirmation code with the sender so they can send you "
        f"the Personal Information PDF for '{batch_name}':\n\n"
        f"  Code: {code}\n\n"
        f"This code expires in 10 minutes and can only be used once.\n"
    )
    tls_ctx = ssl.create_default_context()
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=15, context=tls_ctx) as srv:
                if user and smtp_pw:
                    srv.login(user, smtp_pw)
                srv.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=15) as srv:
                srv.ehlo()
                srv.starttls(context=tls_ctx)
                srv.ehlo()
                if user and smtp_pw:
                    srv.login(user, smtp_pw)
                srv.send_message(msg)
        return None
    except Exception:
        return "Failed to send recipient confirmation code."
