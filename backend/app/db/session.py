"""Database engine, session management, and health check helpers."""

from collections.abc import Generator
from typing import Any
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings

_settings = get_settings()

engine = create_engine(
    _settings.database_url,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a transactional database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_database_health(settings: Settings) -> dict[str, Any]:
    """Verify PostgreSQL connectivity and pgvector extension availability."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            row = conn.execute(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            ).fetchone()

        return {
            "connected": True,
            "host": settings.postgres_host,
            "database": settings.postgres_db,
            "pgvector_installed": row is not None,
            "pgvector_version": row[0] if row else None,
        }
    except Exception as exc:
        return {
            "connected": False,
            "host": settings.postgres_host,
            "database": settings.postgres_db,
            "pgvector_installed": False,
            "pgvector_version": None,
            "error": str(exc),
        }
