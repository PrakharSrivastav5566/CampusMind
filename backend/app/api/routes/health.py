"""System root and health endpoints."""

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse

from app.core.config import Settings, get_settings
from app.db.session import check_database_health

router = APIRouter(tags=["health"])


@router.get("/")
def root(settings: Settings = Depends(get_settings)) -> dict[str, object]:
    """Basic service metadata endpoint."""
    return {
        "service": settings.app_name,
        "status": "running",
        "environment": settings.app_env,
        "llm_configured": settings.has_valid_llm_key,
    }


@router.get("/health")
def health(settings: Settings = Depends(get_settings)) -> JSONResponse:
    """Verify backend, PostgreSQL, and pgvector readiness."""
    db_status = check_database_health(settings)
    is_ready = db_status["connected"] and db_status["pgvector_installed"]

    payload = {
        "status": "ok" if is_ready else "degraded",
        "environment": settings.app_env,
        "llm_configured": settings.has_valid_llm_key,
        "database": db_status,
    }
    return JSONResponse(
        content=payload,
        status_code=status.HTTP_200_OK if is_ready else status.HTTP_503_SERVICE_UNAVAILABLE,
    )
