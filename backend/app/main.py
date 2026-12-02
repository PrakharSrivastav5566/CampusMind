"""CampusMind FastAPI application entrypoint."""

from contextlib import asynccontextmanager
import threading
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import (
    auth,
    chat,
    companies,
    documents,
    health,
    interviews,
    resumes,
    usage,
)
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.services.voice_service import _get_whisper_model

configure_logging()
logger = get_logger(__name__)
settings = get_settings()


def _prewarm_whisper_background() -> None:
    try:
        _get_whisper_model()
    except Exception as exc:
        logger.warning("Background faster-whisper prewarm skipped: %s", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    threading.Thread(
        target=_prewarm_whisper_background,
        name="whisper-prewarm",
        daemon=True,
    ).start()
    yield


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description="CampusMind multi-agent campus placement preparation platform.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)
app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(companies.router)
app.include_router(resumes.router)
app.include_router(documents.router)
app.include_router(interviews.router)
app.include_router(usage.router)
