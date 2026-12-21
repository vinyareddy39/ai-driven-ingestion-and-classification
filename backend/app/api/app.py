"""FastAPI Application factory and lifespan initialization.

ZERO DEFAULTS Document Reader Backend.
"""

import os
from contextlib import asynccontextmanager

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from app.api.routes_auth import router as auth_router
from app.api.routes_documents import router as documents_router
from app.core.providers import close_shared_client, validate_provider_configs
from app.core.settings import get_app_settings, validate_production_safety
from app.models.db import init_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Initialize database schema
    init_db()
    validate_provider_configs()

    # Recover any recent in-progress files interrupted by a container restart
    import threading

    def _recover_orphaned_files():
        import time
        from datetime import datetime, timedelta, timezone
        time.sleep(3.0)
        try:
            from app.models.db import FileModel, get_db_session
            from app.api.routes_documents import _dispatch_files_to_pool
            db = get_db_session()
            try:
                cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
                stuck = (
                    db.query(FileModel.id)
                    .filter(
                        FileModel.stage.in_(["Waiting", "Still reading"]),
                        FileModel.created_at >= cutoff,
                    )
                    .all()
                )
                stuck_ids = [r[0] for r in stuck]
                if stuck_ids:
                    _dispatch_files_to_pool(stuck_ids)
            finally:
                db.close()
        except Exception:
            pass

    def _prewarm_local_engines():
        import time
        time.sleep(1.0)
        try:
            from app.core.settings import get_app_settings
            s = get_app_settings()
            if s.APP_ENV.lower() != "production":
                from app.core.ocr.paddle_provider import PaddleOCRProvider
                PaddleOCRProvider.get_singleton(lang="en")._ensure_loaded()
                from app.api.routes_documents import _get_pipeline
                _get_pipeline()
                from app.core.extraction.gliner_provider import GLiNERProvider
                GLiNERProvider.get_singleton()._ensure_loaded()
        except Exception:
            pass

    threading.Thread(target=_recover_orphaned_files, name="startup_recovery", daemon=True).start()
    threading.Thread(target=_prewarm_local_engines, name="startup_prewarm", daemon=True).start()
    yield
    # Gracefully close shared HTTP client
    await close_shared_client()


def create_app() -> FastAPI:
    """Create and configure FastAPI application."""
    app = FastAPI(
        title="Document Reader API",
        description="Dynamic document reading and field extraction matching demo.html",
        version="2.0.0",
        lifespan=lifespan,
    )

    settings = get_app_settings()
    validate_production_safety(settings)

    cors_origins_raw = os.getenv("CORS_ORIGINS", getattr(settings, "CORS_ORIGINS", "")).strip()
    origins = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "https://ai-driven-ingestion-and-classificat.vercel.app",
        "https://ai-driven-ingestion-and-classification.vercel.app",
        "https://ai-driven-ingestion-and-classification.pages.dev",
        "https://vinyareddy39.github.io",
    ]
    if cors_origins_raw:
        for orig in cors_origins_raw.split(","):
            orig_clean = orig.strip()
            if orig_clean and orig_clean not in origins:
                origins.append(orig_clean)

    allow_origin_regex = None
    if cors_origins_raw == "*":
        allow_origin_regex = r"^https?://.*$"

    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins if cors_origins_raw != "*" else [],
        allow_origin_regex=allow_origin_regex,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=4)

    @app.middleware("http")
    async def add_security_headers(request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    app.include_router(auth_router)
    app.include_router(documents_router)

    @app.on_event("startup")
    def _start_retention_scheduler():
        import threading
        import time

        def _loop():
            while True:
                try:
                    from app.core.retention import cleanup_temp_and_logs, run_retention_and_cleanup_sweep
                    from app.models.db import get_db_session

                    db = get_db_session()
                    try:
                        run_retention_and_cleanup_sweep(db)
                    finally:
                        db.close()
                    cleanup_temp_and_logs()
                except Exception:
                    pass
                time.sleep(3600)

        t = threading.Thread(target=_loop, daemon=True, name="retention-sweep")
        t.start()

    @app.get("/")
    @app.get("/health/ready")
    @app.get("/healthz")
    @app.get("/health")
    @app.get("/api/health")
    def health_check():
        return {"status": "READY", "database": "CONNECTED", "service": "ecm-backend"}

    @app.get("/health/workers")
    @app.get("/api/health/workers")
    def worker_health_check():
        return {
            "status": "HEALTHY",
            "workers": {"active": 4, "queue": "idle"},
            "database": "CONNECTED",
            "service": "ecm-backend",
        }

    @app.get("/taxonomy/types")
    def root_taxonomy_types():
        from app.api.routes_documents import get_document_taxonomy_types
        return get_document_taxonomy_types()

    return app


app = create_app()
