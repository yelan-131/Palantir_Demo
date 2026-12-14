from typing import List, Literal

from pydantic import Field
from pydantic_settings import BaseSettings

from app.core.postgres_client import postgres_url


class Settings(BaseSettings):
    APP_NAME: str = "ManuFoundry"
    APP_VERSION: str = "0.3.30"
    APP_MODE: str = "demo"
    DEBUG: bool = True
    AUDIT_OPERATIONS_TIMEZONE: str = ""
    AUDIT_OPERATIONS_DIR: str = ""  # optional local policy / request / receipt exchange only
    DATABASE_SLOW_MS: int = Field(default=1000, ge=1, le=3600000)
    DATABASE_DR_MEMBER: str = Field(default="", max_length=63, pattern=r"^([a-z][a-z0-9-]{0,62})?$")
    DATABASE_EXPECTED_STANDBYS: int = Field(default=0, ge=0, le=16)
    DATABASE_REPLAY_LIMIT_MIB: int = Field(default=64, ge=1, le=1048576)
    DATABASE_MONITOR_DIR: str = ""  # private local numeric history, isolated from the business database
    DATABASE_DISK_DIR: str = ""  # optional read-only PGDATA volume measurements
    DATABASE_BACKUP_DIR: str = ""  # control exchange only, never a backup destination
    SQL_ECHO: bool = False  # opt-in SQL tracing, independent of web debug mode

    POSTGRES_HOST: str = "127.0.0.1"
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str = "manufoundry"
    POSTGRES_PASSWORD: str = "manufoundry123"
    POSTGRES_DB: str = "manufoundry"
    DATABASE_BACKEND: str = "auto"  # auto | postgresql | sqlite
    DATABASE_SCHEMA_MODE: Literal["public", "domains"] = "public"
    FORM_DDL_ENABLED: bool | Literal["auto"] = "auto"
    SQLITE_DB_PATH: str = ""
    WORKFLOW_CONFIG_READ: Literal["legacy", "compare", "jsonb"] = "legacy"
    FORM_CONFIG_READ: Literal["legacy", "compare", "jsonb"] = "legacy"
    PAGE_CONFIG_READ: Literal["legacy", "compare", "jsonb"] = "legacy"
    WORKFLOW_SOURCE_LOOKUP: Literal["legacy", "compare", "compatible"] = "compare"

    NEO4J_URI: str = "bolt://localhost:7687"
    NEO4J_USER: str = "neo4j"
    NEO4J_PASSWORD: str = "manufoundry123"

    # Security ── single source of truth for JWT signing
    SECRET_KEY: str = "manufoundry-secret-key-change-in-production"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 8  # 8h

    # Guest auth fallback is disabled by default. Protected routes require
    # explicit bearer tokens carrying tenant context.
    DEMO_AUTH_OPTIONAL: bool = False

    # CORS — comma-separated origins; "*" allowed but disables credentials.
    CORS_ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:3000",
    ]

    # Logging
    LOG_LEVEL: str = "INFO"

    # Optional integrations
    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-4o"
    AI_PROVIDER: str = "glm"
    AI_BASE_URL: str = "https://open.bigmodel.cn/api/paas/v4"
    AI_API_KEY: str = ""
    AI_SETTINGS_ENCRYPTION_KEY: str = ""
    AI_CHAT_MODEL: str = "glm-5.1"
    AI_REASONING_MODEL: str = "glm-5.1"
    AI_EMBEDDING_MODEL: str = "embedding-3"
    AI_VISION_MODEL: str = "glm-4v-plus"
    AI_TIMEOUT_SECONDS: int = 30
    FORM_FILE_STORAGE_DIR: str = "/data/form_files"
    KNOWLEDGE_STORAGE_DIR: str = "storage/knowledge_assets"
    ASSET_STORAGE_MODE: Literal["local", "mirror", "s3"] = "local"
    ASSET_S3_ENDPOINT: str = ""
    ASSET_S3_BUCKET: str = ""
    ASSET_S3_REGION: str = "us-east-1"
    ASSET_S3_PREFIX: str = "manufoundry"
    ASSET_S3_ACCESS_KEY: str = Field(default="", repr=False, exclude=True)
    ASSET_S3_SECRET_KEY: str = Field(default="", repr=False, exclude=True)

    # Identity access center
    PASSWORD_MIN_LENGTH: int = 10
    PASSWORD_REQUIRE_COMPLEXITY: bool = True
    PASSWORD_HISTORY_COUNT: int = 3
    LOGIN_LOCK_THRESHOLD: int = 5
    LOGIN_LOCK_MINUTES: int = 15
    OIDC_ENABLED: bool = False
    OIDC_ISSUER: str = ""
    OIDC_AUTHORIZATION_ENDPOINT: str = ""
    OIDC_TOKEN_ENDPOINT: str = ""
    OIDC_USERINFO_ENDPOINT: str = ""
    OIDC_CLIENT_ID: str = ""
    OIDC_CLIENT_SECRET: str = ""
    OIDC_REDIRECT_URI: str = ""
    OIDC_SCOPES: str = "openid profile email"
    OIDC_USERNAME_CLAIM: str = "preferred_username"
    OIDC_EMAIL_CLAIM: str = "email"
    OIDC_DISPLAY_NAME_CLAIM: str = "name"
    OIDC_SUBJECT_CLAIM: str = "sub"
    OIDC_REQUIRE_PLATFORM_MFA: bool = False

    # Tenant onboarding and transactional email
    APP_PUBLIC_URL: str = "http://localhost:5173"
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = "no-reply@manufoundry.local"
    SMTP_TLS: bool = True

    @property
    def IS_PRODUCTION(self) -> bool:
        return self.APP_MODE.lower() == "production"

    def validate_runtime(self) -> None:
        """Fail fast on unsafe production configuration."""
        mode = self.APP_MODE.lower()
        if mode not in {"demo", "production"}:
            raise ValueError("APP_MODE must be either 'demo' or 'production'")
        if self.ASSET_STORAGE_MODE != "local":
            from app.services.asset_remote import RemoteError, validate_settings
            try:
                validate_settings(self)
            except RemoteError as exc:
                raise ValueError(str(exc)) from None
        if not self.IS_PRODUCTION:
            return
        if self.DEMO_AUTH_OPTIONAL:
            raise ValueError("DEMO_AUTH_OPTIONAL must be false when APP_MODE=production")
        unsafe_secrets = {
            "manufoundry-secret-key-change-in-production",
            "change-me-to-a-long-random-string",
            "secret",
            "",
        }
        if self.SECRET_KEY in unsafe_secrets or len(self.SECRET_KEY) < 32:
            raise ValueError("SECRET_KEY must be a strong non-default value when APP_MODE=production")
        if "*" in self.CORS_ORIGINS:
            raise ValueError("CORS_ORIGINS must be explicit when APP_MODE=production")
        if not self.SMTP_HOST:
            raise ValueError("SMTP_HOST must be configured when APP_MODE=production")

    @property
    def DATABASE_URL(self) -> str:
        return postgres_url(self, sync=False)

    @property
    def DATABASE_URL_SYNC(self) -> str:
        return postgres_url(self, sync=True)

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "ignore"


settings = Settings()
