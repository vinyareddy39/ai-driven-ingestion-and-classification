"""Database models and connection handling.

Unified Data Layer supporting both:
1. Document Reader Application (UserModel, BatchModel, FileModel, FieldModel, CorrectionModel)
2. Asynchronous ECM Ingestion & Classification Pipeline (DocumentModel, StageExecutionModel,
   AuditEventModel, ReviewTaskModel, ConfigHistoryModel, PipelineJobModel)
"""

import os
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Generator, Optional

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    create_engine,
    event,
    inspect,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import declarative_base, relationship, scoped_session, sessionmaker

Base = declarative_base()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def gen_uuid() -> str:
    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# Column-Level Health Data Encryption at Rest (Fernet / AES-128-CBC + HMAC)
# ---------------------------------------------------------------------------
_fernet_instance = None


def get_fernet_cipher() -> Fernet:
    global _fernet_instance
    if _fernet_instance is None:
        import base64
        import hashlib
        raw_key = os.getenv("ENCRYPTION_KEY") or os.getenv("DATA_ENCRYPTION_KEY")
        if not raw_key:
            import secrets
            raw_key = secrets.token_urlsafe(32)
            os.environ["ENCRYPTION_KEY"] = raw_key
        try:
            key_str = raw_key if isinstance(raw_key, str) else raw_key.decode("utf-8")
            decoded = base64.urlsafe_b64decode(key_str.encode("utf-8"))
            if len(decoded) == 32:
                key_bytes = key_str.encode("utf-8")
            else:
                key_bytes = base64.urlsafe_b64encode(hashlib.sha256(key_str.encode("utf-8")).digest())
        except Exception:
            key_bytes = base64.urlsafe_b64encode(hashlib.sha256(str(raw_key).encode("utf-8")).digest())
        _fernet_instance = Fernet(key_bytes)
    return _fernet_instance


class EncryptedText(TypeDecorator):
    """Transparent column-level encryption for sensitive health text at rest."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if not value:
            return ""
        cipher = get_fernet_cipher()
        return cipher.encrypt(value.encode("utf-8")).decode("utf-8")

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if not value:
            return ""
        if value.startswith("gAAAAA"):
            try:
                cipher = get_fernet_cipher()
                return cipher.decrypt(value.encode("utf-8")).decode("utf-8")
            except (InvalidToken, Exception):
                return value
        return value


# ---------------------------------------------------------------------------
# User & Batch Models
# ---------------------------------------------------------------------------
class UserModel(Base):
    __tablename__ = "users"

    id = Column(String(36), primary_key=True, default=gen_uuid)
    name = Column(String(255), nullable=True)
    email = Column(String(255), nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(32), default="uploader", nullable=False)
    google_sub = Column(String(255), unique=True, nullable=True, index=True)
    auth_provider = Column(String(32), default="password", nullable=False)
    email_verified = Column(Boolean, default=False, nullable=False)
    allow_external_ai = Column(Boolean, nullable=True, default=None)
    tour_state = Column(Text, nullable=True, default=None)
    tips_seen = Column(Text, nullable=True, default=None)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    disabled = Column(Boolean, default=False)

    batches = relationship("BatchModel", back_populates="user", cascade="all, delete-orphan")
    corrections = relationship("CorrectionModel", back_populates="user", cascade="all, delete-orphan")


class BatchModel(Base):
    __tablename__ = "batches"

    id = Column(String(36), primary_key=True, default=gen_uuid)
    batch_id = Column(String(64), index=True, nullable=True)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    retention_days = Column(Integer, nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True, index=True)
    warned_14d = Column(Boolean, default=False, nullable=False)
    warned_7d = Column(Boolean, default=False, nullable=False)
    warned_1d = Column(Boolean, default=False, nullable=False)

    user = relationship("UserModel", back_populates="batches")
    files = relationship("FileModel", back_populates="batch", cascade="all, delete-orphan", order_by="FileModel.created_at")


class BatchHistoryModel(Base):
    """Non-PII tombstone history kept after batch expiry or manual deletion."""
    __tablename__ = "batch_history"

    id = Column(String(36), primary_key=True, default=gen_uuid)
    batch_id = Column(String(36), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    batch_name = Column(String(255), nullable=False)
    uploaded_at = Column(DateTime(timezone=True), nullable=True)
    file_count = Column(Integer, default=0, nullable=False)
    status_summary = Column(String(64), nullable=False)
    outcome = Column(String(32), nullable=False)  # expired, deleted, deleted_all
    reason_text = Column(String(255), nullable=False)
    deleted_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class SystemSettingModel(Base):
    """Administrator-controlled system settings (e.g. retention policy)."""
    __tablename__ = "system_settings"

    key = Column(String(128), primary_key=True)
    value = Column(Text, nullable=False)
    updated_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SendAuditModel(Base):
    __tablename__ = "send_audits"

    id = Column(String(36), primary_key=True, default=gen_uuid)
    batch_id = Column(String(36), ForeignKey("batches.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    user_email = Column(String(255), nullable=False)
    recipient_email = Column(String(255), nullable=False, index=True)
    item_count = Column(Integer, default=0)
    status = Column(String(32), nullable=False)
    delivery_status = Column(String(32), default="Sending", nullable=False)
    delivery_detail = Column(Text, nullable=True)
    message_id = Column(String(255), nullable=True, index=True)
    delivered_at = Column(DateTime(timezone=True), nullable=True)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)


class EmailVerificationModel(Base):
    """24-hour cache + hard-bounce tracking per normalized email address."""
    __tablename__ = "email_verifications"

    email = Column(String(255), primary_key=True)
    status = Column(String(32), nullable=False)  # deliverable, undeliverable, no_mx, disposable, unknown, hard_bounced
    reason = Column(Text, nullable=True)
    suggestion = Column(String(255), nullable=True)
    provider = Column(String(64), nullable=True)
    hard_bounced = Column(Boolean, default=False, nullable=False)
    checked_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class EmailWebhookEventModel(Base):
    """Deduplication log for signed mail delivery webhook events."""
    __tablename__ = "email_webhook_events"

    event_id = Column(String(255), primary_key=True)
    message_id = Column(String(255), nullable=True, index=True)
    event_type = Column(String(64), nullable=False)
    recipient_email = Column(String(255), nullable=True)
    received_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class RecipientConfirmCodeModel(Base):
    """Optional single-use 6-digit recipient confirmation code (stored hashed)."""
    __tablename__ = "recipient_confirm_codes"

    id = Column(String(36), primary_key=True, default=gen_uuid)
    batch_id = Column(String(36), ForeignKey("batches.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    recipient_email = Column(String(255), nullable=False, index=True)
    code_hash = Column(String(128), nullable=False)
    attempts = Column(Integer, default=0, nullable=False)
    used = Column(Boolean, default=False, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class FileModel(Base):
    __tablename__ = "files"

    id = Column(String(36), primary_key=True, default=gen_uuid)
    batch_id = Column(String(36), ForeignKey("batches.id", ondelete="CASCADE"), nullable=False, index=True)
    original_name = Column(String(512), nullable=False)
    relative_path = Column(String(1024), nullable=True)
    stored_path = Column(String(1024), nullable=False)
    sha256 = Column(String(64), nullable=False, index=True)
    cache_key = Column(String(128), index=True, nullable=True)
    stage_timings = Column(EncryptedText, nullable=True)
    status = Column(String(64), default="Waiting")
    stage = Column(String(64), default="Waiting")
    error = Column(Text, nullable=True)
    check_reasons = Column(Text, nullable=True)
    doc_type = Column(String(255), nullable=True)
    page_condition = Column(String(255), nullable=True)
    duplicate_of = Column(String(512), nullable=True)
    page_count = Column(Integer, default=1)
    provider_name = Column(String(64), nullable=True)
    model_name = Column(String(128), nullable=True)
    is_fallback = Column(Boolean, default=False)
    prompt_version = Column(String(32), nullable=True)
    pipeline_version = Column(String(32), nullable=True, default="2.3.0")
    registry_version = Column(String(32), nullable=True, default="2.3.0")
    document_summary = Column(Text, nullable=True)
    tags = Column(Text, nullable=True)
    raw_text_by_page = Column(EncryptedText, nullable=True)
    tables_data = Column(Text, nullable=True)
    regions_data = Column(Text, nullable=True)
    preview_data = Column(Text, nullable=True)
    file_blob = Column(Text, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    batch = relationship("BatchModel", back_populates="files")
    fields = relationship("FieldModel", back_populates="file", cascade="all, delete-orphan", order_by="FieldModel.position")


class FieldModel(Base):
    __tablename__ = "fields"

    id = Column(String(36), primary_key=True, default=gen_uuid)
    file_id = Column(String(36), ForeignKey("files.id", ondelete="CASCADE"), nullable=False, index=True)
    label = Column(String(255), nullable=False)
    original_label = Column(String(255), nullable=True)
    value = Column(Text, nullable=False)
    original_value = Column(Text, nullable=False)
    confidence = Column(Float, default=1.0)
    source = Column(String(32), default="read")
    position = Column(Integer, default=0)
    page = Column(Integer, default=1)
    bbox = Column(Text, nullable=True)
    is_sensitive = Column(Boolean, default=False)
    detector_tag = Column(String(64), nullable=True)
    is_edited = Column(Boolean, default=False)
    meta_info = Column(Text, nullable=True)

    file = relationship("FileModel", back_populates="fields")


class CorrectionModel(Base):
    __tablename__ = "corrections"

    id = Column(String(36), primary_key=True, default=gen_uuid)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    doc_type = Column(String(255), nullable=False)
    label = Column(String(255), nullable=False)
    original_label = Column(String(255), nullable=True)
    new_label = Column(String(255), nullable=True)
    original_value = Column(Text, nullable=False)
    corrected_value = Column(Text, nullable=False)
    new_value = Column(Text, nullable=True)
    who_edited = Column(String(255), nullable=True)
    document_id = Column(String(64), nullable=True, index=True)
    pipeline_version = Column(String(32), nullable=True)
    layout_hint = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    user = relationship("UserModel", back_populates="corrections")


class PersonalOverrideModel(Base):
    """Stores user personal-information overrides (add/mark/remove/edit) separately from AI output."""
    __tablename__ = "personal_overrides"

    id = Column(String(36), primary_key=True, default=gen_uuid)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    file_id = Column(String(36), nullable=True, index=True)
    file_sha256 = Column(String(64), nullable=False, index=True)
    label = Column(String(255), nullable=False)
    value = Column(Text, nullable=False)
    action = Column(String(32), nullable=False)  # 'add', 'mark_personal', 'unmark_personal'
    category = Column(String(64), default="Other")
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PersonalCorrectionLogModel(Base):
    """Audit log of user personal-information corrections for later export."""
    __tablename__ = "personal_correction_logs"

    id = Column(String(36), primary_key=True, default=gen_uuid)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    file_id = Column(String(36), nullable=False, index=True)
    file_name = Column(String(512), nullable=False)
    file_sha256 = Column(String(64), nullable=False, index=True)
    label = Column(String(255), nullable=False)
    value = Column(Text, nullable=False)
    action = Column(String(32), nullable=False)  # 'add', 'mark_personal', 'remove_personal', 'edit', 'delete'
    created_at = Column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------------------
# ECM Ingest & Classification Pipeline Models
# ---------------------------------------------------------------------------
class DocumentModel(Base):
    """Primary document and metadata storage record in enterprise ECM."""
    __tablename__ = "ecm_documents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    uid = Column(String(64), unique=True, index=True, nullable=False)
    sha256 = Column(String(64), index=True, nullable=False)
    file_name = Column(String(255), nullable=False)
    file_size = Column(Integer, default=0)
    mime_type = Column(String(100), default="application/octet-stream")
    storage_path = Column(String(500), nullable=False)
    doc_type = Column(String(50), default="unknown", index=True)
    confidence = Column(Float, default=0.0)
    retention_class = Column(String(100), default="")
    acl = Column(String(100), default="RESTRICTED_REVIEW")
    target_workflow = Column(String(100), default="")
    review_status = Column(String(50), default="pending", index=True)  # auto_accepted, pending_review, human_verified, quarantined, rejected
    is_link = Column(Boolean, default=False)
    linked_to_uid = Column(String(64), nullable=True)
    quarantine_reason = Column(String(255), nullable=True)

    extracted_fields_json = Column(Text, default="{}")
    human_verified_fields_json = Column(Text, default="{}")
    field_confidences_json = Column(Text, default="{}")
    pii_detected = Column(Boolean, default=False)
    pii_entities_json = Column(Text, default="[]")
    pii_types_json = Column(Text, default="[]")

    ocr_engine = Column(String(50), default="unknown")
    ocr_version = Column(String(50), default="1.0.0")
    classifier_model = Column(String(100), default="tfidf_logistic_regression")
    classifier_version = Column(String(50), default="v1.0")
    decision_reason = Column(String(500), default="")
    reviewer_id = Column(String(100), nullable=True)
    review_notes = Column(Text, nullable=True)

    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    batch_id = Column(String(64), index=True, nullable=True)
    user_id = Column(String(36), ForeignKey("users.id"), index=True, nullable=True)
    legal_hold = Column(Boolean, default=False, index=True)
    retention_expires_at = Column(DateTime, nullable=True, index=True)

    __table_args__ = (
        Index("idx_doc_model_conf", "classifier_version", "confidence"),
        Index("idx_doc_batch_status", "batch_id", "review_status"),
    )


class StageExecutionModel(Base):
    """Atomic stage tracking for idempotency and failure recovery."""
    __tablename__ = "stage_executions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    sha256 = Column(String(64), index=True, nullable=False)
    stage_name = Column(String(64), index=True, nullable=False)
    status = Column(String(32), default="PENDING", index=True)  # PENDING, RUNNING, COMPLETED, FAILED
    retry_count = Column(Integer, default=0)
    error_message = Column(Text, nullable=True)
    payload_json = Column(Text, default="{}")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    completed_at = Column(DateTime, nullable=True)


class AuditEventModel(Base):
    """Persistent audit log of all system transitions and human interactions."""
    __tablename__ = "audit_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_id = Column(String(64), unique=True, index=True, nullable=False)
    document_uid = Column(String(64), index=True, nullable=False)
    sha256 = Column(String(64), index=True, nullable=False)
    event_type = Column(String(64), index=True, nullable=False)
    stage_name = Column(String(64), nullable=True)
    status = Column(String(32), default="SUCCESS")
    payload_json = Column(Text, default="{}")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class ReviewTaskModel(Base):
    """Human review task queue entries."""
    __tablename__ = "review_tasks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String(64), unique=True, index=True, nullable=False)
    document_uid = Column(String(64), unique=True, index=True, nullable=False)
    predicted_type = Column(String(50), nullable=False)
    confidence = Column(Float, default=0.0)
    evidence_text = Column(Text, default="")
    status = Column(String(32), default="PENDING", index=True)  # PENDING, IN_REVIEW, COMPLETED, REJECTED
    assigned_reviewer = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    completed_at = Column(DateTime, nullable=True)


class ConfigHistoryModel(Base):
    """Persistent audit log of configuration threshold updates."""
    __tablename__ = "config_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    change_id = Column(String(64), unique=True, index=True, nullable=False)
    updated_by = Column(String(100), nullable=False)
    changes_json = Column(Text, default="{}")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class PipelineJobModel(Base):
    """Persistent job queue model surviving process restarts across PostgreSQL and SQLite."""
    __tablename__ = "pipeline_jobs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(String(64), unique=True, index=True, nullable=False)
    queue_name = Column(String(64), index=True, nullable=False)
    payload_json = Column(Text, nullable=False)
    status = Column(String(32), default="QUEUED", index=True, nullable=False)  # QUEUED, PROCESSING, COMPLETED, FAILED
    retry_count = Column(Integer, default=0, nullable=False)
    error_message = Column(Text, nullable=True)
    claimed_at = Column(DateTime, nullable=True, index=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)


class DownloadModel(Base):
    __tablename__ = "downloads"
    id = Column(String(64), primary_key=True)
    user_id = Column(String(64), ForeignKey("users.id"), nullable=True, index=True)
    batch_id = Column(String(64), ForeignKey("batches.id"), nullable=True, index=True)
    file_path = Column(String(1024), nullable=True)
    format = Column(String(32), default="zip", nullable=False)
    status = Column(String(32), default="READY", nullable=False)
    expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class MultipartUploadModel(Base):
    __tablename__ = "multipart_uploads"
    id = Column(String(64), primary_key=True)
    user_id = Column(String(64), ForeignKey("users.id"), nullable=True, index=True)
    batch_id = Column(String(64), ForeignKey("batches.id"), nullable=True, index=True)
    filename = Column(String(512), nullable=True)
    upload_id = Column(String(256), nullable=True)
    status = Column(String(32), default="INITIATED", nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class NotificationModel(Base):
    __tablename__ = "notifications"
    id = Column(String(64), primary_key=True)
    user_id = Column(String(64), ForeignKey("users.id"), nullable=True, index=True)
    batch_id = Column(String(64), ForeignKey("batches.id"), nullable=True, index=True)
    notification_type = Column(String(64), default="info", nullable=False)
    channel = Column(String(32), default="email", nullable=False)
    recipient = Column(String(255), nullable=True)
    subject = Column(String(512), nullable=True)
    status = Column(String(32), default="PENDING", nullable=False)
    sent_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


# ---------------------------------------------------------------------------
# Engine and Session Setup
# ---------------------------------------------------------------------------
_engine = None
_engine_url: Optional[str] = None
_SessionFactory = None
_init_db_lock = threading.Lock()


@event.listens_for(Engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    """Enable SQLite WAL mode, normal synchronous, and 30s busy timeout for high concurrency."""
    # Only execute SQLite pragmas on SQLite connections
    if "sqlite" not in type(dbapi_connection).__module__.lower():
        return
    try:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()
    except Exception:
        pass


def get_db_url() -> str:
    url = os.getenv("DATABASE_URL")
    if not url:
        try:
            from app.core.settings import get_app_settings
            url = get_app_settings().DATABASE_URL
        except Exception:
            pass
    if not url:
        try:
            from dotenv import load_dotenv
            load_dotenv()
            url = os.getenv("DATABASE_URL")
        except Exception:
            pass
    if not url:
        url = "sqlite:///./data/ecm_pipeline.db"
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    return url


def init_db(db_url: str = None):
    global _engine, _engine_url, _SessionFactory
    target_url = db_url or get_db_url()
    if _engine is not None and _engine_url == target_url:
        return _engine

    with _init_db_lock:
        if _engine is not None and _engine_url == target_url:
            return _engine
        if _engine is not None:
            try:
                if _engine.url.render_as_string(hide_password=False) == target_url:
                    _engine_url = target_url
                    return _engine
            except Exception:
                pass

        db_url = target_url

    if db_url.startswith("sqlite:///"):
        path = db_url.replace("sqlite:///", "")
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        connect_args = {"check_same_thread": False, "timeout": 30.0}
        _engine = create_engine(db_url, connect_args=connect_args)
    else:
        # PostgreSQL on Render / Neon: enable pre-ping and larger pool for concurrent worker threads
        _engine = create_engine(
            db_url,
            pool_size=20,
            max_overflow=20,
            pool_recycle=300,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 30}
        )
    Base.metadata.create_all(bind=_engine)

    # Idempotent migrations for files and fields tables
    try:
        insp = inspect(_engine)
        if "files" in insp.get_table_names():
            existing_cols = [c["name"] for c in insp.get_columns("files")]
            with _engine.connect() as conn:
                columns_to_add = [
                    ("cache_key", "VARCHAR(128)"),
                    ("stage_timings", "TEXT"),
                    ("provider_name", "VARCHAR(64)"),
                    ("model_name", "VARCHAR(128)"),
                    ("is_fallback", "BOOLEAN DEFAULT 0"),
                    ("prompt_version", "VARCHAR(32)"),
                    ("pipeline_version", "VARCHAR(32)"),
                    ("registry_version", "VARCHAR(32)"),
                    ("document_summary", "TEXT"),
                    ("tags", "TEXT"),
                    ("raw_text_by_page", "TEXT"),
                    ("tables_data", "TEXT"),
                    ("regions_data", "TEXT"),
                    ("check_reasons", "TEXT"),
                    ("relative_path", "VARCHAR(1024)"),
                    ("preview_data", "TEXT"),
                    ("file_blob", "TEXT"),
                ]
                for col_name, col_type in columns_to_add:
                    if col_name not in existing_cols:
                        conn.execute(text(f"ALTER TABLE files ADD COLUMN {col_name} {col_type}"))
                conn.commit()

        if "fields" in insp.get_table_names():
            existing_field_cols = [c["name"] for c in insp.get_columns("fields")]
            with _engine.connect() as conn:
                field_cols_to_add = [
                    ("meta_info", "TEXT"),
                ]
                for col_name, col_type in field_cols_to_add:
                    if col_name not in existing_field_cols:
                        conn.execute(text(f"ALTER TABLE fields ADD COLUMN {col_name} {col_type}"))
                conn.commit()

        if "batches" in insp.get_table_names():
            existing_batch_cols = [c["name"] for c in insp.get_columns("batches")]
            with _engine.connect() as conn:
                batch_cols_to_add = [
                    ("batch_id", "VARCHAR(64)"),
                    ("retention_days", "INTEGER"),
                    ("expires_at", "TIMESTAMP WITH TIME ZONE"),
                    ("warned_14d", "BOOLEAN DEFAULT FALSE"),
                    ("warned_7d", "BOOLEAN DEFAULT FALSE"),
                    ("warned_1d", "BOOLEAN DEFAULT FALSE"),
                ]
                for col_name, col_type in batch_cols_to_add:
                    if col_name not in existing_batch_cols:
                        try:
                            conn.execute(text(f"ALTER TABLE batches ADD COLUMN {col_name} {col_type}"))
                        except Exception:
                            if "TIMESTAMP" in col_type:
                                conn.execute(text(f"ALTER TABLE batches ADD COLUMN {col_name} DATETIME"))
                conn.commit()

        if "users" in insp.get_table_names():
            existing_user_cols = [c["name"] for c in insp.get_columns("users")]
            with _engine.connect() as conn:
                user_cols_to_add = [
                    ("role", "VARCHAR(32) DEFAULT 'uploader'"),
                    ("disabled", "BOOLEAN DEFAULT FALSE"),
                    ("google_sub", "VARCHAR(255)"),
                    ("auth_provider", "VARCHAR(32) DEFAULT 'password'"),
                    ("email_verified", "BOOLEAN DEFAULT FALSE"),
                    ("allow_external_ai", "BOOLEAN"),
                    ("tour_state", "TEXT"),
                    ("tips_seen", "TEXT"),
                ]
                for col_name, col_type in user_cols_to_add:
                    if col_name not in existing_user_cols:
                        conn.execute(text(f"ALTER TABLE users ADD COLUMN {col_name} {col_type}"))
                try:
                    conn.execute(text("ALTER TABLE users DROP CONSTRAINT IF EXISTS users_email_key"))
                except Exception:
                    pass
                conn.commit()

        if "send_audits" in insp.get_table_names():
            existing_sa_cols = [c["name"] for c in insp.get_columns("send_audits")]
            with _engine.connect() as conn:
                sa_cols_to_add = [
                    ("delivery_status", "VARCHAR(32) DEFAULT 'Accepted'"),
                    ("delivery_detail", "TEXT"),
                    ("message_id", "VARCHAR(255)"),
                    ("delivered_at", "TIMESTAMP WITH TIME ZONE"),
                ]
                for col_name, col_type in sa_cols_to_add:
                    if col_name not in existing_sa_cols:
                        try:
                            conn.execute(text(f"ALTER TABLE send_audits ADD COLUMN {col_name} {col_type}"))
                        except Exception:
                            if "TIMESTAMP" in col_type:
                                conn.execute(text(f"ALTER TABLE send_audits ADD COLUMN {col_name} DATETIME"))
                conn.commit()

        if "fields" in insp.get_table_names():
            existing_field_cols = [c["name"] for c in insp.get_columns("fields")]
            with _engine.connect() as conn:
                field_cols_to_add = [
                    ("page", "INTEGER DEFAULT 1"),
                    ("bbox", "TEXT"),
                    ("is_sensitive", "BOOLEAN DEFAULT 0"),
                    ("detector_tag", "VARCHAR(64)"),
                    ("original_label", "VARCHAR(255)"),
                    ("is_edited", "BOOLEAN DEFAULT 0"),
                ]
                for col_name, col_type in field_cols_to_add:
                    if col_name not in existing_field_cols:
                        conn.execute(text(f"ALTER TABLE fields ADD COLUMN {col_name} {col_type}"))
                conn.commit()

        if "corrections" in insp.get_table_names():
            existing_corr_cols = [c["name"] for c in insp.get_columns("corrections")]
            with _engine.connect() as conn:
                corr_cols_to_add = [
                    ("original_label", "VARCHAR(255)"),
                    ("new_label", "VARCHAR(255)"),
                    ("who_edited", "VARCHAR(255)"),
                    ("document_id", "VARCHAR(64)"),
                    ("pipeline_version", "VARCHAR(32)"),
                    ("new_value", "TEXT"),
                ]
                for col_name, col_type in corr_cols_to_add:
                    if col_name not in existing_corr_cols:
                        conn.execute(text(f"ALTER TABLE corrections ADD COLUMN {col_name} {col_type}"))
                conn.commit()
    except Exception:
        pass

    _SessionFactory = scoped_session(sessionmaker(autocommit=False, autoflush=False, bind=_engine))
    _engine_url = target_url
    return _engine


def get_db_engine():
    global _engine
    if _engine is None:
        init_db()
    return _engine


def get_db_session():
    """Create or return a scoped SQLAlchemy session."""
    global _SessionFactory
    if _SessionFactory is None:
        init_db()
    return _SessionFactory()


def get_db() -> Generator:
    global _engine
    if _engine is None:
        init_db()
    db = sessionmaker(autocommit=False, autoflush=False, bind=_engine)()
    try:
        yield db
    finally:
        db.close()
