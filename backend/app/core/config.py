"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for DocIntel API and worker."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "DocIntel API"
    app_version: str = "0.1.0"
    log_level: str = "INFO"

    database_url: str = Field(
        default="postgresql+psycopg://docintel:docintel@localhost:5432/docintel"
    )
    redis_url: str = Field(default="redis://localhost:6379/0")
    celery_broker_url: str = Field(default="redis://localhost:6379/0")
    celery_result_backend: str = Field(default="redis://localhost:6379/1")

    api_key: str = Field(default="change-me-in-local-env")
    gemini_api_key: str = Field(default="")

    upload_dir: str = Field(default="/data/uploads")
    max_upload_mb: int = Field(default=50, ge=1, le=500)

    cors_allow_origins: str = Field(default="http://localhost:3000")

    ocr_timeout_seconds: int = Field(default=30, ge=1)
    ocr_low_quality_threshold: int = Field(default=60, ge=0, le=100)
    confidence_threshold: float = Field(default=0.75, ge=0.0, le=1.0)

    embedding_model: str = Field(default="sentence-transformers/all-MiniLM-L6-v2")

    rate_limit_upload_per_min: int = Field(default=30, ge=1)
    rate_limit_search_per_min: int = Field(default=60, ge=1)

    @property
    def max_upload_bytes(self) -> int:
        """Maximum allowed upload size per file in bytes."""
        return self.max_upload_mb * 1024 * 1024

    @property
    def upload_path(self) -> Path:
        """Resolved root directory for uploaded files and page previews."""
        return Path(self.upload_dir)

    @property
    def cors_origins_list(self) -> list[str]:
        """Parsed list of allowed CORS origins."""
        raw = self.cors_allow_origins.strip()
        if not raw:
            return []
        return [origin.strip() for origin in raw.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
