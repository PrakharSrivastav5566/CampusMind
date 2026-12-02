"""Focused tests for Batch 1: chunk counts, failed PDF handling, case-insensitive company matching, and PDF titles."""

import hashlib
import uuid
import pymupdf
from sqlalchemy import select

from app.agents.company_agent import run_company_prep_agent
from app.core.config import get_settings
from app.db.models import Document, Resume
from app.services import llm_service
from app.utils.company_matching import extract_unlisted_company_candidate, match_company_in_text


def _pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    if text:
        page.insert_text((72, 72), text, fontsize=11)
    return doc.tobytes()


def test_student_document_chunk_counts_on_list_detail_and_summarize(
    client, created_user_factory, monkeypatch
):
    """Fix 1: GET /documents, GET /documents/{id}, and POST /documents/{id}/summarize report real chunk_count."""
    _, student_headers = created_user_factory(role="student", name="Chunk Count Student")

    svc = llm_service.get_llm_service()

    def fake_generate_json(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
        return (
            {
                "executive_summary": "Placement drive summary.",
                "eligibility_criteria": "7.5 CGPA",
                "important_dates": ["2026-11-15"],
                "package_details": "12 LPA",
                "selection_process": ["OA", "Technical"],
                "required_documents": ["Resume"],
                "key_notes": ["Carry ID"],
            },
            llm_service.LLMResponse(
                text="{}", model="gemini-2.5-flash", prompt_tokens=30, completion_tokens=20, total_tokens=50, latency_ms=5
            ),
        )

    monkeypatch.setattr(svc, "generate_json", fake_generate_json)

    up = client.post(
        "/documents/upload",
        headers=student_headers,
        data={"title": "Drive Details"},
        files={
            "file": (
                "drive.pdf",
                _pdf_bytes("Campus Drive Details 2026. Eligibility is 7.5 CGPA and package is 12 LPA."),
                "application/pdf",
            )
        },
    )
    assert up.status_code == 201
    uploaded_doc = up.json()["document"]
    doc_id = uploaded_doc["id"]
    expected_chunks = uploaded_doc["chunk_count"]
    assert expected_chunks >= 1

    try:
        listed = client.get("/documents", headers=student_headers)
        assert listed.status_code == 200
        matched = next(d for d in listed.json() if d["id"] == doc_id)
        assert matched["chunk_count"] == expected_chunks

        detail = client.get(f"/documents/{doc_id}", headers=student_headers)
        assert detail.status_code == 200
        assert detail.json()["chunk_count"] == expected_chunks

        summ = client.post(f"/documents/{doc_id}/summarize", headers=student_headers)
        assert summ.status_code == 200
        assert summ.json()["document"]["chunk_count"] == expected_chunks
    finally:
        client.delete(f"/documents/{doc_id}", headers=student_headers)


def test_failed_pdf_upload_returns_422_no_stale_rows_and_retry_cleans_obsolete_failed_rows(
    client, db_session, created_user_factory
):
    """
    Fix 2:
    - Malformed or unreadable (0-text) PDF uploads return 422 (never 500) across student doc,
      admin company doc, and resume routes without leaving stale DB records or orphan files.
    - Retrying upload cleans up any obsolete 'failed' row for the same file/filename.
    """
    student, student_headers = created_user_factory(role="student", name="Failed Upload Student")
    _, admin_headers = created_user_factory(role="admin", name="Failed Upload Admin")
    settings = get_settings()

    co_name = f"FailSafeCo_{uuid.uuid4().hex[:6]}"
    company_id = client.post("/companies", headers=admin_headers, json={"name": co_name}).json()["id"]

    corrupt_pdf = b"%PDF-1.4\n%corrupted-binary-garbage-without-xref-or-pages"
    blank_pdf = _pdf_bytes("")  # valid PDF structure, 0 extractable characters
    good_doc_id = None
    try:
        # 1. Corrupt PDF -> student /documents/upload returns 422, 0 stale rows
        bad_doc = client.post(
            "/documents/upload",
            headers=student_headers,
            files={"file": ("broken_circular.pdf", corrupt_pdf, "application/pdf")},
        )
        assert bad_doc.status_code == 422
        assert (
            db_session.execute(
                select(Document).where(Document.owner_id == student.id, Document.scope == "student_doc")
            ).scalars().all()
            == []
        )

        # 2. Blank / unreadable 0-text PDF -> student /documents/upload returns 422, 0 stale rows
        blank_resp = client.post(
            "/documents/upload",
            headers=student_headers,
            files={"file": ("blank.pdf", blank_pdf, "application/pdf")},
        )
        assert blank_resp.status_code == 422
        assert client.get("/documents", headers=student_headers).json() == []

        # 3. Corrupt PDF -> /resumes/upload returns 422, 0 stale resume rows
        bad_res = client.post(
            "/resumes/upload",
            headers=student_headers,
            files={"file": ("broken_resume.pdf", corrupt_pdf, "application/pdf")},
        )
        assert bad_res.status_code == 422
        assert (
            db_session.execute(select(Resume).where(Resume.user_id == student.id)).scalars().all() == []
        )

        # 4. Corrupt PDF -> /companies/admin/documents (sync) returns 422, 0 stale company docs
        bad_co_doc = client.post(
            "/companies/admin/documents",
            headers=admin_headers,
            data={"company_id": company_id},
            files={"file": ("broken_brochure.pdf", corrupt_pdf, "application/pdf")},
        )
        assert bad_co_doc.status_code == 422
        assert (
            client.get(f"/companies/admin/documents?company_id={company_id}", headers=admin_headers).json()
            == []
        )

        # 5. Simulate an obsolete 'failed' row from an earlier background attempt, then retry valid upload
        obsolete_failed = Document(
            id=uuid.uuid4(),
            owner_id=student.id,
            scope="student_doc",
            title="retry_circular",
            original_filename="retry_circular.pdf",
            stored_filename=f"{uuid.uuid4().hex}.pdf",
            mime_type="application/pdf",
            file_size_bytes=200,
            sha256_hash=hashlib.sha256(b"old-failed").hexdigest(),
            page_count=0,
            ocr_used=False,
            extracted_text="",
            processing_status="failed",
            processing_error="Simulated historical error",
        )
        db_session.add(obsolete_failed)
        db_session.commit()

        retry_ok = client.post(
            "/documents/upload",
            headers=student_headers,
            files={
                "file": (
                    "retry_circular.pdf",
                    _pdf_bytes("Retry Circular: Minimum CGPA 7.0 and Package 11 LPA."),
                    "application/pdf",
                )
            },
        )
        assert retry_ok.status_code == 201
        good_doc_id = retry_ok.json()["document"]["id"]

        listed = client.get("/documents", headers=student_headers).json()
        assert len(listed) == 1
        assert listed[0]["id"] == good_doc_id
        assert listed[0]["processing_status"] == "indexed"
        assert listed[0]["chunk_count"] >= 1
    finally:
        if good_doc_id:
            client.delete(f"/documents/{good_doc_id}", headers=student_headers)
        client.delete(f"/companies/{company_id}", headers=admin_headers)


def test_case_insensitive_company_name_matching_variants(
    db_session, created_user_factory
):
    """Fix 3: Matching works identically for 'Google', 'google', 'GOOGLE' and listed KB companies."""
    user, _ = created_user_factory(role="student", name="Case Student")

    class _DummyCo:
        def __init__(self, name: str, slug: str):
            self.name = name
            self.slug = slug

    sample = [_DummyCo("Infosys", "infosys"), _DummyCo("Capgemini Consulting India", "capgemini-consulting-india")]
    for query in (
        "Tell me about Infosys",
        "tell me about infosys",
        "TELL ME ABOUT INFOSYS",
        "CAPGEMINI selection rounds",
    ):
        assert match_company_in_text(sample, query) is not None

    # Unlisted company across Google / google / GOOGLE
    for variant in ("Google", "google", "GOOGLE"):
        for q in (f"Tell me about {variant}", f"Start a mock interview for {variant}", f"{variant} package"):
            cand = extract_unlisted_company_candidate(q)
            assert cand is not None and cand.lower() == "google", f"Failed on query: {q}"

            res = run_company_prep_agent(
                db=db_session,
                user_id=user.id,
                query=f"Tell me about {variant}",
                company_id=None,
            )
            assert res["source"] == "knowledge_base_miss"
            assert res["used_llm"] is False
            assert res["citations"] == []


def test_standardized_pdf_title_strips_extension_preserving_original_filename(
    client, created_user_factory
):
    """
    Fix 4: Omitting 'title' (e.g., quick upload) stores clean title without '.pdf',
    consistent with Admin Documents and Documents pages, while preserving original_filename.
    """
    _, student_headers = created_user_factory(role="student", name="Title Student")
    _, admin_headers = created_user_factory(role="admin", name="Title Admin")

    co_name = f"TitleCorp_{uuid.uuid4().hex[:6]}"
    company_id = client.post("/companies", headers=admin_headers, json={"name": co_name}).json()["id"]
    student_doc_id = None
    admin_doc_id = None
    try:
        # Student doc upload with omitted title (simulating Chat quick upload fallback)
        up_student = client.post(
            "/documents/upload",
            headers=student_headers,
            files={
                "file": (
                    "Campus_Notice_2026.PDF",
                    _pdf_bytes("Placement schedule released for 2026 batch."),
                    "application/pdf",
                )
            },
        )
        assert up_student.status_code == 201
        s_doc = up_student.json()["document"]
        student_doc_id = s_doc["id"]
        assert s_doc["title"] == "Campus_Notice_2026"
        assert s_doc["original_filename"] == "Campus_Notice_2026.PDF"

        # Admin company KB upload with omitted title
        up_admin = client.post(
            "/companies/admin/documents",
            headers=admin_headers,
            data={"company_id": company_id},
            files={
                "file": (
                    "Company_Brochure_2026.pdf",
                    _pdf_bytes(f"{co_name} Brochure details for Software Engineer role."),
                    "application/pdf",
                )
            },
        )
        assert up_admin.status_code == 201
        a_doc = up_admin.json()
        admin_doc_id = a_doc["id"]
        assert a_doc["title"] == "Company_Brochure_2026"
        assert a_doc["original_filename"] == "Company_Brochure_2026.pdf"

        # Verify download still preserves original_filename with .pdf
        dl = client.get(f"/companies/admin/documents/{admin_doc_id}/download", headers=admin_headers)
        assert dl.status_code == 200
        assert "Company_Brochure_2026.pdf" in dl.headers.get("content-disposition", "")
    finally:
        if student_doc_id:
            client.delete(f"/documents/{student_doc_id}", headers=student_headers)
        if admin_doc_id:
            client.delete(f"/companies/admin/documents/{admin_doc_id}", headers=admin_headers)
        client.delete(f"/companies/{company_id}", headers=admin_headers)
