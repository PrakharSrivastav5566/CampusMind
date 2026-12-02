"""Centralized environment-driven application settings."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for CampusMind backend."""

    app_name: str = "CampusMind API"
    app_env: str = "development"

    # PostgreSQL
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_db: str = "campusmind"
    postgres_user: str = "campusmind"
    postgres_password: str = ""

    # Groq LLM (official groq SDK)
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    groq_reasoning_effort: str = "low"

    # Local AI & Voice Models
    embedding_model_name: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_dimension: int = 384
    whisper_model_size: str = "base"

    # Auth & Security
    jwt_secret_key: str = "change_me_local_dev_jwt_secret_key_at_least_32_bytes"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440

    # Storage & Uploads
    storage_dir: str = "/app/storage"
    max_upload_size_mb: int = 20

    # CORS
    cors_origins: str = "http://localhost:5173"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def database_url(self) -> str:
        """Build SQLAlchemy psycopg3 connection URI."""
        return (
            f"postgresql+psycopg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def cors_origin_list(self) -> list[str]:
        """Parse comma-separated CORS origins."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def max_upload_size_bytes(self) -> int:
        """Maximum allowed file upload size in bytes."""
        return self.max_upload_size_mb * 1024 * 1024

    @property
    def has_valid_llm_key(self) -> bool:
        """Return True when a non-placeholder Groq API key is configured."""
        key = (self.groq_api_key or "").strip()
        return bool(key) and key != "your_groq_api_key_here"


@lru_cache
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()
