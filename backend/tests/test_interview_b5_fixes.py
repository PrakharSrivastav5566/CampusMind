"""Focused tests for B5: WebSocket session validation, missing-resume checks, and company filtering."""

from datetime import datetime, timedelta, timezone
import hashlib
import uuid
import jwt
import pytest
from starlette.websockets import WebSocketDisconnect

from app.core.config import get_settings
from app.db.models import Company, Document, DocumentChunk
from app.services import llm_service
from app.services.embedding_service import embed_texts


def _mock_interview_llm(monkeypatch, calls_counter=None):
    svc = llm_service.get_llm_service()

    def fake_generate_json(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
        if calls_counter is not None:
            calls_counter["count"] += 1
        if operation == "generate_questions":
            data = {
                "questions": [
                    {"question_text": "Explain ACID properties.", "focus_area": "DBMS", "difficulty": "medium"}
                ]
            }
        elif operation == "evaluate_answer":
            data = {
                "relevance_score": 8.0,
                "technical_score": 8.0,
                "clarity_score": 8.0,
                "completeness_score": 8.0,
                "communication_score": 8.0,
                "overall_score": 8.0,
                "feedback_text": "Clear explanation.",
                "strengths": ["Accurate"],
                "improvements": ["Add example"],
            }
        else:
            data = {
                "overall_summary": "Solid performance.",
                "strengths": ["Clear"],
                "areas_for_improvement": ["More examples"],
                "recommendations": ["Practice"],
            }
        return data, llm_service.LLMResponse(
            text="{}", model="gemini-2.5-flash", prompt_tokens=20, completion_tokens=20, total_tokens=40, latency_ms=5
        )

    monkeypatch.setattr(svc, "generate_json", fake_generate_json)


def test_websocket_rejects_invalid_unowned_expired_and_completed_sessions(
    client, created_user_factory, monkeypatch
):
    """Scenario 1: Invalid, expired, unowned, and completed WebSocket sessions fail gracefully."""
    user_a, headers_a = created_user_factory(role="student", name="WS Owner")
    _, headers_b = created_user_factory(role="student", name="WS Intruder")
    token_a = headers_a["Authorization"].split(" ", 1)[1]
    token_b = headers_b["Authorization"].split(" ", 1)[1]
    settings = get_settings()

    _mock_interview_llm(monkeypatch)

    sess_resp = client.post(
        "/interviews",
        headers=headers_a,
        json={"category": "technical", "topic": "DBMS", "total_questions": 1},
    )
    assert sess_resp.status_code == 201
    sess = sess_resp.json()
    session_id = sess["id"]
    q_id = sess["questions"][0]["id"]

    # 1a. Invalid token -> rejected gracefully
    with pytest.raises(WebSocketDisconnect) as exc_bad_tok:
        with client.websocket_connect(f"/interviews/ws/{session_id}?token=not-a-jwt"):
            pass
    assert exc_bad_tok.value.code == 1008

    # 1b. Expired JWT token -> rejected gracefully
    expired_token = jwt.encode(
        {
            "sub": str(user_a.id),
            "role": user_a.role,
            "exp": int((datetime.now(timezone.utc) - timedelta(minutes=5)).timestamp()),
        },
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(WebSocketDisconnect) as exc_exp:
        with client.websocket_connect(f"/interviews/ws/{session_id}?token={expired_token}"):
            pass
    assert exc_exp.value.code == 1008

    # 1c. Non-existent session UUID -> rejected before accept without server traceback
    with pytest.raises(WebSocketDisconnect) as exc_missing:
        with client.websocket_connect(f"/interviews/ws/{uuid.uuid4()}?token={token_a}"):
            pass
    assert exc_missing.value.code == 1008

    # 1d. Session owned by another user -> rejected before accept
    with pytest.raises(WebSocketDisconnect) as exc_other:
        with client.websocket_connect(f"/interviews/ws/{session_id}?token={token_b}"):
            pass
    assert exc_other.value.code == 1008

    # 1e. Malformed JSON on active WS returns structured error frame and keeps socket usable,
    # then completing the session rejects subsequent WS connections cleanly.
    with client.websocket_connect(f"/interviews/ws/{session_id}?token={token_a}") as ws:
        ws.send_text("{broken-json")
        err_msg = ws.receive_json()
        assert err_msg["type"] == "error"

        ws.send_json(
            {
                "type": "text_answer",
                "question_id": q_id,
                "transcript": "ACID guarantees Atomicity, Consistency, Isolation, Durability.",
            }
        )
        ok_msg = ws.receive_json()
        assert ok_msg["type"] == "result"
        assert ok_msg["data"]["session_status"] == "completed"

    # Re-connecting to completed session -> rejected gracefully with 1008
    with pytest.raises(WebSocketDisconnect) as exc_done:
        with client.websocket_connect(f"/interviews/ws/{session_id}?token={token_a}"):
            pass
    assert exc_done.value.code == 1008


def test_missing_resume_interview_rejected_cleanly_no_llm(
    client, created_user_factory, monkeypatch
):
    """Scenario 2: Starting a resume-based interview without a resume fails deterministically (0 LLM)."""
    _, student_headers = created_user_factory(role="student", name="No Resume Interviewer")
    _, other_headers = created_user_factory(role="student", name="Other Resume Owner")

    calls = {"count": 0}
    _mock_interview_llm(monkeypatch, calls_counter=calls)

    # 2a. category='resume' with no uploaded resume -> HTTP 400, 0 Gemini calls
    no_res = client.post(
        "/interviews",
        headers=student_headers,
        json={"category": "resume", "topic": "Projects", "total_questions": 2},
    )
    assert no_res.status_code == 400
    assert "no uploaded resume" in no_res.json()["detail"].lower()
    assert calls["count"] == 0

    # 2b. Explicit non-existent resume_id -> HTTP 404, 0 Gemini calls
    bad_id = client.post(
        "/interviews",
        headers=student_headers,
        json={"category": "technical", "resume_id": str(uuid.uuid4()), "total_questions": 2},
    )
    assert bad_id.status_code == 404
    assert "selected resume was not found" in bad_id.json()["detail"].lower()
    assert calls["count"] == 0

    # 2c. General technical interview without a resume still works normally
    tech_ok = client.post(
        "/interviews",
        headers=student_headers,
        json={"category": "technical", "topic": "DSA", "total_questions": 1},
    )
    assert tech_ok.status_code == 201
    assert calls["count"] == 1


def test_company_filtering_consistency_between_frontend_metadata_and_backend(
    client, db_session, created_user_factory, monkeypatch
):
    """
    Scenario 3: A company with an 'indexed' document that has 0 DocumentChunk rows
    (and no recruitment_info) has chunk_count == 0 in /companies (excluded by frontend)
    and is also rejected by POST /interviews (404, 0 Gemini calls). Once chunks exist,
    both /companies (chunk_count > 0) and POST /interviews accept it consistently.
    """
    _, student_headers = created_user_factory(role="student", name="Consistency Student")
    _, admin_headers = created_user_factory(role="admin", name="Consistency Admin")

    calls = {"count": 0}
    _mock_interview_llm(monkeypatch, calls_counter=calls)

    zero_chunk_name = f"ZeroChunkCo_{uuid.uuid4().hex[:6]}"
    with_chunk_name = f"ChunkReadyCo_{uuid.uuid4().hex[:6]}"

    zero_co = Company(
        id=uuid.uuid4(),
        name=zero_chunk_name,
        slug=zero_chunk_name.lower(),
        industry="Software",
    )
    zero_doc = Document(
        id=uuid.uuid4(),
        owner_id=None,
        company_id=zero_co.id,
        scope="company_kb",
        title=f"{zero_chunk_name} Empty Brochure",
        original_filename="empty.pdf",
        stored_filename=f"{uuid.uuid4().hex}.pdf",
        mime_type="application/pdf",
        file_size_bytes=512,
        sha256_hash=hashlib.sha256(b"empty").hexdigest(),
        page_count=1,
        ocr_used=False,
        extracted_text="",
        processing_status="indexed",  # indexed flag set, yet 0 chunks!
    )

    chunk_text = f"{with_chunk_name} hires backend engineers proficient in Python and PostgreSQL."
    ready_co = Company(
        id=uuid.uuid4(),
        name=with_chunk_name,
        slug=with_chunk_name.lower(),
        industry="Software",
    )
    ready_doc = Document(
        id=uuid.uuid4(),
        owner_id=None,
        company_id=ready_co.id,
        scope="company_kb",
        title=f"{with_chunk_name} Brochure",
        original_filename="ready.pdf",
        stored_filename=f"{uuid.uuid4().hex}.pdf",
        mime_type="application/pdf",
        file_size_bytes=1024,
        sha256_hash=hashlib.sha256(chunk_text.encode("utf-8")).hexdigest(),
        page_count=1,
        ocr_used=False,
        extracted_text=chunk_text,
        processing_status="indexed",
    )
    ready_chunk = DocumentChunk(
        id=uuid.uuid4(),
        document_id=ready_doc.id,
        chunk_index=0,
        page_number=1,
        section_title="Hiring",
        content=chunk_text,
        embedding=embed_texts([chunk_text])[0],
        metadata_json={},
    )

    db_session.add_all([zero_co, zero_doc, ready_co, ready_doc, ready_chunk])
    db_session.commit()

    try:
        comp_list = client.get("/companies", headers=student_headers).json()
        by_name = {c["name"]: c for c in comp_list}

        # Matches InterviewPage.jsx filter predicate:
        def _is_frontend_eligible(comp_payload: dict) -> bool:
            has_structured = len(comp_payload.get("recruitment_info") or []) > 0
            has_indexed_chunks = any(
                d.get("processing_status") == "indexed" and (d.get("chunk_count") or 0) > 0
                for d in (comp_payload.get("documents") or [])
            )
            return has_structured or has_indexed_chunks

        assert _is_frontend_eligible(by_name[zero_chunk_name]) is False
        assert _is_frontend_eligible(by_name[with_chunk_name]) is True

        # Backend agrees: 0-chunk company rejected (404, 0 LLM), chunk-backed company accepted (201)
        rejected = client.post(
            "/interviews",
            headers=student_headers,
            json={"category": "technical", "company_name": zero_chunk_name, "total_questions": 1},
        )
        assert rejected.status_code == 404
        assert calls["count"] == 0

        accepted = client.post(
            "/interviews",
            headers=student_headers,
            json={"category": "technical", "company_name": with_chunk_name, "total_questions": 1},
        )
        assert accepted.status_code == 201
        assert accepted.json()["company_name"] == with_chunk_name
        assert calls["count"] == 1
    finally:
        client.delete(f"/companies/{zero_co.id}", headers=admin_headers)
        client.delete(f"/companies/{ready_co.id}", headers=admin_headers)
