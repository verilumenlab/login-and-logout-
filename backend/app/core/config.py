"""
Core Application Configuration
Uses pydantic-settings to load environment variables and provide type-safe settings.
"""

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _with_driver(url: str, driver: str) -> str:
    """Render/Heroku give postgres:// or postgresql:// URLs; SQLAlchemy needs an explicit driver."""
    for prefix in ("postgres://", "postgresql://", "postgresql+asyncpg://", "postgresql+psycopg2://"):
        if url.startswith(prefix):
            return f"postgresql+{driver}://" + url[len(prefix):]
    return url


def _asyncpg_url(url: str) -> str:
    """
    Hosted Postgres URLs (Neon, Render) carry libpq options such as ?sslmode=require&channel_binding=require.
    asyncpg rejects those keywords, so translate them: TLS becomes ssl=require and libpq-only options are dropped.
    Behind Neon's PgBouncer pooler (-pooler host) asyncpg's statement cache must be off.
    """
    from sqlalchemy.engine import make_url

    parsed = make_url(url)
    query = dict(parsed.query)
    sslmode = query.pop("sslmode", None)
    query.pop("channel_binding", None)
    if sslmode and sslmode != "disable" and "ssl" not in query:
        query["ssl"] = "require"
    if parsed.host and "-pooler" in parsed.host:
        query.setdefault("prepared_statement_cache_size", "0")
    return parsed.set(query=query).render_as_string(hide_password=False)


def ci_token_is_configured(token: str | None) -> bool:
    """The release CI token must be set and must not be the placeholder shipped in this repo."""
    return bool(token) and len(token) >= 32 and not token.startswith("change-me")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # Project Info
    PROJECT_NAME: str = "Enterprise Attendance & Activity Platform"
    VERSION: str = "0.1.0"
    API_V1_STR: str = "/api/v1"
    ENVIRONMENT: str = "development"
    DEBUG: bool = False

    # Security
    SECRET_KEY: str = "default-insecure-secret-key-change-me-in-production-min-32-chars"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 480
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # PostgreSQL Database
    POSTGRES_SERVER: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = "postgres"
    POSTGRES_DB: str = "attendance_db"
    DATABASE_URL: str | None = None
    # Neon deploy writes the direct (non-pooler) URL here; prefer it for Alembic/sync.
    DATABASE_URL_UNPOOLED: str | None = None
    SYNC_DATABASE_URL: str | None = None

    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 5
    DB_POOL_TIMEOUT: int = 30

    # Redis Configuration
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_PASSWORD: str = ""
    REDIS_DB: int = 0
    REDIS_URL: str | None = None

    # Celery Configuration
    CELERY_BROKER_URL: str = "redis://localhost:6379/1"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/2"
    CELERY_TASK_ALWAYS_EAGER: bool = False

    # CORS
    BACKEND_CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:1420",
        "tauri://localhost",
        "http://tauri.localhost",
        "https://tauri.localhost",
    ]
    # Optional regex for extra browser origins, e.g. Vercel production + previews:
    # ^https://my-app(-[a-z0-9]+)*\.vercel\.app$
    BACKEND_CORS_ORIGIN_REGEX: str | None = None

    # Email & Notification Settings (Phase 12)
    # Providers: console | smtp | resend | srots
    EMAIL_PROVIDER: str = "console"
    SMTP_HOST: str = "localhost"
    SMTP_PORT: int = 1025
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_TLS: bool = False
    SMTP_SSL: bool = False
    RESEND_API_KEY: str = ""
    # srots-mail gateway (https://srots-mail-905.netlify.app/api/v1/send)
    SROTS_MAIL_API_URL: str = "https://srots-mail-905.netlify.app/api/v1/send"
    SROTS_MAIL_API_KEY: str = ""
    DEFAULT_FROM_EMAIL: str = "noreply@enterprise.corp"
    DEFAULT_FROM_NAME: str = "Enterprise Platform Notifications"
    FRONTEND_BASE_URL: str = "http://localhost:3000"
    EMAIL_MAX_RETRIES: int = 3
    EMAIL_RETRY_BACKOFF_SECONDS: int = 60
    # Fixed weekly digest recipients (comma-separated). Both get the full org Excel.
    WEEKLY_REPORT_HR_EMAILS: str = "satish@verilumen.ai"
    WEEKLY_REPORT_MANAGER_EMAILS: str = "kp@verilumen.ai"

    # WorkPulse guard (desktop anti-idle checks). Per-employee idle minutes override GUARD_IDLE_BREAK_MINUTES.
    GUARD_IDLE_BREAK_MINUTES: int = 10
    GUARD_CHECKS_PER_HOUR: int = 3  # random presence checks per hour while logged in to work
    GUARD_NOT_IN_USE_MINUTES: int = 10  # idle this long at a check = "not using the laptop"
    GUARD_REQUIRE_OFFICE_WIFI: bool = True  # skipped on work-from-home days or with no office networks set
    GUARD_FORCE_VOLUME: bool = True  # unmute and raise volume before the alarm
    GUARD_HEARTBEAT_SECONDS: int = 300
    GUARD_SILENT_MINUTES: int = 20  # logged-in laptop with no check-in for this long → alert
    GUARD_CLOCK_SKEW_SECONDS: int = 120
    GUARD_EMAIL_MANAGER: bool = True

    # Employee Application Release Management (Electron / Windows)
    RELEASE_STORAGE_DIR: str = "storage/releases"
    RELEASE_CI_TOKEN: str = "change-me-release-ci-token-min-32-chars"
    RELEASE_DEFAULT_CHANNEL: str = "staging"
    RELEASE_MAX_UPLOAD_BYTES: int = 262144000  # 250 MB
    FRONTEND_UPDATE_FEED_BASE_URL: str = "http://localhost:8000/api/v1/updates/windows"

    @field_validator("BACKEND_CORS_ORIGINS", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: str | list[str]) -> list[str]:
        if isinstance(v, str) and not v.startswith("["):
            return [i.strip() for i in v.split(",") if i.strip()]
        elif isinstance(v, str) and v.startswith("["):
            import json

            try:
                parsed = json.loads(v)
                if isinstance(parsed, list):
                    return parsed
            except Exception:
                pass
        return v if isinstance(v, list) else []

    def is_production(self) -> bool:
        return self.ENVIRONMENT.strip().lower() in {"production", "prod", "staging"}

    def assert_production_secrets(self) -> None:
        """Refuse to run a deployed environment with secrets that are published in this repo."""
        if not self.is_production():
            return
        problems: list[str] = []
        if len(self.SECRET_KEY) < 32 or self.SECRET_KEY.startswith(("default-insecure", "change-this")):
            problems.append("SECRET_KEY")
        # A missing RELEASE_CI_TOKEN does not block startup: CI release uploads are refused instead.
        if problems:
            raise RuntimeError(
                f"Refusing to start in {self.ENVIRONMENT}: set a strong, unique value for {', '.join(problems)}."
            )

    def get_async_database_url(self) -> str:
        """Returns the async database URL, defaulting to postgresql+asyncpg or sqlite+aiosqlite."""
        if self.DATABASE_URL:
            url = _with_driver(self.DATABASE_URL, "asyncpg")
            return _asyncpg_url(url) if url.startswith("postgresql+asyncpg://") else url
        return (
            f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@"
            f"{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    def get_sync_database_url(self) -> str:
        """Returns sync database URL for migrations (prefer Neon direct / unpooled)."""
        if self.SYNC_DATABASE_URL:
            return self.SYNC_DATABASE_URL
        if self.DATABASE_URL_UNPOOLED:
            return _with_driver(self.DATABASE_URL_UNPOOLED, "psycopg2")
        if self.DATABASE_URL and self.DATABASE_URL.startswith("sqlite"):
            return self.DATABASE_URL.replace("sqlite+aiosqlite://", "sqlite://")
        if self.DATABASE_URL:
            return _with_driver(self.DATABASE_URL, "psycopg2")
        return (
            f"postgresql+psycopg2://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@"
            f"{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    def get_redis_url(self) -> str:
        if self.REDIS_URL:
            return self.REDIS_URL
        auth = f":{self.REDIS_PASSWORD}@" if self.REDIS_PASSWORD else ""
        return f"redis://{auth}{self.REDIS_HOST}:{self.REDIS_PORT}/{self.REDIS_DB}"

    def get_cors_origins(self) -> list[str]:
        """CORS allowlist: explicit origins plus FRONTEND_BASE_URL (portal host)."""
        origins = list(self.BACKEND_CORS_ORIGINS or [])
        frontend = (self.FRONTEND_BASE_URL or "").strip().rstrip("/")
        if frontend and frontend not in origins:
            origins.append(frontend)
        return origins


settings = Settings()
