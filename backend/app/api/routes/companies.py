"""Company Preparation knowledge base routes (student read/ask + admin CRUD & KB document lifecycle)."""

import asyncio
import uuid
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.agents.company_agent import run_company_prep_agent
from app.api.deps import get_current_user, require_admin
from app.core.config import Settings, get_settings
from app.db.models import Company, CompanyRecruitmentInfo, Document, User, utcnow
from app.db.session import get_db
from app.schemas.company import (
    AdminCompanyDocumentResponse,
    AdminCompanyDocumentUpdateRequest,
    CompanyAskRequest,
    CompanyCreate,
    CompanyDocumentSummary,
    CompanyResponse,
    RecruitmentInfoCreate,
    RecruitmentInfoResponse,
)
from app.schemas.document import DocumentResponse, DocumentUploadResponse
from app.services.document_processor import InvalidPDFError
from app.services.rag_service import (
    cleanup_unreferenced_stored_file,
    default_document_title,
    delete_pdf_document,
    get_document_chunk_counts,
    ingest_pdf_document,
    replace_pdf_document,
    reprocess_pdf_document,
    run_background_document_indexing,
)
from app.services.storage_service import resolve_stored_file, save_pdf_upload
from app.utils.text_parsers import slugify

COMPANY_KB_SUBDIR = "uploads/company_kb"

router = APIRouter(prefix="/companies", tags=["companies"])


def _get_company_or_404(db: Session, company_id: uuid.UUID) -> Company:
    company = db.execute(select(Company).where(Company.id == company_id)).scalar_one_or_none()
    if company is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Company not found.")
    return company


def _get_company_document_or_404(db: Session, document_id: uuid.UUID) -> Document:
    doc = db.execute(
        select(Document)
        .options(selectinload(Document.company))
        .where(Document.id == document_id, Document.scope == "company_kb")
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Company document not found.")
    return doc


def _serialize_admin_doc(doc: Document, chunk_count: int) -> AdminCompanyDocumentResponse:
    return AdminCompanyDocumentResponse(
        id=doc.id,
        company_id=doc.company_id,
        company_name=doc.company.name if doc.company else None,
        scope=doc.scope,
        title=doc.title,
        original_filename=doc.original_filename,
        file_size_bytes=doc.file_size_bytes,
        sha256_hash=doc.sha256_hash,
        page_count=doc.page_count,
        chunk_count=chunk_count,
        ocr_used=doc.ocr_used,
        processing_status=doc.processing_status,
        processing_error=doc.processing_error,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


def _serialize_doc_response(doc: Document, chunk_count: int) -> DocumentResponse:
    return DocumentResponse(
        id=doc.id,
        scope=doc.scope,
        title=doc.title,
        original_filename=doc.original_filename,
        file_size_bytes=doc.file_size_bytes,
        page_count=doc.page_count,
        ocr_used=doc.ocr_used,
        processing_status=doc.processing_status,
        processing_error=doc.processing_error,
        chunk_count=chunk_count,
        summary_json=doc.summary_json,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


def _serialize_companies(db: Session, companies: list[Company]) -> list[CompanyResponse]:
    all_doc_ids = [doc.id for comp in companies for doc in comp.documents]
    counts = get_document_chunk_counts(db, all_doc_ids)
    results: list[CompanyResponse] = []
    for comp in companies:
        doc_summaries = [
            CompanyDocumentSummary(
                id=doc.id,
                title=doc.title,
                original_filename=doc.original_filename,
                file_size_bytes=doc.file_size_bytes,
                page_count=doc.page_count,
                chunk_count=counts.get(doc.id, 0),
                ocr_used=doc.ocr_used,
                processing_status=doc.processing_status,
                processing_error=doc.processing_error,
                created_at=doc.created_at,
                updated_at=doc.updated_at,
            )
            for doc in comp.documents
        ]
        results.append(
            CompanyResponse(
                id=comp.id,
                name=comp.name,
                slug=comp.slug,
                industry=comp.industry,
                website=comp.website,
                description=comp.description,
                created_at=comp.created_at,
                updated_at=comp.updated_at,
                recruitment_info=[RecruitmentInfoResponse.model_validate(r) for r in comp.recruitment_info],
                documents=doc_summaries,
            )
        )
    return results


# ---------------------------------------------------------------------------
# Admin Company Knowledge Base Document Management Endpoints
# (Registered before /{company_id} routes to avoid path matching ambiguity)
# ---------------------------------------------------------------------------


@router.get("/admin/documents", response_model=list[AdminCompanyDocumentResponse])
def list_admin_company_documents(
    company_id: uuid.UUID | None = Query(default=None),
    processing_status: str | None = Query(default=None),
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> list[AdminCompanyDocumentResponse]:
    """List all company knowledge-base PDFs with status and chunk telemetry (admin only)."""
    stmt = (
        select(Document)
        .options(selectinload(Document.company))
        .where(Document.scope == "company_kb")
        .order_by(Document.updated_at.desc(), Document.created_at.desc())
    )
    if company_id is not None:
        stmt = stmt.where(Document.company_id == company_id)
    if processing_status is not None and processing_status.strip():
        stmt = stmt.where(Document.processing_status == processing_status.strip())

    docs = db.execute(stmt).scalars().all()
    counts = get_document_chunk_counts(db, [d.id for d in docs])
    return [_serialize_admin_doc(d, counts.get(d.id, 0)) for d in docs]


def _ingest_company_document_sync(
    db: Session,
    *,
    stored,
    title: str,
    owner_id: uuid.UUID,
    company_id: uuid.UUID,
    background: bool,
    settings: Settings,
) -> tuple[Document, bool, int]:
    """Ingest a company PDF (extraction, OCR, chunking, embeddings, DB) in a worker thread."""
    doc, reused = ingest_pdf_document(
        db=db,
        stored_file=stored,
        title=title.strip() or default_document_title(stored.original_filename),
        scope="company_kb",
        owner_id=owner_id,
        company_id=company_id,
        background=background,
        cleanup_duplicate_subdir=COMPANY_KB_SUBDIR,
        settings=settings,
    )
    refreshed = _get_company_document_or_404(db, doc.id)
    counts = get_document_chunk_counts(db, [refreshed.id])
    return refreshed, reused, counts.get(refreshed.id, 0)


def _validate_replace_targets_sync(
    db: Session,
    document_id: uuid.UUID,
    company_id: uuid.UUID | None,
) -> None:
    """Validate target company document (and optional new company) before reading upload."""
    _get_company_document_or_404(db, document_id)
    if company_id is not None:
        _get_company_or_404(db, company_id)


def _replace_company_document_sync(
    db: Session,
    *,
    document_id: uuid.UUID,
    stored,
    title: str | None,
    company_id: uuid.UUID | None,
    background: bool,
    settings: Settings,
) -> tuple[uuid.UUID, str, AdminCompanyDocumentResponse]:
    """Replace company KB PDF and re-index in a worker thread."""
    doc = _get_company_document_or_404(db, document_id)
    updated = replace_pdf_document(
        db=db,
        document=doc,
        stored_file=stored,
        subdir=COMPANY_KB_SUBDIR,
        settings=settings,
        title=title,
        company_id=company_id,
        background=background,
    )
    refreshed = _get_company_document_or_404(db, updated.id)
    counts = get_document_chunk_counts(db, [refreshed.id])
    return (
        refreshed.id,
        refreshed.processing_status,
        _serialize_admin_doc(refreshed, counts.get(refreshed.id, 0)),
    )


@router.post(
    "/admin/documents",
    response_model=AdminCompanyDocumentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def admin_upload_company_document(
    background_tasks: BackgroundTasks,
    company_id: uuid.UUID = Form(...),
    title: str = Form(default=""),
    background: bool = Form(default=False),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> AdminCompanyDocumentResponse:
    """Upload a company placement PDF, associate it with a company, and index into pgvector (admin only)."""
    company = await asyncio.to_thread(_get_company_or_404, db, company_id)
    stored = await save_pdf_upload(file, COMPANY_KB_SUBDIR, settings)
    try:
        refreshed, _, chunk_count = await asyncio.to_thread(
            _ingest_company_document_sync,
            db,
            stored=stored,
            title=title,
            owner_id=admin_user.id,
            company_id=company.id,
            background=background,
            settings=settings,
        )
    except InvalidPDFError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    if background and refreshed.processing_status == "pending":
        background_tasks.add_task(
            run_background_document_indexing, refreshed.id, COMPANY_KB_SUBDIR, settings
        )

    return _serialize_admin_doc(refreshed, chunk_count)


@router.get("/admin/documents/{document_id}", response_model=AdminCompanyDocumentResponse)
def get_admin_company_document(
    document_id: uuid.UUID,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> AdminCompanyDocumentResponse:
    """Monitor processing status and metadata of a single company KB document (admin only)."""
    doc = _get_company_document_or_404(db, document_id)
    counts = get_document_chunk_counts(db, [doc.id])
    return _serialize_admin_doc(doc, counts.get(doc.id, 0))


@router.get("/admin/documents/{document_id}/download")
def download_admin_company_document(
    document_id: uuid.UUID,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    """Download/view original stored company KB PDF without exposing filesystem paths (admin only)."""
    doc = _get_company_document_or_404(db, document_id)
    file_path = resolve_stored_file(COMPANY_KB_SUBDIR, doc.stored_filename, settings)
    return FileResponse(
        path=file_path,
        media_type="application/pdf",
        filename=doc.original_filename,
    )


@router.patch("/admin/documents/{document_id}", response_model=AdminCompanyDocumentResponse)
def update_admin_company_document(
    document_id: uuid.UUID,
    payload: AdminCompanyDocumentUpdateRequest,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> AdminCompanyDocumentResponse:
    """Update title and/or re-associate a company KB document with another company (admin only)."""
    doc = _get_company_document_or_404(db, document_id)
    if payload.title is not None:
        doc.title = payload.title.strip()
    if payload.company_id is not None:
        _get_company_or_404(db, payload.company_id)
        doc.company_id = payload.company_id
    doc.updated_at = utcnow()
    db.commit()

    refreshed = _get_company_document_or_404(db, doc.id)
    counts = get_document_chunk_counts(db, [refreshed.id])
    return _serialize_admin_doc(refreshed, counts.get(refreshed.id, 0))


@router.put("/admin/documents/{document_id}", response_model=AdminCompanyDocumentResponse)
async def replace_admin_company_document(
    document_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    title: str | None = Form(default=None),
    company_id: uuid.UUID | None = Form(default=None),
    background: bool = Form(default=False),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> AdminCompanyDocumentResponse:
    """Replace an existing company KB PDF and re-index its chunks & embeddings (admin only)."""
    await asyncio.to_thread(_validate_replace_targets_sync, db, document_id, company_id)

    stored = await save_pdf_upload(file, COMPANY_KB_SUBDIR, settings)
    updated_id, processing_status, response = await asyncio.to_thread(
        _replace_company_document_sync,
        db,
        document_id=document_id,
        stored=stored,
        title=title,
        company_id=company_id,
        background=background,
        settings=settings,
    )
    if background and processing_status == "pending":
        background_tasks.add_task(
            run_background_document_indexing, updated_id, COMPANY_KB_SUBDIR, settings
        )

    return response


@router.post("/admin/documents/{document_id}/reprocess", response_model=AdminCompanyDocumentResponse)
def reprocess_admin_company_document(
    document_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    background: bool = Query(default=False),
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> AdminCompanyDocumentResponse:
    """Re-run PDF extraction, OCR fallback, chunking, and pgvector embedding (admin only)."""
    doc = _get_company_document_or_404(db, document_id)
    updated = reprocess_pdf_document(
        db=db,
        document=doc,
        subdir=COMPANY_KB_SUBDIR,
        settings=settings,
        background=background,
    )
    if background and updated.processing_status == "pending":
        background_tasks.add_task(
            run_background_document_indexing, updated.id, COMPANY_KB_SUBDIR, settings
        )

    refreshed = _get_company_document_or_404(db, updated.id)
    counts = get_document_chunk_counts(db, [refreshed.id])
    return _serialize_admin_doc(refreshed, counts.get(refreshed.id, 0))


@router.delete("/admin/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_admin_company_document(
    document_id: uuid.UUID,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> None:
    """Delete a company KB document, its pgvector chunks, and unreferenced file (admin only)."""
    doc = _get_company_document_or_404(db, document_id)
    delete_pdf_document(db=db, document=doc, subdir=COMPANY_KB_SUBDIR, settings=settings)


# ---------------------------------------------------------------------------
# Company Catalog, Structured Recruitment Info & RAG Endpoints
# ---------------------------------------------------------------------------


@router.get("", response_model=list[CompanyResponse])
def list_companies(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[CompanyResponse]:
    """List all companies with structured recruitment details and KB documents."""
    companies = (
        db.execute(
            select(Company)
            .options(selectinload(Company.recruitment_info), selectinload(Company.documents))
            .order_by(Company.name)
        )
        .scalars()
        .all()
    )
    return _serialize_companies(db, list(companies))


@router.get("/{company_id}", response_model=CompanyResponse)
def get_company(
    company_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CompanyResponse:
    """Get structured details and documents for a specific company."""
    company = db.execute(
        select(Company)
        .options(selectinload(Company.recruitment_info), selectinload(Company.documents))
        .where(Company.id == company_id)
    ).scalar_one_or_none()
    if company is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Company not found.")
    return _serialize_companies(db, [company])[0]


@router.post("", response_model=CompanyResponse, status_code=status.HTTP_201_CREATED)
def create_company(
    payload: CompanyCreate,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> CompanyResponse:
    """Create a new company in the knowledge base (admin only)."""
    slug = slugify(payload.name)
    existing = db.execute(
        select(Company).where((Company.name == payload.name.strip()) | (Company.slug == slug))
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Company already exists.")

    company = Company(
        name=payload.name.strip(),
        slug=slug,
        industry=payload.industry,
        website=payload.website,
        description=payload.description,
    )
    db.add(company)
    db.commit()
    db.refresh(company)
    return _serialize_companies(db, [company])[0]


@router.post(
    "/{company_id}/recruitment-info",
    response_model=RecruitmentInfoResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_recruitment_info(
    company_id: uuid.UUID,
    payload: RecruitmentInfoCreate,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> RecruitmentInfoResponse:
    """Add structured job role, package, and eligibility info for deterministic lookup (admin only)."""
    company = _get_company_or_404(db, company_id)

    info = CompanyRecruitmentInfo(
        company_id=company.id,
        academic_year=payload.academic_year,
        job_role=payload.job_role.strip(),
        package_lpa=payload.package_lpa,
        eligibility_criteria=payload.eligibility_criteria,
        min_cgpa=payload.min_cgpa,
        allowed_branches=payload.allowed_branches,
        selection_rounds=payload.selection_rounds,
        application_deadline=payload.application_deadline,
        notes=payload.notes,
    )
    db.add(info)
    db.commit()
    db.refresh(info)
    return RecruitmentInfoResponse.model_validate(info)


@router.post(
    "/{company_id}/documents",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_company_document(
    company_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    title: str = Form(default=""),
    background: bool = Form(default=False),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> DocumentUploadResponse:
    """Upload and index a company placement PDF brochure into pgvector (admin only)."""
    company = await asyncio.to_thread(_get_company_or_404, db, company_id)

    stored = await save_pdf_upload(file, COMPANY_KB_SUBDIR, settings)
    try:
        doc, reused, chunk_count = await asyncio.to_thread(
            _ingest_company_document_sync,
            db,
            stored=stored,
            title=title,
            owner_id=admin_user.id,
            company_id=company.id,
            background=background,
            settings=settings,
        )
    except InvalidPDFError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    if background and doc.processing_status == "pending":
        background_tasks.add_task(run_background_document_indexing, doc.id, COMPANY_KB_SUBDIR, settings)

    return DocumentUploadResponse(
        document=_serialize_doc_response(doc, chunk_count),
        deduplicated_reused=reused,
    )


@router.post("/{company_id}/ask")
def ask_company_question(
    company_id: uuid.UUID,
    payload: CompanyAskRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Query the Company Preparation Agent directly for a specific company."""
    company = _get_company_or_404(db, company_id)
    return run_company_prep_agent(
        db=db,
        user_id=current_user.id,
        query=payload.question,
        company_id=str(company.id),
    )


@router.delete("/{company_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_company(
    company_id: uuid.UUID,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
    settings: Settings = Depends(get_settings),
) -> None:
    """Delete a company, its associated KB records, and unreferenced PDFs (admin only)."""
    company = db.execute(
        select(Company).options(selectinload(Company.documents)).where(Company.id == company_id)
    ).scalar_one_or_none()
    if company is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Company not found.")

    stored_files = [doc.stored_filename for doc in company.documents]
    db.delete(company)
    db.commit()

    for fname in stored_files:
        cleanup_unreferenced_stored_file(
            db, stored_filename=fname, subdir=COMPANY_KB_SUBDIR, settings=settings
        )
