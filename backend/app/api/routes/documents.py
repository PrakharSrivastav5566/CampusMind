"""Student PDF & Document Agent routes (strictly owner-scoped)."""

import asyncio
import io
import uuid
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.document_agent import run_document_agent, summarize_student_document
from app.api.deps import get_current_user
from app.core.config import Settings, get_settings
from app.db.models import Document, User
from app.db.session import get_db
from app.schemas.document import (
    DocumentQuestionRequest,
    DocumentResponse,
    DocumentUploadResponse,
)
from app.services.document_processor import InvalidPDFError
from app.services.llm_service import LLMUnavailableError
from app.services.pdf_generator import generate_document_summary_pdf
from app.services.rag_service import (
    default_document_title,
    delete_pdf_document,
    get_document_chunk_counts,
    ingest_pdf_document,
)
from app.services.storage_service import save_pdf_upload

STUDENT_DOC_SUBDIR = "uploads/documents"
router = APIRouter(prefix="/documents", tags=["documents"])


def _get_owned_document(db: Session, document_id: uuid.UUID, user_id: uuid.UUID) -> Document:
    doc = db.execute(
        select(Document).where(
            Document.id == document_id,
            Document.owner_id == user_id,
            Document.scope == "student_doc",
        )
    ).scalar_one_or_none()
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")
    return doc


def _serialize_documents(db: Session, docs: list[Document]) -> list[DocumentResponse]:
    """Serialize Document rows with actual pgvector chunk counts populated."""
    if not docs:
        return []
    counts = get_document_chunk_counts(db, [d.id for d in docs])
    results: list[DocumentResponse] = []
    for d in docs:
        resp = DocumentResponse.model_validate(d)
        resp.chunk_count = counts.get(d.id, 0)
        results.append(resp)
    return results


def _ingest_student_document_sync(
    db: Session,
    *,
    stored,
    title: str,
    owner_id: uuid.UUID,
    settings: Settings,
) -> DocumentUploadResponse:
    """Ingest student PDF (extraction, OCR, chunking, embeddings, DB) synchronously in a worker thread."""
    doc, reused = ingest_pdf_document(
        db=db,
        stored_file=stored,
        title=title.strip() or default_document_title(stored.original_filename),
        scope="student_doc",
        owner_id=owner_id,
        cleanup_duplicate_subdir=STUDENT_DOC_SUBDIR,
        settings=settings,
    )
    resp = _serialize_documents(db, [doc])[0]
    return DocumentUploadResponse(document=resp, deduplicated_reused=reused)


@router.post("/upload", response_model=DocumentUploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_document(
    title: str = Form(default=""),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> DocumentUploadResponse:
    """Upload a personal placement PDF (PyMuPDF + Tesseract OCR + local pgvector indexing)."""
    stored = await save_pdf_upload(file, STUDENT_DOC_SUBDIR, settings)
    try:
        return await asyncio.to_thread(
            _ingest_student_document_sync,
            db,
            stored=stored,
            title=title,
            owner_id=current_user.id,
            settings=settings,
        )
    except InvalidPDFError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@router.get("", response_model=list[DocumentResponse])
def list_documents(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[DocumentResponse]:
    """List current user's personal placement documents."""
    rows = (
        db.execute(
            select(Document)
            .where(Document.owner_id == current_user.id, Document.scope == "student_doc")
            .order_by(Document.created_at.desc())
        )
        .scalars()
        .all()
    )
    return _serialize_documents(db, list(rows))


@router.get("/{document_id}", response_model=DocumentResponse)
def get_document(
    document_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DocumentResponse:
    """Retrieve a specific owned document."""
    doc = _get_owned_document(db, document_id, current_user.id)
    return _serialize_documents(db, [doc])[0]


@router.post("/{document_id}/ask")
def ask_document(
    document_id: uuid.UUID,
    payload: DocumentQuestionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Ask a natural-language question grounded on an owned PDF document."""
    doc = _get_owned_document(db, document_id, current_user.id)
    return run_document_agent(
        db=db,
        user_id=current_user.id,
        query=payload.question,
        document_id=str(doc.id),
    )


@router.post("/{document_id}/summarize")
def summarize_document(
    document_id: uuid.UUID,
    force_refresh: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Generate (or return cached) structured placement document summary."""
    doc = _get_owned_document(db, document_id, current_user.id)
    try:
        summary, used_llm = summarize_student_document(
            db=db, document=doc, user_id=current_user.id, force_refresh=force_refresh
        )
    except LLMUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    return {"document": _serialize_documents(db, [doc])[0], "summary": summary, "used_llm": used_llm}


@router.get("/{document_id}/summary-pdf")
def download_summary_pdf(
    document_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> StreamingResponse:
    """Generate and stream a ReportLab PDF summary for an owned document."""
    doc = _get_owned_document(db, document_id, current_user.id)
    summary = doc.summary_json
    if summary is None:
        try:
            summary, _ = summarize_student_document(db=db, document=doc, user_id=current_user.id)
        except LLMUnavailableError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))

    pdf_bytes = generate_document_summary_pdf(doc.title, doc.original_filename, summary)
    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="summary_{doc.id.hex[:8]}.pdf"'},
    )


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(
    document_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> None:
    """Delete an owned document and remove unreferenced stored PDF."""
    doc = _get_owned_document(db, document_id, current_user.id)
    delete_pdf_document(db=db, document=doc, subdir=STUDENT_DOC_SUBDIR, settings=settings)
