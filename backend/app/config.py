from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


DEFAULT_JWT_SECRET = "smart-school-attendance-dev-secret-key-2026"
KNOWN_DEFAULT_JWT_SECRETS = frozenset(
    {
        DEFAULT_JWT_SECRET,
        "smart-school-attendance-dev-secret-key-change-in-production",
    }
)


class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "sqlite+aiosqlite:///./smart_school.db"
    db_pool_size: int = 10
    db_max_overflow: int = 10
    db_pool_timeout_seconds: int = 30
    db_pool_recycle_seconds: int = 1800
    enable_background_scheduler: bool = True

    jwt_secret: str = DEFAULT_JWT_SECRET
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 480

    face_similarity_threshold: float = 0.55
    face_engine_mode: str = "auto"
    insightface_home: str = ""
    face_index_cache_ttl_seconds: float = 30.0

    whatsapp_provider_mode: str = "mock"
    waha_base_url: str = "http://localhost:3000"
    waha_api_key: str = ""
    waha_session: str = "default"
    waha_webhook_secret: str = ""
    wa_delivery_mode: str = "auto"
    wa_min_delay_seconds: float = 1.5
    wa_jitter_seconds: float = 1.0
    wa_max_per_minute: int = 25
    wa_max_retries: int = 2
    wa_retry_base_delay_seconds: float = 2.0
    wa_queue_maxsize: int = 5000
    wa_webhook_max_age_seconds: int = 120
    wa_reply_unregistered: bool = False

    llm_provider_mode: str = "fallback"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-flash-lite-latest"

    upload_dir: str = "uploads"
    cors_allow_origins: str = "*"

    def get_cors_origins(self) -> list[str]:
        """Parse comma-separated CORS_ALLOW_ORIGINS into a normalized allowlist."""
        raw = self.cors_allow_origins.strip()
        if not raw or raw == "*":
            return ["*"]
        origins = [origin.strip() for origin in raw.split(",") if origin.strip()]
        return origins or ["*"]


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
