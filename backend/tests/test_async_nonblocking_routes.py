"""Focused verification that async routes and WebSocket flow offload blocking work off the event loop."""

import asyncio
import uuid
import pymupdf

from app.api.routes import companies as companies_route
from app.api.routes import documents as documents_route
from app.api.routes import interviews as interviews_route
from app.api.routes import resumes as resumes_route
from app.core.config import get_settings
from app.db.models import Resume
from app.services import llm_service, storage_service
from app.services.voice_service import TranscriptionResult


def _pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    return doc.tobytes()


def _in_running_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def test_async_upload_routes_offload_blocking_work_from_event_loop(
    client, db_session, created_user_factory, monkeypatch
):
    """
    Verify /documents/upload, /resumes/upload, /companies/admin/documents,
    /companies/admin/documents/{id} (PUT), and /companies/{id}/documents execute
    PDF persistence, extraction, embedding, and DB work in worker threads, not
    on the asyncio event loop thread.
    """
    _, student_headers = created_user_factory(role="student", name="Async Student")
    _, admin_headers = created_user_factory(role="admin", name="Async Admin")

    observations: dict[str, list[bool]] = {
        "persist_pdf": [],
        "doc_ingest": [],
        "resume_create": [],
        "company_ingest": [],
        "company_replace": [],
    }

    orig_persist = storage_service._persist_pdf_bytes_sync

    def spy_persist(*args, **kwargs):
        observations["persist_pdf"].append(_in_running_event_loop())
        return orig_persist(*args, **kwargs)

    monkeypatch.setattr(storage_service, "_persist_pdf_bytes_sync", spy_persist)

    orig_doc_ingest = documents_route.ingest_pdf_document

    def spy_doc_ingest(*args, **kwargs):
        observations["doc_ingest"].append(_in_running_event_loop())
        return orig_doc_ingest(*args, **kwargs)

    monkeypatch.setattr(documents_route, "ingest_pdf_document", spy_doc_ingest)

    orig_resume_create = resumes_route.create_resume_record

    def spy_resume_create(*args, **kwargs):
        observations["resume_create"].append(_in_running_event_loop())
        return orig_resume_create(*args, **kwargs)

    monkeypatch.setattr(resumes_route, "create_resume_record", spy_resume_create)

    orig_company_ingest = companies_route.ingest_pdf_document

    def spy_company_ingest(*args, **kwargs):
        observations["company_ingest"].append(_in_running_event_loop())
        return orig_company_ingest(*args, **kwargs)

    monkeypatch.setattr(companies_route, "ingest_pdf_document", spy_company_ingest)

    orig_company_replace = companies_route.replace_pdf_document

    def spy_company_replace(*args, **kwargs):
        observations["company_replace"].append(_in_running_event_loop())
        return orig_company_replace(*args, **kwargs)

    monkeypatch.setattr(companies_route, "replace_pdf_document", spy_company_replace)

    co_name = f"AsyncCorp_{uuid.uuid4().hex[:6]}"
    company_id = client.post("/companies", headers=admin_headers, json={"name": co_name}).json()["id"]
    doc_id = None
    resume_id = None
    try:
        # 1. Student PDF upload
        up_doc = client.post(
            "/documents/upload",
            headers=student_headers,
            data={"title": "Async Student Doc"},
            files={"file": ("student.pdf", _pdf_bytes("Placement guidelines 2026."), "application/pdf")},
        )
        assert up_doc.status_code == 201
        doc_id = up_doc.json()["document"]["id"]

        # 2. Resume upload
        up_res = client.post(
            "/resumes/upload",
            headers=student_headers,
            files={
                "file": (
                    "resume.pdf",
                    _pdf_bytes("Alex\nalex@edu.in\nSkills\nPython, FastAPI, PostgreSQL"),
                    "application/pdf",
                )
            },
        )
        assert up_res.status_code == 201
        resume_id = up_res.json()["id"]

        # 3. Admin company KB document upload
        adm_up = client.post(
            "/companies/admin/documents",
            headers=admin_headers,
            data={"company_id": company_id, "title": "Brochure v1"},
            files={"file": ("v1.pdf", _pdf_bytes(f"{co_name} Hiring Guide v1"), "application/pdf")},
        )
        assert adm_up.status_code == 201
        adm_doc_id = adm_up.json()["id"]

        # 4. Admin company KB document replace (PUT)
        adm_rep = client.put(
            f"/companies/admin/documents/{adm_doc_id}",
            headers=admin_headers,
            data={"title": "Brochure v2"},
            files={"file": ("v2.pdf", _pdf_bytes(f"{co_name} Hiring Guide v2"), "application/pdf")},
        )
        assert adm_rep.status_code == 200

        # 5. Legacy per-company upload route
        co_up = client.post(
            f"/companies/{company_id}/documents",
            headers=admin_headers,
            data={"title": "Brochure v3"},
            files={"file": ("v3.pdf", _pdf_bytes(f"{co_name} Hiring Guide v3"), "application/pdf")},
        )
        assert co_up.status_code == 201

        assert len(observations["persist_pdf"]) == 5
        assert len(observations["doc_ingest"]) == 1
        assert len(observations["resume_create"]) == 1
        assert len(observations["company_ingest"]) == 2
        assert len(observations["company_replace"]) == 1

        for label, loop_flags in observations.items():
            assert all(flag is False for flag in loop_flags), (
                f"Blocking operation '{label}' executed on the asyncio event loop: {loop_flags}"
            )
    finally:
        if doc_id:
            client.delete(f"/documents/{doc_id}", headers=student_headers)
        if resume_id:
            resume_row = db_session.get(Resume, uuid.UUID(resume_id))
            if resume_row is not None:
                storage_service.delete_stored_file("uploads/resumes", resume_row.stored_filename, get_settings())
        client.delete(f"/companies/{company_id}", headers=admin_headers)


def test_interview_audio_http_and_websocket_offload_blocking_work(
    client, created_user_factory, monkeypatch
):
    """
    Verify /interviews/{id}/answer-audio and WebSocket /interviews/ws/{id}
    offload faster-whisper STT and Gemini evaluation/finalization off the event loop,
    while preserving WebSocket status updates and result payloads.
    """
    _, student_headers = created_user_factory(role="student", name="Voice Tester")
    token = student_headers["Authorization"].split(" ", 1)[1]

    svc = llm_service.get_llm_service()

    def fake_generate_json(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
        if operation == "generate_questions":
            data = {
                "questions": [
                    {"question_text": "Explain indexing in PostgreSQL.", "focus_area": "DB", "difficulty": "medium"},
                    {"question_text": "What is REST idempotency?", "focus_area": "API", "difficulty": "easy"},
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
                "feedback_text": "Solid answer.",
                "strengths": ["Clear explanation"],
                "improvements": ["Add concrete example"],
            }
        else:
            data = {
                "overall_summary": "Good session.",
                "strengths": ["Consistent clarity"],
                "areas_for_improvement": ["More edge cases"],
                "recommendations": ["Review query planning"],
            }
        return data, llm_service.LLMResponse(
            text="{}", model="gemini-2.5-flash", prompt_tokens=20, completion_tokens=20, total_tokens=40, latency_ms=5
        )

    monkeypatch.setattr(svc, "generate_json", fake_generate_json)

    stt_loop_flags: list[bool] = []
    eval_loop_flags: list[bool] = []
    finalize_loop_flags: list[bool] = []

    def fake_transcribe(audio_bytes: bytes, suffix: str = ".webm") -> TranscriptionResult:
        stt_loop_flags.append(_in_running_event_loop())
        return TranscriptionResult(
            transcript="PostgreSQL B-tree and HNSW indexes speed up queries.",
            language="en",
            duration_sec=2.4,
        )

    monkeypatch.setattr(interviews_route, "transcribe_audio_bytes", fake_transcribe)

    orig_eval = interviews_route.evaluate_interview_answer

    def spy_eval(*args, **kwargs):
        eval_loop_flags.append(_in_running_event_loop())
        return orig_eval(*args, **kwargs)

    monkeypatch.setattr(interviews_route, "evaluate_interview_answer", spy_eval)

    orig_finalize = interviews_route.finalize_interview_session

    def spy_finalize(*args, **kwargs):
        finalize_loop_flags.append(_in_running_event_loop())
        return orig_finalize(*args, **kwargs)

    monkeypatch.setattr(interviews_route, "finalize_interview_session", spy_finalize)

    sess_resp = client.post(
        "/interviews",
        headers=student_headers,
        json={"category": "technical", "topic": "Backend", "total_questions": 2},
    )
    assert sess_resp.status_code == 201
    sess = sess_resp.json()
    q1_id = sess["questions"][0]["id"]
    q2_id = sess["questions"][1]["id"]

    # 1. HTTP audio submission
    http_audio = client.post(
        f"/interviews/{sess['id']}/answer-audio",
        headers=student_headers,
        data={"question_id": q1_id},
        files={"audio": ("answer.webm", b"fake-webm-bytes", "audio/webm")},
    )
    assert http_audio.status_code == 200
    assert http_audio.json()["input_mode"] == "voice"
    assert http_audio.json()["next_question"]["id"] == q2_id

    # 2. WebSocket text & binary audio flow (new session for clean audio + text testing)
    sess2_resp = client.post(
        "/interviews",
        headers=student_headers,
        json={"category": "technical", "topic": "APIs", "total_questions": 2},
    )
    assert sess2_resp.status_code == 201
    sess2 = sess2_resp.json()
    s2_q1_id = sess2["questions"][0]["id"]
    s2_q2_id = sess2["questions"][1]["id"]

    with client.websocket_connect(f"/interviews/ws/{sess2['id']}?token={token}") as ws:
        # Select question + submit audio frame
        ws.send_json({"type": "select_question", "question_id": s2_q1_id})
        ready_msg = ws.receive_json()
        assert ready_msg == {"type": "ready", "question_id": s2_q1_id}

        ws.send_bytes(b"fake-ws-audio-bytes")
        status1 = ws.receive_json()
        assert status1 == {"type": "status", "stage": "transcribing"}
        status2 = ws.receive_json()
        assert status2["type"] == "status" and status2["stage"] == "evaluating"
        res1 = ws.receive_json()
        assert res1["type"] == "result"
        assert res1["data"]["input_mode"] == "voice"
        assert res1["data"]["session_status"] == "in_progress"

        # Submit final answer via WebSocket text_answer -> triggers finalize_interview_session
        ws.send_json(
            {
                "type": "text_answer",
                "question_id": s2_q2_id,
                "transcript": "PUT and DELETE are idempotent HTTP methods.",
            }
        )
        res2 = ws.receive_json()
        assert res2["type"] == "result"
        assert res2["data"]["input_mode"] == "text"
        assert res2["data"]["session_status"] == "completed"
        assert res2["data"]["final_report"]["overall_score"] == 8.0

    assert len(stt_loop_flags) == 2
    assert len(eval_loop_flags) == 3
    assert len(finalize_loop_flags) == 1
    assert all(flag is False for flag in stt_loop_flags), f"STT ran on event loop: {stt_loop_flags}"
    assert all(flag is False for flag in eval_loop_flags), f"Evaluation ran on event loop: {eval_loop_flags}"
    assert all(flag is False for flag in finalize_loop_flags), (
        f"Finalization ran on event loop: {finalize_loop_flags}"
    )
