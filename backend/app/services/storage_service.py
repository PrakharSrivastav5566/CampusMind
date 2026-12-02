"""Secure local file storage and upload validation service."""

import asyncio
from dataclasses import dataclass
import hashlib
from pathlib import Path
import uuid
from fastapi import HTTPException, UploadFile, status

from app.core.config import Settings

ALLOWED_PDF_EXTENSIONS = {".pdf"}
ALLOWED_AUDIO_EXTENSIONS = {".webm", ".ogg", ".wav", ".mp3", ".m4a", ".mp4"}


@dataclass(frozen=True)
class StoredFile:
    """Metadata returned after validating and saving an uploaded file."""

    original_filename: str
    stored_filename: str
    relative_path: str
    absolute_path: Path
    mime_type: str
    file_size_bytes: int
    sha256_hash: str


def _sanitize_extension(filename: str | None) -> str:
    if not filename:
        return ""
    return Path(filename).suffix.lower().strip()


def _ensure_subdir(settings: Settings, subdir: str) -> Path:
    base = Path(settings.storage_dir).resolve()
    target = (base / subdir).resolve()
    if not str(target).startswith(str(base)):
        raise ValueError("Invalid storage subdirectory")
    target.mkdir(parents=True, exist_ok=True)
    return target


def _persist_pdf_bytes_sync(
    content: bytes,
    original_filename: str | None,
    subdir: str,
    settings: Settings,
) -> StoredFile:
    """Hash and write validated PDF bytes to disk synchronously (runs in worker thread)."""
    sha256_hash = hashlib.sha256(content).hexdigest()
    stored_filename = f"{uuid.uuid4().hex}.pdf"
    target_dir = _ensure_subdir(settings, subdir)
    target_path = target_dir / stored_filename
    target_path.write_bytes(content)

    safe_original = Path(original_filename or "document.pdf").name[:255]
    return StoredFile(
        original_filename=safe_original,
        stored_filename=stored_filename,
        relative_path=f"{subdir}/{stored_filename}",
        absolute_path=target_path,
        mime_type="application/pdf",
        file_size_bytes=len(content),
        sha256_hash=sha256_hash,
    )


async def save_pdf_upload(
    upload: UploadFile,
    subdir: str,
    settings: Settings,
) -> StoredFile:
    """Validate and persist an uploaded PDF file with a safe UUID filename."""
    ext = _sanitize_extension(upload.filename)
    if ext not in ALLOWED_PDF_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only PDF files (.pdf) are accepted.",
        )

    content = await upload.read()
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty.",
        )
    if len(content) > settings.max_upload_size_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds maximum allowed size of {settings.max_upload_size_mb} MB.",
        )
    if not content.lstrip()[:5].startswith(b"%PDF-"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid PDF file content.",
        )

    return await asyncio.to_thread(
        _persist_pdf_bytes_sync, content, upload.filename, subdir, settings
    )


def save_generated_pdf(pdf_bytes: bytes, subdir: str, filename_prefix: str, settings: Settings) -> Path:
    """Persist a ReportLab-generated PDF inside configured storage directory."""
    target_dir = _ensure_subdir(settings, subdir)
    safe_name = f"{filename_prefix}_{uuid.uuid4().hex[:12]}.pdf"
    target_path = target_dir / safe_name
    target_path.write_bytes(pdf_bytes)
    return target_path


def validate_audio_bytes(data: bytes, filename: str | None, settings: Settings) -> str:
    """Validate uploaded audio bytes and return safe suffix."""
    if not data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Recorded audio is empty.",
        )
    if len(data) > settings.max_upload_size_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Audio exceeds maximum allowed size of {settings.max_upload_size_mb} MB.",
        )
    ext = _sanitize_extension(filename) or ".webm"
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        ext = ".webm"
    return ext


def resolve_stored_file(subdir: str, stored_filename: str, settings: Settings) -> Path:
    """Resolve stored file path safely without path traversal."""
    base = _ensure_subdir(settings, subdir)
    safe_name = Path(stored_filename).name
    candidate = (base / safe_name).resolve()
    if not str(candidate).startswith(str(base)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid file reference.")
    if not candidate.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Stored file not found.")
    return candidate


def delete_stored_file(subdir: str, stored_filename: str, settings: Settings) -> bool:
    """Safely remove a stored file if it exists inside the configured storage subdir."""
    base = _ensure_subdir(settings, subdir)
    safe_name = Path(stored_filename).name
    candidate = (base / safe_name).resolve()
    if not str(candidate).startswith(str(base)):
        return False
    if candidate.is_file():
        candidate.unlink()
        return True
    return False
