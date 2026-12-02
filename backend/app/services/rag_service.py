"""Shared pgvector ingestion, indexing, lifecycle management, and semantic retrieval pipeline."""

from dataclasses import dataclass
from pathlib import Path
import uuid
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.logging import get_logger
from app.db.models import Company, Document, DocumentChunk, utcnow
from app.db.session import SessionLocal
from app.services.document_processor import chunk_extracted_document, extract_pdf_text
from app.services.embedding_service import embed_query, embed_texts
from app.services.storage_service import StoredFile, delete_stored_file, resolve_stored_file

logger = get_logger(__name__)


@dataclass(frozen=True)
class RetrievedChunk:
    """Retrieved document chunk with similarity score and source citation fields."""

    document_id: uuid.UUID
    document_title: str
    original_filename: str
    page_number: int | None
    section_title: str | None
    content: str
    similarity: float
    company_name: str | None = None

    def to_citation(self) -> dict:
        """Convert chunk metadata into client-facing citation object."""
        return {
            "document_id": str(self.document_id),
            "title": self.document_title,
            "filename": self.original_filename,
            "page_number": self.page_number,
            "section_title": self.section_title,
            "company_name": self.company_name,
            "similarity": round(self.similarity, 3),
            "excerpt": self.content[:220],
        }


def cleanup_unreferenced_stored_file(
    db: Session,
    *,
    stored_filename: str,
    subdir: str,
    settings: Settings,
) -> bool:
    """Delete a stored PDF from disk only when no DB Document still references it."""
    if not stored_filename:
        return False
    remaining = db.execute(
        select(func.count(Document.id)).where(Document.stored_filename == stored_filename)
    ).scalar_one()
    if remaining == 0:
        return delete_stored_file(subdir, stored_filename, settings)
    return False


def default_document_title(original_filename: str) -> str:
    """Derive a clean display title from a PDF filename while preserving original_filename separately."""
    stem = Path(original_filename).stem.strip()
    return stem or original_filename


def get_document_chunk_counts(db: Session, document_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    """Return pgvector chunk counts per document ID in a single SQL query."""
    if not document_ids:
        return {}
    rows = db.execute(
        select(DocumentChunk.document_id, func.count(DocumentChunk.id))
        .where(DocumentChunk.document_id.in_(document_ids))
        .group_by(DocumentChunk.document_id)
    ).all()
    return {doc_id: int(cnt) for doc_id, cnt in rows}


def _index_document_from_path(
    db: Session,
    document: Document,
    file_path: Path,
    *,
    raise_on_error: bool = True,
    cleanup_subdir: str | None = None,
    settings: Settings | None = None,
) -> Document:
    """Extract, chunk, locally embed, and store pgvector chunks for an existing Document row."""
    doc_id = document.id
    scope = document.scope

    db.execute(delete(DocumentChunk).where(DocumentChunk.document_id == doc_id))
    document.processing_status = "processing"
    document.processing_error = None
    document.updated_at = utcnow()
    db.commit()

    try:
        extracted = extract_pdf_text(file_path)
        chunks = chunk_extracted_document(extracted)

        document.page_count = extracted.page_count
        document.ocr_used = extracted.ocr_used
        document.extracted_text = extracted.full_text

        if chunks:
            embeddings = embed_texts([chunk.content for chunk in chunks])
            for chunk, vector in zip(chunks, embeddings, strict=True):
                db.add(
                    DocumentChunk(
                        document_id=doc_id,
                        chunk_index=chunk.chunk_index,
                        page_number=chunk.page_number,
                        section_title=chunk.section_title,
                        content=chunk.content,
                        embedding=vector,
                        metadata_json={
                            "scope": scope,
                            "page_number": chunk.page_number,
                            "section_title": chunk.section_title,
                        },
                    )
                )

        document.processing_status = "indexed"
        document.processing_error = None
        document.updated_at = utcnow()
        db.commit()
        db.refresh(document)
        return document
    except Exception as exc:
        db.rollback()
        err_msg = f"{type(exc).__name__}: {str(exc)[:800]}"
        logger.error("Document indexing failed for %s: %s", doc_id, err_msg)
        failed_doc = db.get(Document, doc_id)
        if raise_on_error:
            if failed_doc is not None:
                stored_fname = failed_doc.stored_filename
                db.delete(failed_doc)
                db.commit()
                if cleanup_subdir and settings is not None:
                    cleanup_unreferenced_stored_file(
                        db, stored_filename=stored_fname, subdir=cleanup_subdir, settings=settings
                    )
            raise
        if failed_doc is not None:
            failed_doc.processing_status = "failed"
            failed_doc.processing_error = err_msg
            failed_doc.updated_at = utcnow()
            db.commit()
            db.refresh(failed_doc)
        return failed_doc or document


def run_background_document_indexing(
    document_id: uuid.UUID,
    subdir: str,
    settings: Settings,
) -> None:
    """Background worker entrypoint that indexes a pending document using an isolated DB session."""
    with SessionLocal() as db:
        document = db.get(Document, document_id)
        if document is None:
            return
        try:
            file_path = resolve_stored_file(subdir, document.stored_filename, settings)
        except Exception as exc:
            document.processing_status = "failed"
            document.processing_error = f"{type(exc).__name__}: {str(exc)[:800]}"
            document.updated_at = utcnow()
            db.commit()
            return
        _index_document_from_path(db, document, file_path, raise_on_error=False)


def ingest_pdf_document(
    *,
    db: Session,
    stored_file: StoredFile,
    title: str,
    scope: str,
    owner_id: uuid.UUID | None = None,
    company_id: uuid.UUID | None = None,
    background: bool = False,
    cleanup_duplicate_subdir: str | None = None,
    settings: Settings | None = None,
) -> tuple[Document, bool]:
    """
    Extract, chunk, embed locally, and store a PDF document in PostgreSQL + pgvector.
    Reuses existing indexed extraction & embeddings if the same SHA-256 already exists in the same scope/owner.
    Returns (document, deduplicated_reused).
    """
    existing_stmt = select(Document).where(
        Document.sha256_hash == stored_file.sha256_hash,
        Document.scope == scope,
        Document.processing_status == "indexed",
    )
    if scope == "student_doc":
        existing_stmt = existing_stmt.where(Document.owner_id == owner_id)
    elif scope == "company_kb":
        existing_stmt = existing_stmt.where(Document.company_id == company_id)

    existing = db.execute(existing_stmt).scalar_one_or_none()
    if existing is not None:
        if (
            cleanup_duplicate_subdir
            and settings is not None
            and existing.stored_filename != stored_file.stored_filename
        ):
            delete_stored_file(cleanup_duplicate_subdir, stored_file.stored_filename, settings)
        return existing, True

    # Clean up obsolete failed rows in this scope/owner/company for the same file or filename on retry
    stale_stmt = select(Document).where(
        Document.scope == scope,
        Document.processing_status == "failed",
        or_(
            Document.sha256_hash == stored_file.sha256_hash,
            Document.original_filename == stored_file.original_filename,
        ),
    )
    if scope == "student_doc":
        stale_stmt = stale_stmt.where(Document.owner_id == owner_id)
    elif scope == "company_kb":
        stale_stmt = stale_stmt.where(Document.company_id == company_id)

    stale_rows = db.execute(stale_stmt).scalars().all()
    if stale_rows:
        stale_filenames = [row.stored_filename for row in stale_rows]
        for row in stale_rows:
            db.delete(row)
        db.commit()
        if cleanup_duplicate_subdir and settings is not None:
            for fname in stale_filenames:
                if fname != stored_file.stored_filename:
                    cleanup_unreferenced_stored_file(
                        db, stored_filename=fname, subdir=cleanup_duplicate_subdir, settings=settings
                    )

    document = Document(
        owner_id=owner_id,
        company_id=company_id,
        scope=scope,
        title=title.strip() or default_document_title(stored_file.original_filename),
        original_filename=stored_file.original_filename,
        stored_filename=stored_file.stored_filename,
        mime_type=stored_file.mime_type,
        file_size_bytes=stored_file.file_size_bytes,
        sha256_hash=stored_file.sha256_hash,
        page_count=0,
        ocr_used=False,
        extracted_text="",
        processing_status="pending" if background else "processing",
        processing_error=None,
    )
    db.add(document)
    db.commit()
    db.refresh(document)

    if background:
        return document, False

    indexed = _index_document_from_path(
        db,
        document,
        stored_file.absolute_path,
        raise_on_error=True,
        cleanup_subdir=cleanup_duplicate_subdir,
        settings=settings,
    )
    return indexed, False


def replace_pdf_document(
    *,
    db: Session,
    document: Document,
    stored_file: StoredFile,
    subdir: str,
    settings: Settings,
    title: str | None = None,
    company_id: uuid.UUID | None = None,
    background: bool = False,
) -> Document:
    """Replace a document's PDF binary, clean up old file/chunks, and re-index into pgvector."""
    old_stored_filename = document.stored_filename

    db.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document.id))
    if title is not None and title.strip():
        document.title = title.strip()
    if company_id is not None:
        document.company_id = company_id
    document.original_filename = stored_file.original_filename
    document.stored_filename = stored_file.stored_filename
    document.mime_type = stored_file.mime_type
    document.file_size_bytes = stored_file.file_size_bytes
    document.sha256_hash = stored_file.sha256_hash
    document.page_count = 0
    document.ocr_used = False
    document.extracted_text = ""
    document.summary_json = None
    document.processing_status = "pending" if background else "processing"
    document.processing_error = None
    document.updated_at = utcnow()
    db.commit()
    db.refresh(document)

    if old_stored_filename and old_stored_filename != stored_file.stored_filename:
        cleanup_unreferenced_stored_file(
            db, stored_filename=old_stored_filename, subdir=subdir, settings=settings
        )

    if background:
        return document

    return _index_document_from_path(db, document, stored_file.absolute_path, raise_on_error=False)


def reprocess_pdf_document(
    *,
    db: Session,
    document: Document,
    subdir: str,
    settings: Settings,
    background: bool = False,
) -> Document:
    """Re-extract text/OCR, re-chunk, and rebuild pgvector embeddings from the stored PDF."""
    file_path = resolve_stored_file(subdir, document.stored_filename, settings)
    if background:
        db.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document.id))
        document.processing_status = "pending"
        document.processing_error = None
        document.updated_at = utcnow()
        db.commit()
        db.refresh(document)
        return document

    return _index_document_from_path(db, document, file_path, raise_on_error=False)


def delete_pdf_document(
    *,
    db: Session,
    document: Document,
    subdir: str,
    settings: Settings,
) -> None:
    """Delete a Document (cascading chunks) and remove its stored file if no longer referenced."""
    stored_filename = document.stored_filename
    db.delete(document)
    db.commit()
    cleanup_unreferenced_stored_file(
        db, stored_filename=stored_filename, subdir=subdir, settings=settings
    )


def retrieve_relevant_chunks(
    *,
    db: Session,
    query: str,
    scope: str,
    top_k: int = 5,
    owner_id: uuid.UUID | None = None,
    company_id: uuid.UUID | None = None,
    document_id: uuid.UUID | None = None,
) -> list[RetrievedChunk]:
    """Perform pgvector cosine similarity search scoped strictly by indexed status, KB, or owner."""
    if not query.strip():
        return []

    query_vec = embed_query(query)
    distance_expr = DocumentChunk.embedding.cosine_distance(query_vec).label("distance")

    stmt = (
        select(
            DocumentChunk,
            Document.title,
            Document.original_filename,
            Company.name.label("company_name"),
            distance_expr,
        )
        .join(Document, DocumentChunk.document_id == Document.id)
        .outerjoin(Company, Document.company_id == Company.id)
        .where(
            Document.scope == scope,
            Document.processing_status == "indexed",
        )
    )

    if scope == "student_doc":
        if owner_id is None:
            return []
        stmt = stmt.where(Document.owner_id == owner_id)
    if company_id is not None:
        stmt = stmt.where(Document.company_id == company_id)
    if document_id is not None:
        stmt = stmt.where(Document.id == document_id)

    stmt = stmt.order_by(distance_expr.asc()).limit(top_k)
    rows = db.execute(stmt).all()

    results: list[RetrievedChunk] = []
    for chunk, doc_title, orig_filename, company_name, distance in rows:
        similarity = max(0.0, 1.0 - float(distance))
        results.append(
            RetrievedChunk(
                document_id=chunk.document_id,
                document_title=doc_title,
                original_filename=orig_filename,
                page_number=chunk.page_number,
                section_title=chunk.section_title,
                content=chunk.content,
                similarity=similarity,
                company_name=company_name,
            )
        )
    return results
