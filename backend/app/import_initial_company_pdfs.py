"""Idempotent CLI importer for initial company placement PDFs.

Inspects PDF contents (PyMuPDF + Tesseract OCR fallback), identifies company names from
the extracted text, associates or creates Company rows in PostgreSQL, copies originals into
managed Company KB storage while preserving source files, and runs local SentenceTransformer
embedding + pgvector storage via the shared RAG ingestion pipeline (0 Gemini API calls).
"""

import argparse
from dataclasses import dataclass
import hashlib
from pathlib import Path
import shutil
import uuid
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Company, Document, User
from app.db.session import SessionLocal
from app.services.document_processor import extract_pdf_text
from app.services.rag_service import get_document_chunk_counts, ingest_pdf_document
from app.services.storage_service import StoredFile
from app.utils.company_matching import extract_company_name_from_pdf_text, match_company_in_text
from app.utils.text_parsers import slugify

COMPANY_KB_SUBDIR = "uploads/company_kb"
DEFAULT_SOURCE_CANDIDATES = ("initial_company_pdfs", "initial_comapny_pdf")


@dataclass
class PdfImportResult:
    filename: str
    company_name: str | None
    status: str  # indexed | reused | failed
    page_count: int = 0
    chunk_count: int = 0
    ocr_used: bool = False
    error: str | None = None


def resolve_source_dir(settings: Settings, explicit_dir: str | None = None) -> Path:
    """Resolve initial company PDF folder inside configured storage directory."""
    if explicit_dir:
        candidate = Path(explicit_dir)
        if not candidate.exists():
            raise FileNotFoundError(f"Source directory does not exist: {candidate}")
        return candidate

    base = Path(settings.storage_dir)
    for name in DEFAULT_SOURCE_CANDIDATES:
        candidate = base / name
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError(
        f"No initial company PDF folder found under {base} (checked {', '.join(DEFAULT_SOURCE_CANDIDATES)})."
    )


def _get_default_admin_id(db: Session) -> uuid.UUID | None:
    admin = db.execute(
        select(User).where(User.role == "admin").order_by(User.created_at.asc())
    ).scalar_one_or_none()
    return admin.id if admin else None


def _resolve_or_create_company(db: Session, detected_name: str) -> Company:
    companies = db.execute(select(Company)).scalars().all()
    matched = match_company_in_text(companies, detected_name)
    if matched is not None:
        return matched

    base_slug = slugify(detected_name)
    existing_slug = db.execute(select(Company).where(Company.slug == base_slug)).scalar_one_or_none()
    if existing_slug is not None:
        return existing_slug

    company = Company(
        name=detected_name,
        slug=base_slug,
        description=f"Campus placement knowledge base records for {detected_name}.",
    )
    db.add(company)
    db.commit()
    db.refresh(company)
    return company


def _copy_to_managed_kb_storage(
    src_path: Path,
    *,
    sha256_hash: str,
    settings: Settings,
) -> StoredFile:
    target_dir = Path(settings.storage_dir).resolve() / COMPANY_KB_SUBDIR
    target_dir.mkdir(parents=True, exist_ok=True)
    stored_filename = f"{uuid.uuid4().hex}.pdf"
    dest_path = target_dir / stored_filename
    shutil.copy2(src_path, dest_path)

    return StoredFile(
        original_filename=src_path.name[:255],
        stored_filename=stored_filename,
        relative_path=f"{COMPANY_KB_SUBDIR}/{stored_filename}",
        absolute_path=dest_path,
        mime_type="application/pdf",
        file_size_bytes=dest_path.stat().st_size,
        sha256_hash=sha256_hash,
    )


def import_directory(
    source_dir: Path,
    *,
    db: Session,
    settings: Settings,
) -> list[PdfImportResult]:
    """Idempotently inspect and import all PDFs in source_dir into Company KB + pgvector."""
    pdf_files = sorted(source_dir.glob("*.pdf"))
    owner_id = _get_default_admin_id(db)
    results: list[PdfImportResult] = []

    for pdf_path in pdf_files:
        raw_bytes = pdf_path.read_bytes()
        if not raw_bytes.lstrip()[:5].startswith(b"%PDF-"):
            results.append(
                PdfImportResult(
                    filename=pdf_path.name,
                    company_name=None,
                    status="failed",
                    error="File is not a valid PDF header (%PDF- missing).",
                )
            )
            continue

        sha256_hash = hashlib.sha256(raw_bytes).hexdigest()

        # Idempotent fast check: if already indexed in company_kb with identical SHA-256, reuse cleanly
        existing_indexed = db.execute(
            select(Document).where(
                Document.sha256_hash == sha256_hash,
                Document.scope == "company_kb",
                Document.processing_status == "indexed",
            )
        ).scalar_one_or_none()
        if existing_indexed is not None:
            comp = db.get(Company, existing_indexed.company_id) if existing_indexed.company_id else None
            counts = get_document_chunk_counts(db, [existing_indexed.id])
            results.append(
                PdfImportResult(
                    filename=pdf_path.name,
                    company_name=comp.name if comp else None,
                    status="reused",
                    page_count=existing_indexed.page_count,
                    chunk_count=counts.get(existing_indexed.id, 0),
                    ocr_used=existing_indexed.ocr_used,
                )
            )
            continue

        # 1. Inspect actual PDF content (native text + Tesseract OCR fallback)
        try:
            extracted = extract_pdf_text(pdf_path)
        except Exception as exc:
            results.append(
                PdfImportResult(
                    filename=pdf_path.name,
                    company_name=None,
                    status="failed",
                    error=f"Unreadable PDF: {type(exc).__name__}: {exc}",
                )
            )
            continue

        if len(extracted.full_text.strip()) < 40:
            results.append(
                PdfImportResult(
                    filename=pdf_path.name,
                    company_name=None,
                    status="failed",
                    page_count=extracted.page_count,
                    ocr_used=extracted.ocr_used,
                    error="PDF contains no extractable native or OCR text.",
                )
            )
            continue

        # 2. Identify company name strictly from extracted content
        detected_company = extract_company_name_from_pdf_text(extracted.full_text)
        if not detected_company:
            results.append(
                PdfImportResult(
                    filename=pdf_path.name,
                    company_name=None,
                    status="failed",
                    page_count=extracted.page_count,
                    ocr_used=extracted.ocr_used,
                    error="Could not identify company name from PDF text content.",
                )
            )
            continue

        company = _resolve_or_create_company(db, detected_company)

        # Clean up any previously failed record for the same sha256+company before re-ingesting
        prev_failed = db.execute(
            select(Document).where(
                Document.sha256_hash == sha256_hash,
                Document.scope == "company_kb",
                Document.company_id == company.id,
                Document.processing_status != "indexed",
            )
        ).scalar_one_or_none()
        if prev_failed is not None:
            db.delete(prev_failed)
            db.commit()

        # 3. Copy into managed company_kb storage (keeping original file untouched) & run shared RAG pipeline
        stored = _copy_to_managed_kb_storage(pdf_path, sha256_hash=sha256_hash, settings=settings)
        title = f"{company.name} Placement Notice ({pdf_path.stem})"
        doc, reused = ingest_pdf_document(
            db=db,
            stored_file=stored,
            title=title,
            scope="company_kb",
            owner_id=owner_id,
            company_id=company.id,
            background=False,
            cleanup_duplicate_subdir=COMPANY_KB_SUBDIR,
            settings=settings,
        )
        counts = get_document_chunk_counts(db, [doc.id])
        results.append(
            PdfImportResult(
                filename=pdf_path.name,
                company_name=company.name,
                status="reused" if reused else doc.processing_status,
                page_count=doc.page_count,
                chunk_count=counts.get(doc.id, 0),
                ocr_used=doc.ocr_used,
                error=doc.processing_error,
            )
        )

    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Idempotently import initial company placement PDFs into CampusMind Knowledge Base"
    )
    parser.add_argument("--source-dir", default=None, help="Override path to folder of PDFs")
    args = parser.parse_args()

    settings = get_settings()
    source_dir = resolve_source_dir(settings, args.source_dir)
    print(f"Scanning initial company PDFs in: {source_dir}")

    with SessionLocal() as db:
        results = import_directory(source_dir, db=db, settings=settings)

    indexed = sum(1 for r in results if r.status == "indexed")
    reused = sum(1 for r in results if r.status == "reused")
    failed = sum(1 for r in results if r.status == "failed")

    for r in results:
        print(
            f"[{r.status.upper()}] {r.filename} -> Company='{r.company_name}' | "
            f"pages={r.page_count} | chunks={r.chunk_count} | ocr_used={r.ocr_used}"
            + (f" | ERROR={r.error}" if r.error else "")
        )
    print(f"\nSummary: total={len(results)}, indexed={indexed}, reused={reused}, failed={failed}")


if __name__ == "__main__":
    main()
