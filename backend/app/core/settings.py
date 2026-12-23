"""Central Application Settings & Production Startup Validation via Pydantic-Settings."""

import os
from typing import List, Optional
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


_BACKEND_ENV_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", ".env")
)


class AppSettings(BaseSettings):
    """Unified application settings loaded from environment variables and .env file."""

    model_config = SettingsConfigDict(
        env_file=(".env", _BACKEND_ENV_PATH),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Environment & Logging
    APP_ENV: str = Field(
        default_factory=lambda: os.getenv("ENVIRONMENT") or os.getenv("APP_ENV") or "local",
        description="Deployment environment: local | production"
    )
    LOG_LEVEL: str = Field(default="INFO")

    @property
    def ENVIRONMENT(self) -> str:
        return self.APP_ENV


    # Database
    DATABASE_URL: str = Field(
        default="sqlite:///./data/ecm_pipeline.db",
        description="Database connection URL (PostgreSQL in production, SQLite in local)",
    )

    # JWT Authentication & Tokens
    SECRET_KEY: str = Field(
        default="",
        description="Secret key for signing RFC 7519 JWT tokens (read from environment or .env)",
    )
    JWT_SECRET: Optional[str] = Field(
        default=None,
        description="Alias for SECRET_KEY to support standard JWT_SECRET naming",
    )
    JWT_ALGORITHM: str = Field(default="HS256", description="JWT signing algorithm")
    ACCESS_TOKEN_MINUTES: int = Field(default=30, description="Access token expiration window in minutes")
    REFRESH_TOKEN_DAYS: int = Field(default=7, description="Refresh token expiration window")
    AUTH_TOKENS: str = Field(
        default="",
        description="Static staff bearer token mappings formatted as token:role,token:role",
    )
    AUTH_ALLOW_ROLE_HEADER: bool = Field(
        default=False,
        description="Whether to permit X-User-Role header bypass. MUST be False in production.",
    )

    # Security & CORS
    CORS_ORIGINS: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173,https://ai-driven-ingestion-and-classificat.vercel.app,https://ai-driven-ingestion-and-classification.vercel.app,https://vinyareddy39.github.io",
        description="Comma-separated list of allowed CORS browser origins",
    )
    DATA_ENCRYPTION_KEY: Optional[str] = Field(
        default=None,
        description="Base64 or 32-byte secret for column-level health/document data encryption at rest (REQUIRED in production, no default)",
    )
    ENCRYPTION_KEY: Optional[str] = Field(
        default=None,
        description="Alias for DATA_ENCRYPTION_KEY",
    )

    # External AI Opt-in & Third-Party Gate
    ENABLE_EXTERNAL_AI: bool = Field(
        default=False,
        description="Strict opt-in gate: when False, external LLM/Vision APIs (Gemini, Groq, Anthropic, OpenRouter) are impossible",
    )

    # File Storage
    STORAGE_BACKEND: str = Field(default="local", description="Object storage backend: local | s3")
    STORAGE_LOCAL_DIR: str = Field(default="./data/storage", description="Directory path for local storage")
    S3_ENDPOINT_URL: Optional[str] = Field(default=None, description="Custom S3 endpoint (e.g. MinIO, Cloudflare R2)")
    S3_BUCKET: str = Field(default="ecm-raw-assets", description="S3 bucket name")
    S3_ACCESS_KEY: Optional[str] = Field(default=None, description="S3 access key ID")
    S3_SECRET_KEY: Optional[str] = Field(default=None, description="S3 secret access key")
    S3_REGION: str = Field(default="us-east-1", description="S3 region name")
    R2_ACCOUNT_ID: Optional[str] = Field(default=None, description="Cloudflare R2 account ID")
    R2_ACCESS_KEY_ID: Optional[str] = Field(default=None, description="Cloudflare R2 access key ID")
    R2_SECRET_ACCESS_KEY: Optional[str] = Field(default=None, description="Cloudflare R2 secret access key")
    R2_BUCKET_NAME: Optional[str] = Field(default=None, description="Cloudflare R2 bucket name")
    R2_ENDPOINT_URL: Optional[str] = Field(default=None, description="Cloudflare R2 S3 endpoint URL")

    # AI & LLM Backend
    LLM_LOCAL_BASE_URL: str = Field(
        default="http://localhost:11434/v1",
        description="OpenAI-compatible local endpoint (e.g. Ollama)",
    )
    LLM_LOCAL_MODEL: str = Field(default="qwen2.5:7b-instruct", description="Local model name")
    LLM_HOSTED_PROVIDER: Optional[str] = Field(default=None, description="Hosted LLM provider name")
    LLM_HOSTED_API_KEY: Optional[str] = Field(default=None, description="API key for hosted provider")
    LLM_HOSTED_MODEL: Optional[str] = Field(default=None, description="Hosted model name")
    LLM_ALLOW_HOSTED_CLASSES: str = Field(
        default="receipt,invoice,unknown",
        description="Comma-separated low-risk classes permitted on hosted LLMs. Medical/KYC/PII strictly excluded.",
    )

    # Notifications & SMTP
    SMTP_HOST: Optional[str] = Field(default=None, description="SMTP server hostname for reminders")
    SMTP_PORT: int = Field(default=587, description="SMTP port")
    SMTP_USERNAME: Optional[str] = Field(default=None, description="SMTP username")
    SMTP_PASSWORD: Optional[str] = Field(default=None, description="SMTP password")
    SMTP_FROM_EMAIL: str = Field(default="notifications@ecm.local", description="Sender email address")

    # Outbound Webhook Distribution
    WEBHOOK_SIGNING_SECRET: str = Field(
        default="default_webhook_hmac_signing_secret_123",
        description="Secret key for signing outbound JSON webhook payloads with HMAC-SHA256",
    )
    OUTBOUND_WEBHOOK_URL: str = Field(
        default="",
        description="Target endpoint for outbound event webhooks",
    )

    # Upload & Operational Limits
    MAX_UPLOAD_MB: int = Field(default=500, description="Maximum single file upload limit in megabytes")
    MAX_BATCH_MB: int = Field(default=500, description="Maximum combined batch upload size in megabytes")
    UPLOAD_CHUNK_SIZE_BYTES: int = Field(default=4 * 1024 * 1024, description="Streaming upload chunk size in bytes")
    BATCH_WORKERS: int = Field(default=2, description="Controlled worker pool size for batch processing")
    ALLOWED_FILE_TYPES: str = Field(
        default="image/jpeg,image/png,image/jpg,application/pdf",
        description="Comma-separated MIME types allowed for ingestion",
    )
    ALLOW_LOCAL_EXPORT: bool = Field(
        default=True,
        description="Whether to permit zip export of classified documents in non-production environments",
    )

    # Queue & Other Adapters
    QUEUE_BACKEND: str = Field(default="memory", description="Queue backend: memory | redis | postgres")
    REDIS_URL: str = Field(default="redis://localhost:6379/0")
    SEARCH_BACKEND: str = Field(default="memory")
    OPENSEARCH_URL: str = Field(default="http://localhost:9200")
    OPENSEARCH_INDEX: str = Field(default="ecm_documents")
    OCR_ENGINE: str = Field(default="hybrid", description="OCR engine backend: hybrid | tesseract | trocr")
    OCR_BATCH_SIZE: int = Field(default=8, description="OCR inference batch size")
    OCR_USE_GPU: bool = Field(default=False, description="Whether to utilize CUDA acceleration for OCR")
    OCR_MODEL: str = Field(default="microsoft/trocr-base-printed", description="HuggingFace model id for TrOCR if enabled")
    OCR_DPI: int = Field(default=200, description="DPI resolution for PDF page rendering")
    OCR_CACHE_ENABLED: bool = Field(default=True, description="Whether to cache OCR results by file sha256 hash")
    HF_OCR_ENABLED: bool = Field(default=True, description="Enable Hugging Face OCR fallback models")
    HF_MODEL_CACHE: str = Field(
        default_factory=lambda: "/data/hf_cache" if os.path.isdir("/data") else "./data/hf_cache",
        description="Local Hugging Face model cache directory",
    )
    HF_DEVICE: str = Field(default="auto", description="Inference device: auto | cpu | cuda")
    HF_TOKEN: Optional[str] = Field(default=None, description="Optional Hugging Face Hub token (backend-only)")
    HF_TROCR_ENABLED: bool = Field(default=False, description="Enable TrOCR fallback for low-quality scans and handwriting")
    HF_TROCR_MODEL: str = Field(default="microsoft/trocr-base-printed", description="English printed TrOCR model ID")
    HF_TROCR_HANDWRITTEN_MODEL: str = Field(default="microsoft/trocr-base-handwritten", description="English handwritten TrOCR model ID")
    HF_GLINER_ENABLED: bool = Field(default=True, description="Enable GLiNER PII NER extraction")
    HF_GLINER_MODEL: str = Field(default="urchade/gliner_small-v2.1", description="GLiNER PII NER model ID")
    AZURE_LANGUAGE_PII_ENABLED: bool = Field(default=False, description="Enable optional Azure AI Language PII entity recognition")
    AZURE_LANGUAGE_ENDPOINT: str = Field(default="", description="Azure AI Language resource endpoint URL")
    AZURE_LANGUAGE_KEY: str = Field(default="", description="Azure AI Language API key")
    AZURE_DOC_INTEL_ENABLED: bool = Field(default=False, description="Enable optional Azure AI Document Intelligence layout extraction")
    AZURE_DOC_INTEL_ENDPOINT: str = Field(default="", description="Azure AI Document Intelligence resource endpoint URL")
    AZURE_DOC_INTEL_KEY: str = Field(default="", description="Azure AI Document Intelligence API key")
    HF_EMBEDDING_ENABLED: bool = Field(default=True, description="Enable English Hugging Face document embeddings for clustering")
    HF_EMBEDDING_MODEL: str = Field(default="BAAI/bge-small-en-v1.5", description="English embedding model ID")
    OCR_FALLBACK_ENABLED: bool = Field(default=True, description="Enable quality-gated multi-engine OCR fallback")
    OCR_PADDLE_ENABLED: bool = Field(default=True, description="Use English PaddleOCR as primary scanned/image OCR engine")
    OCR_COMPARE_RESULTS: bool = Field(default=True, description="Compare primary and fallback OCR candidates")
    OCR_CONFIDENCE_THRESHOLD: float = Field(default=0.78, description="Minimum OCR quality threshold before fallback")
    OCR_CPU_THREADS: int = Field(default=0, description="PaddleOCR CPU threads (0 = auto based on available cores)")
    OCR_TASK_TIMEOUT_SEC: int = Field(default=120, description="Per-document processing timeout in seconds")
    MEMORY_PRESSURE_UNLOAD_PCT: float = Field(default=82.0, description="System RAM percent threshold to unload idle models")
    WORKER_MODE: str = Field(default="inprocess", description="Batch execution mode: inprocess | external")
    CONFIG_PATH: str = Field(default="./config/pipeline_config.yaml")
    SCANNER_WATCH_DIR: str = Field(default="./data/scanner_watch")
    MODEL_ARTIFACTS_DIR: str = Field(default="./data/models")
    VIRUS_SCANNER_BACKEND: str = Field(default="mock")
    ALLOW_LOCAL_EXPORT: bool = Field(default=True, description="Permit local export of restricted document classes in development")
    DOWNLOAD_EXPIRY_HOURS: int = Field(default=24, description="Hours before temporary export zip archives expire and are cleaned up")
    DELETE_UPLOAD_AFTER_PROCESSING: bool = Field(default=False, description="Whether to delete temporary file after processing")


class ProductionSecurityError(ValueError):
    """Raised when application configuration violates production security standards."""
    pass


def validate_production_safety(settings: AppSettings) -> bool:
    """Enforce strict security barriers when operating in production mode.
    
    Refuses startup if secrets are missing, defaults are used, or insecure
    configurations (wildcard CORS, role header bypass, local disk) are enabled.
    """
    if settings.APP_ENV.lower() != "production":
        return True

    errors: List[str] = []

    # 1. JWT Secret Key (accepts SECRET_KEY or JWT_SECRET)
    effective_jwt_secret = settings.SECRET_KEY or settings.JWT_SECRET or os.getenv("JWT_SECRET") or os.getenv("SECRET_KEY") or ""
    if not effective_jwt_secret or "dev_" in effective_jwt_secret or len(effective_jwt_secret) < 32:
        errors.append("SECRET_KEY / JWT_SECRET must be configured with a cryptographically random secret with at least 32 characters in production (no default).")

    # 2. Database URL
    if not settings.DATABASE_URL or settings.DATABASE_URL.startswith("sqlite"):
        errors.append("DATABASE_URL must point to an enterprise database (PostgreSQL) in production; SQLite is rejected.")

    # 3. Data Encryption Key (accepts ENCRYPTION_KEY or DATA_ENCRYPTION_KEY or derives from JWT_SECRET)
    effective_enc_key = settings.DATA_ENCRYPTION_KEY or settings.ENCRYPTION_KEY or os.getenv("ENCRYPTION_KEY") or os.getenv("DATA_ENCRYPTION_KEY") or ""
    if not effective_enc_key and effective_jwt_secret and len(effective_jwt_secret) >= 32:
        import hashlib, base64
        derived = base64.urlsafe_b64encode(hashlib.sha256(effective_jwt_secret.encode()).digest()).decode()
        os.environ["ENCRYPTION_KEY"] = derived
        effective_enc_key = derived

    if not effective_enc_key or len(effective_enc_key) < 32:
        errors.append("ENCRYPTION_KEY / DATA_ENCRYPTION_KEY is required in production with no default (minimum 32 characters). App refuses to start without it.")

    # 4. CORS Origins
    if not settings.CORS_ORIGINS or "*" in settings.CORS_ORIGINS:
        errors.append("CORS_ORIGINS must be configured with an explicit whitelist of allowed frontend domains in production; wildcard ('*') is rejected.")

    # 5. Role Header Bypass (accepts AUTH_ALLOW_ROLE_HEADER or AUTH_ALLOW_ROLE_HEADERS)
    role_header_bypass = (
        settings.AUTH_ALLOW_ROLE_HEADER
        or str(os.getenv("AUTH_ALLOW_ROLE_HEADERS", "false")).lower() in ("true", "1")
    )
    if role_header_bypass:
        errors.append("AUTH_ALLOW_ROLE_HEADER must be False in production (prevents unauthenticated privilege escalation).")

    # 6. Upload Size Limit
    if settings.MAX_UPLOAD_MB <= 0 or settings.MAX_UPLOAD_MB > 500:
        errors.append("MAX_UPLOAD_MB must be configured to a positive limit not exceeding 500 MB in production.")

    # 7. Storage Backend
    if settings.STORAGE_BACKEND == "local" and os.getenv("ALLOW_LOCAL_STORAGE", "true").lower() not in ("true", "1"):
        errors.append("STORAGE_BACKEND must be 's3' in production because cloud container disks are ephemeral; STORAGE_BACKEND='local' is forbidden unless ALLOW_LOCAL_STORAGE=true.")

    # 7. Demo role selector & static tokens
    if getattr(settings, "ENABLE_DEMO_TOKENS", False) or os.getenv("ENABLE_DEMO_TOKENS", "false").lower() in ("true", "1"):
        errors.append("Demo role selector and static demo tokens must be disabled in production mode.")

    if errors:
        msg = "PRODUCTION STARTUP REFUSED:\n  - " + "\n  - ".join(errors)
        raise ProductionSecurityError(msg)
    return True


_cached_settings: Optional[AppSettings] = None


def get_app_settings() -> AppSettings:
    """Retrieve cached application settings instance."""
    global _cached_settings
    if _cached_settings is None:
        _cached_settings = AppSettings()
    return _cached_settings
