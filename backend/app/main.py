import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
import logging
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

import app.models  # noqa: F401
from app.config import KNOWN_DEFAULT_JWT_SECRETS, Settings, get_settings
from app.database import (
    Base,
    create_engine_and_session,
    get_db,
    sync_schema_columns,
)
from app.providers.face_engine import FaceEngine, create_face_engine
from app.providers.llm import LLMProvider, create_llm_provider
from app.providers.whatsapp import WhatsAppProvider, create_whatsapp_provider
from app.routers.admin import router as admin_router
from app.routers.attendance import router as attendance_router
from app.routers.auth import router as auth_router
from app.routers.leaves import router as leaves_router
from app.routers.webhook import router as webhook_router
from app.services.face_index import FaceIndexCache
from app.services.school_rules import (
    auto_close_expired_sessions,
    get_school_rules,
    run_daily_end_of_day_notifications,
    wib_now,
)
from app.services.wa_queue import WhatsAppNotificationQueue
from app.security import (
    LOGIN_LOCKOUT_SECONDS,
    LOGIN_MAX_FAILURES,
    PIN_LOCKOUT_SECONDS,
    PIN_MAX_FAILURES,
    AttemptRateLimiter,
)

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    face_engine: FaceEngine | None = None,
    whatsapp_provider: WhatsAppProvider | None = None,
    llm_provider: LLMProvider | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        if cfg.jwt_secret in KNOWN_DEFAULT_JWT_SECRETS:
            logger.warning(
                "JWT_SECRET masih menggunakan nilai default development. "
                "Harap atur JWT_SECRET yang kuat sebelum deployment produksi."
            )

        if get_db not in fastapi_app.dependency_overrides:
            engine, session_factory = create_engine_and_session(
                cfg.database_url,
                pool_size=cfg.db_pool_size,
                max_overflow=cfg.db_max_overflow,
                pool_timeout=cfg.db_pool_timeout_seconds,
                pool_recycle=cfg.db_pool_recycle_seconds,
            )
            fastapi_app.state.engine = engine
            fastapi_app.state.session_factory = session_factory

            async def _scheduler_loop() -> None:
                is_pg = engine.dialect.name == "postgresql"
                while True:
                    try:
                        async with session_factory() as db:
                            if is_pg:
                                got_lock = await db.scalar(
                                    text("SELECT pg_try_advisory_xact_lock(73420192)")
                                )
                                if not got_lock:
                                    await asyncio.sleep(60)
                                    continue
                            await auto_close_expired_sessions(db)
                            rules = await get_school_rules(db)
                            if wib_now().time() >= rules.reconcile_time:
                                await run_daily_end_of_day_notifications(
                                    db, fastapi_app.state.whatsapp_provider
                                )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning("Scheduler otomatis harian error: %s", exc)
                    await asyncio.sleep(60)

            scheduler_task: asyncio.Task[None] | None = None
            try:
                async with engine.begin() as conn:
                    if conn.dialect.name == "postgresql":
                        await conn.execute(text("SELECT pg_advisory_xact_lock(73420191)"))
                    await conn.run_sync(Base.metadata.create_all)
                    await conn.run_sync(sync_schema_columns)
                fastapi_app.state.wa_queue.start(
                    session_factory, fastapi_app.state.whatsapp_provider
                )
                if cfg.enable_background_scheduler:
                    scheduler_task = asyncio.create_task(_scheduler_loop())
                yield
            finally:
                if scheduler_task is not None:
                    scheduler_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await scheduler_task
                await fastapi_app.state.wa_queue.stop()
                aclose = getattr(fastapi_app.state.whatsapp_provider, "aclose", None)
                if callable(aclose):
                    await aclose()
                await engine.dispose()
                fastapi_app.state.engine = None
                fastapi_app.state.session_factory = None
        else:
            try:
                yield
            finally:
                await fastapi_app.state.wa_queue.stop()
                aclose = getattr(fastapi_app.state.whatsapp_provider, "aclose", None)
                if callable(aclose):
                    await aclose()

    app = FastAPI(
        title="Smart School Attendance API",
        version="0.1.0",
        lifespan=lifespan,
    )

    if settings is not None:
        app.dependency_overrides[get_settings] = lambda: settings

    app.state.settings = cfg
    app.state.engine = None
    app.state.session_factory = None
    app.state.login_rate_limiter = AttemptRateLimiter(
        max_failures=LOGIN_MAX_FAILURES,
        window_seconds=LOGIN_LOCKOUT_SECONDS,
    )
    app.state.pin_rate_limiter = AttemptRateLimiter(
        max_failures=PIN_MAX_FAILURES,
        window_seconds=PIN_LOCKOUT_SECONDS,
    )
    app.state.face_engine = (
        face_engine if face_engine is not None else create_face_engine(cfg)
    )
    app.state.face_index_cache = FaceIndexCache(
        ttl_seconds=cfg.face_index_cache_ttl_seconds
    )
    app.state.whatsapp_provider = (
        whatsapp_provider
        if whatsapp_provider is not None
        else create_whatsapp_provider(cfg)
    )
    app.state.wa_queue = WhatsAppNotificationQueue(maxsize=cfg.wa_queue_maxsize)
    app.state.llm_provider = (
        llm_provider if llm_provider is not None else create_llm_provider(cfg)
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.get_cors_origins(),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def add_security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    @app.get("/health")
    async def health_check() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    async def readiness_check(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
        try:
            await db.execute(text("SELECT 1"))
        except Exception as exc:
            logger.exception("Pemeriksaan kesiapan database gagal: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Database tidak siap menerima koneksi.",
            ) from exc
        return {"status": "ok", "database": "ok"}

    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(attendance_router)
    app.include_router(leaves_router)
    app.include_router(webhook_router)

    upload_path = Path(cfg.upload_dir)
    upload_path.mkdir(parents=True, exist_ok=True)
    app.mount("/uploads", StaticFiles(directory=str(upload_path)), name="uploads")

    return app


app = create_app()
