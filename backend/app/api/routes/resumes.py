"""Student Resume & Preparation routes (strictly owner-scoped)."""

import asyncio
import uuid
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.resume_agent import analyze_resume_with_llm, create_resume_record
from app.api.deps import get_current_user
from app.core.config import Settings, get_settings
from app.db.models import Resume, User
from app.db.session import get_db
from app.schemas.resume import ResumeAnalyzeResponse, ResumeResponse
from app.services.document_processor import InvalidPDFError
from app.services.llm_service import LLMUnavailableError
from app.services.storage_service import save_pdf_upload

router = APIRouter(prefix="/resumes", tags=["resumes"])


def _get_owned_resume(db: Session, resume_id: uuid.UUID, user_id: uuid.UUID) -> Resume:
    resume = db.execute(
        select(Resume).where(Resume.id == resume_id, Resume.user_id == user_id)
    ).scalar_one_or_none()
    if resume is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resume not found.")
    return resume


def _create_and_serialize_resume_sync(
    db: Session,
    *,
    user_id: uuid.UUID,
    stored_file,
) -> ResumeResponse:
    """Extract resume PDF text/OCR and persist parsed record in a worker thread."""
    resume = create_resume_record(db=db, user_id=user_id, stored_file=stored_file)
    return ResumeResponse.model_validate(resume)


@router.post("/upload", response_model=ResumeResponse, status_code=status.HTTP_201_CREATED)
async def upload_resume(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> ResumeResponse:
    """Upload a PDF resume, parse sections/skills deterministically, and mark active."""
    stored = await save_pdf_upload(file, "uploads/resumes", settings)
    try:
        return await asyncio.to_thread(
            _create_and_serialize_resume_sync,
            db,
            user_id=current_user.id,
            stored_file=stored,
        )
    except InvalidPDFError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@router.get("", response_model=list[ResumeResponse])
def list_resumes(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ResumeResponse]:
    """List current student's uploaded resumes."""
    rows = (
        db.execute(
            select(Resume)
            .where(Resume.user_id == current_user.id)
            .order_by(Resume.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [ResumeResponse.model_validate(r) for r in rows]


@router.get("/{resume_id}", response_model=ResumeResponse)
def get_resume(
    resume_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ResumeResponse:
    """Retrieve a specific owned resume."""
    return ResumeResponse.model_validate(_get_owned_resume(db, resume_id, current_user.id))


@router.post("/{resume_id}/analyze", response_model=ResumeAnalyzeResponse)
def analyze_resume(
    resume_id: uuid.UUID,
    force_refresh: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ResumeAnalyzeResponse:
    """Run (or return cached) AI resume assessment & interview questions."""
    resume = _get_owned_resume(db, resume_id, current_user.id)
    try:
        _, used_llm = analyze_resume_with_llm(
            db=db, resume=resume, force_refresh=force_refresh
        )
    except LLMUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    return ResumeAnalyzeResponse(resume=ResumeResponse.model_validate(resume), used_llm=used_llm)


@router.delete("/{resume_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_resume(
    resume_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    """Delete an owned resume."""
    resume = _get_owned_resume(db, resume_id, current_user.id)
    db.delete(resume)
    db.commit()
