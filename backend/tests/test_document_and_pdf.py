"""Tests for PyMuPDF extraction, Tesseract OCR fallback, ReportLab PDFs, and pgvector RAG."""

import hashlib
import io
from pathlib import Path
from PIL import Image, ImageDraw
import pymupdf

from app.core.config import get_settings
from app.services.document_processor import chunk_extracted_document, extract_pdf_text
from app.services.pdf_generator import generate_document_summary_pdf, generate_interview_report_pdf
from app.services.rag_service import ingest_pdf_document, retrieve_relevant_chunks
from app.services.storage_service import StoredFile


def _make_text_pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=12)
    return doc.tobytes()


def _make_scanned_pdf_bytes(text: str) -> bytes:
    img = Image.new("RGB", (800, 220), color="white")
    draw = ImageDraw.Draw(img)
    draw.text((30, 80), text, fill="black")
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")

    doc = pymupdf.open()
    page = doc.new_page(width=800, height=220)
    page.insert_image(page.rect, stream=img_buf.getvalue())
    return doc.tobytes()


def test_pdf_extraction_and_ocr_fallback(tmp_path: Path):
    native_path = tmp_path / "native.pdf"
    native_path.write_bytes(
        _make_text_pdf_bytes(
            "ELIGIBILITY CRITERIA\nMinimum CGPA required is 7.5 for Computer Science students."
        )
    )
    extracted = extract_pdf_text(native_path)
    assert extracted.page_count == 1
    assert extracted.ocr_used is False
    assert "7.5" in extracted.full_text

    chunks = chunk_extracted_document(extracted)
    assert len(chunks) >= 1
    assert chunks[0].page_number == 1

    scanned_path = tmp_path / "scanned.pdf"
    scanned_path.write_bytes(_make_scanned_pdf_bytes("CAMPUS PLACEMENT NOTICE 2026"))
    ocr_extracted = extract_pdf_text(scanned_path)
    assert ocr_extracted.page_count == 1
    assert ocr_extracted.ocr_used is True
    assert "CAMPUS" in ocr_extracted.full_text.upper()


def test_reportlab_pdf_generation():
    summary_pdf = generate_document_summary_pdf(
        title="Placement Circular",
        original_filename="circular.pdf",
        summary={
            "executive_summary": "Annual campus drive details.",
            "eligibility_criteria": "7.0 CGPA",
            "important_dates": ["2026-10-15"],
            "package_details": "10 LPA",
            "key_notes": ["Bring two copies of resume."],
        },
    )
    assert summary_pdf.startswith(b"%PDF-")

    interview_pdf = generate_interview_report_pdf(
        {
            "category": "technical",
            "topic": "Backend Engineering",
            "overall_score": 8.2,
            "overall_summary": "Solid fundamentals.",
            "strengths": ["Clear SQL explanation"],
            "areas_for_improvement": ["Expand on indexing trade-offs"],
            "recommendations": ["Practice system design"],
            "question_breakdown": [
                {
                    "question_index": 1,
                    "question_text": "Explain database indexing.",
                    "transcript": "Indexes use B-trees to speed up lookups.",
                    "overall_score": 8.2,
                    "feedback": "Accurate and concise.",
                }
            ],
        }
    )
    assert interview_pdf.startswith(b"%PDF-")


def test_pgvector_ingestion_dedup_and_isolation(db_session, created_user_factory, tmp_path: Path):
    user1, _ = created_user_factory(name="Student One")
    user2, _ = created_user_factory(name="Student Two")

    pdf_bytes = _make_text_pdf_bytes(
        "SELECTION PROCESS\nRound 1 is Online Coding Test. Round 2 is Technical Interview on DSA and DBMS."
    )
    file_path = tmp_path / "drive.pdf"
    file_path.write_bytes(pdf_bytes)

    stored = StoredFile(
        original_filename="drive.pdf",
        stored_filename="test_drive.pdf",
        relative_path="uploads/documents/test_drive.pdf",
        absolute_path=file_path,
        mime_type="application/pdf",
        file_size_bytes=len(pdf_bytes),
        sha256_hash=hashlib.sha256(pdf_bytes).hexdigest(),
    )

    doc1, reused1 = ingest_pdf_document(
        db=db_session,
        stored_file=stored,
        title="Placement Drive Guide",
        scope="student_doc",
        owner_id=user1.id,
    )
    assert reused1 is False

    # Same SHA-256 for same owner reuses extraction & embeddings
    doc1_dup, reused2 = ingest_pdf_document(
        db=db_session,
        stored_file=stored,
        title="Placement Drive Guide",
        scope="student_doc",
        owner_id=user1.id,
    )
    assert reused2 is True
    assert doc1_dup.id == doc1.id

    # Owner retrieval succeeds
    hits_u1 = retrieve_relevant_chunks(
        db=db_session,
        query="What is Round 1 in selection process?",
        scope="student_doc",
        owner_id=user1.id,
        document_id=doc1.id,
    )
    assert len(hits_u1) >= 1
    assert "Online Coding" in hits_u1[0].content

    # Different student cannot retrieve user1's personal document chunks
    hits_u2 = retrieve_relevant_chunks(
        db=db_session,
        query="What is Round 1?",
        scope="student_doc",
        owner_id=user2.id,
        document_id=doc1.id,
    )
    assert hits_u2 == []
