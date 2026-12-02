"""Focused tests for B3: unified chat routing, dual context, required-doc priority, interview action, and history."""

import uuid
import pymupdf

from app.agents.intent_router import route_intent
from app.core.config import get_settings
from app.db.models import Resume
from app.services import llm_service
from app.services.storage_service import delete_stored_file


def _pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    return doc.tobytes()


def test_required_documents_priority_and_dual_context_routing(
    client, db_session, created_user_factory, monkeypatch
):
    """
    Scenario 1 & 2:
    - Company-specific 'required documents' queries route to company_prep (not pdf_document),
      even when a student document is selected.
    - When BOTH active_company_id and active_document_id are selected, ambiguous follow-ups
      forward both active context labels + history to Gemini classifier and preserve context on fallback.
    """
    student, student_headers = created_user_factory(role="student", name="DualCtx Student")
    _, admin_headers = created_user_factory(role="admin", name="DualCtx Admin")

    co_name = f"DocPriorityCorp_{uuid.uuid4().hex[:6]}"
    company_id = client.post("/companies", headers=admin_headers, json={"name": co_name}).json()["id"]
    doc_id = None
    try:
        client.post(
            f"/companies/{company_id}/recruitment-info",
            headers=admin_headers,
            json={
                "job_role": "Software Engineer",
                "package_lpa": "13 LPA",
                "min_cgpa": 7.0,
                "notes": "Bring college ID card and updated transcripts.",
            },
        )
        up = client.post(
            "/documents/upload",
            headers=student_headers,
            data={"title": "Campus Circular 2026"},
            files={
                "file": (
                    "circular.pdf",
                    _pdf_bytes("Placement Notice: Carry passport photo and PAN card for registration."),
                    "application/pdf",
                )
            },
        )
        assert up.status_code == 201
        doc_id = up.json()["document"]["id"]

        # 2a. Explicit company + 'required documents' with active document ALSO selected -> company_prep
        d_company = route_intent(
            db=db_session,
            user_id=student.id,
            message=f"What are the required documents for {co_name}?",
            active_company_id=None,
            active_document_id=doc_id,
        )
        assert d_company.intent == "company_prep"
        assert d_company.matched_company_id == company_id

        # 2b. Unlisted company + 'required documents' -> company_prep (so A1 guard runs), not pdf_document
        d_unlisted = route_intent(
            db=db_session,
            user_id=student.id,
            message="What are the required documents for Google?",
            active_company_id=None,
            active_document_id=None,
        )
        assert d_unlisted.intent == "company_prep"

        # 2c. Only active_company_id selected + 'required documents' -> company_prep
        d_ctx_comp = route_intent(
            db=db_session,
            user_id=student.id,
            message="What are the required documents?",
            active_company_id=company_id,
            active_document_id=None,
        )
        assert d_ctx_comp.intent == "company_prep"
        assert d_ctx_comp.matched_company_id == company_id

        # 2d. Explicit personal PDF phrase -> pdf_document even when active_company_id is selected
        d_explicit_doc = route_intent(
            db=db_session,
            user_id=student.id,
            message="What are the required documents in this pdf?",
            active_company_id=company_id,
            active_document_id=doc_id,
        )
        assert d_explicit_doc.intent == "pdf_document"

        # 1a. Both active_company_id AND active_document_id selected: ambiguous follow-up sends both to Gemini
        svc = llm_service.get_llm_service()
        classifier_prompts: list[str] = []

        def fake_generate_json(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
            classifier_prompts.append(prompt)
            return (
                {"intent": "company_prep", "reason": "Matches active company follow-up"},
                llm_service.LLMResponse(
                    text="{}", model="gemini-2.5-flash", prompt_tokens=30, completion_tokens=15, total_tokens=45, latency_ms=5
                ),
            )

        monkeypatch.setattr(svc, "generate_json", fake_generate_json)

        d_dual = route_intent(
            db=db_session,
            user_id=student.id,
            message="What is the deadline?",
            active_company_id=company_id,
            active_document_id=doc_id,
            history=[{"role": "user", "content": f"Tell me about {co_name}", "agent_used": None}],
        )
        assert d_dual.intent == "company_prep"
        assert d_dual.matched_company_id == company_id
        assert co_name in classifier_prompts[0]
        assert "Campus Circular 2026" in classifier_prompts[0]

        # 1b. Gemini unavailable while BOTH contexts are selected -> preserves recent agent context
        def raise_unavailable(**kwargs):
            raise llm_service.LLMUnavailableError("offline")

        monkeypatch.setattr(svc, "generate_json", raise_unavailable)

        d_dual_fallback = route_intent(
            db=db_session,
            user_id=student.id,
            message="Tell me more about it",
            active_company_id=company_id,
            active_document_id=doc_id,
            history=[{"role": "assistant", "content": "Details...", "agent_used": "company_prep"}],
        )
        assert d_dual_fallback.intent == "company_prep"
        assert d_dual_fallback.matched_company_id == company_id
    finally:
        if doc_id:
            client.delete(f"/documents/{doc_id}", headers=student_headers)
        client.delete(f"/companies/{company_id}", headers=admin_headers)


def test_interview_report_action_path_and_company_context(
    client, created_user_factory, monkeypatch
):
    """
    Scenario 3:
    - Interview report chat bridge returns action={'type': 'open_interview', 'path': '/interviews', ...}
      with company_name preserved so ChatPage renders 'Open Voice Interview Studio ->'.
    - Selecting an active company in chat forwards company_name when launching an interview.
    """
    _, student_headers = created_user_factory(role="student", name="Interview Bridge Student")
    _, admin_headers = created_user_factory(role="admin", name="Interview Bridge Admin")

    co_name = f"BridgeCorp_{uuid.uuid4().hex[:6]}"
    company_id = client.post("/companies", headers=admin_headers, json={"name": co_name}).json()["id"]
    try:
        client.post(
            f"/companies/{company_id}/recruitment-info",
            headers=admin_headers,
            json={"job_role": "SDE", "package_lpa": "15 LPA", "min_cgpa": 7.5},
        )

        svc = llm_service.get_llm_service()

        def fake_generate_json(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
            if operation == "generate_questions":
                data = {"questions": [{"question_text": "Explain HTTP/2.", "focus_area": "Net", "difficulty": "medium"}]}
            elif operation == "evaluate_answer":
                data = {
                    "relevance_score": 8.0,
                    "technical_score": 8.0,
                    "clarity_score": 8.0,
                    "completeness_score": 8.0,
                    "communication_score": 8.0,
                    "overall_score": 8.0,
                    "feedback_text": "Good.",
                    "strengths": ["Clear"],
                    "improvements": ["More detail"],
                }
            else:
                data = {
                    "overall_summary": "Solid performance.",
                    "strengths": ["Clear"],
                    "areas_for_improvement": ["Examples"],
                    "recommendations": ["Practice"],
                }
            return data, llm_service.LLMResponse(
                text="{}", model="gemini-2.5-flash", prompt_tokens=20, completion_tokens=20, total_tokens=40, latency_ms=5
            )

        monkeypatch.setattr(svc, "generate_json", fake_generate_json)

        sess_resp = client.post(
            "/interviews",
            headers=student_headers,
            json={"category": "technical", "company_name": co_name, "topic": "Networking", "total_questions": 1},
        )
        assert sess_resp.status_code == 201
        sess = sess_resp.json()
        q_id = sess["questions"][0]["id"]

        ans = client.post(
            f"/interviews/{sess['id']}/answer-text",
            headers=student_headers,
            json={"question_id": q_id, "transcript": "HTTP/2 multiplexes streams over one TCP connection."},
        )
        assert ans.status_code == 200
        assert ans.json()["session_status"] == "completed"

        conv_id = client.post("/conversations", headers=student_headers, json={}).json()["id"]

        # Ask for interview report in chat -> must supply path='/interviews' and company_name
        rep_msg = client.post(
            f"/conversations/{conv_id}/messages",
            headers=student_headers,
            json={"content": "Show my latest interview report"},
        )
        assert rep_msg.status_code == 200
        assistant = rep_msg.json()["assistant_message"]
        action = assistant["metadata_json"]["action"]
        assert action["type"] == "open_interview"
        assert action["path"] == "/interviews"
        assert action["session_id"] == sess["id"]
        assert action["company_name"] == co_name
        assert co_name in assistant["content"]

        # Launch interview while active_company_id is selected in chat -> picks up active company
        launch_msg = client.post(
            f"/conversations/{conv_id}/messages",
            headers=student_headers,
            json={"content": "Start a voice mock interview", "active_company_id": company_id},
        )
        assert launch_msg.status_code == 200
        launch_action = launch_msg.json()["assistant_message"]["metadata_json"]["action"]
        assert launch_action["path"] == "/interviews"
        assert launch_action["company_name"] == co_name
        assert co_name in launch_msg.json()["assistant_message"]["content"]
    finally:
        client.delete(f"/companies/{company_id}", headers=admin_headers)


def test_conversation_history_passed_to_specialist_agents(
    client, db_session, created_user_factory, monkeypatch
):
    """
    Scenario 4:
    - Company follow-up without repeating the company name resolves the prior KB company
      from conversation history deterministically.
    - Document and resume follow-ups pass recent conversation history into Gemini prompts.
    """
    _, student_headers = created_user_factory(role="student", name="History Student")
    _, admin_headers = created_user_factory(role="admin", name="History Admin")

    co_name = f"HistCorp_{uuid.uuid4().hex[:6]}"
    company_id = client.post("/companies", headers=admin_headers, json={"name": co_name}).json()["id"]
    doc_id = None
    resume_fname = None
    try:
        client.post(
            f"/companies/{company_id}/recruitment-info",
            headers=admin_headers,
            json={
                "job_role": "Platform Engineer",
                "package_lpa": "17 LPA",
                "min_cgpa": 8.0,
                "selection_rounds": ["OA", "Systems", "HR"],
            },
        )

        # Document & resume setup
        up_doc = client.post(
            "/documents/upload",
            headers=student_headers,
            data={"title": "Offer Policy"},
            files={
                "file": (
                    "offer.pdf",
                    _pdf_bytes("Bond period is 12 months. Training starts July 1 in Bengaluru."),
                    "application/pdf",
                )
            },
        )
        doc_id = up_doc.json()["document"]["id"]

        up_res = client.post(
            "/resumes/upload",
            headers=student_headers,
            files={
                "file": (
                    "hist_resume.pdf",
                    _pdf_bytes("Sam\nSkills\nPython, FastAPI\nProjects\n1. CampusMind AI\n2. LogStream"),
                    "application/pdf",
                )
            },
        )
        resume_fname = db_session.get(Resume, uuid.UUID(up_res.json()["id"])).stored_filename

        # Turn 1 + Turn 2 Company follow-up WITHOUT active_company_id
        conv_comp = client.post("/conversations", headers=student_headers, json={}).json()["id"]
        t1 = client.post(
            f"/conversations/{conv_comp}/messages",
            headers=student_headers,
            json={"content": f"What is the eligibility criteria for {co_name}?"},
        )
        assert t1.status_code == 200
        assert "17 LPA" in t1.json()["assistant_message"]["content"]

        # Follow-up mentions neither company name nor dropdown company_id -> resolves HistCorp from history
        t2 = client.post(
            f"/conversations/{conv_comp}/messages",
            headers=student_headers,
            json={"content": "What are its selection rounds and package?"},
        )
        assert t2.status_code == 200
        assert t2.json()["assistant_message"]["agent_used"] == "company_prep"
        assert "17 LPA" in t2.json()["assistant_message"]["content"]
        assert "Systems" in t2.json()["assistant_message"]["content"]

        # Document & Resume follow-ups inspect Gemini prompts to confirm history is passed
        svc = llm_service.get_llm_service()
        captured_prompts: list[tuple[str, str]] = []

        def fake_generate_text(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
            captured_prompts.append((operation, prompt))
            return llm_service.LLMResponse(
                text="Training starts July 1 in Bengaluru [Excerpt 1].",
                model="gemini-2.5-flash",
                prompt_tokens=40,
                completion_tokens=20,
                total_tokens=60,
                latency_ms=5,
            )

        monkeypatch.setattr(svc, "generate_text", fake_generate_text)

        conv_doc = client.post(
            "/conversations",
            headers=student_headers,
            json={"active_document_id": doc_id},
        ).json()["id"]
        client.post(
            f"/conversations/{conv_doc}/messages",
            headers=student_headers,
            json={"content": "What is the bond duration in this document?"},
        )
        client.post(
            f"/conversations/{conv_doc}/messages",
            headers=student_headers,
            json={"content": "When and where does training start after that?"},
        )
        doc_prompts = [p for op, p in captured_prompts if op == "document_qa"]
        assert len(doc_prompts) == 2
        assert "What is the bond duration in this document?" in doc_prompts[1]

        conv_res = client.post("/conversations", headers=student_headers, json={}).json()["id"]
        client.post(
            f"/conversations/{conv_res}/messages",
            headers=student_headers,
            json={"content": "Tell me about the projects on my resume"},
        )
        client.post(
            f"/conversations/{conv_res}/messages",
            headers=student_headers,
            json={"content": "Give me two technical questions about the first project on my resume"},
        )
        res_prompts = [p for op, p in captured_prompts if op == "resume_qa"]
        assert len(res_prompts) == 2
        assert "Tell me about the projects on my resume" in res_prompts[1]
    finally:
        if doc_id:
            client.delete(f"/documents/{doc_id}", headers=student_headers)
        if resume_fname:
            delete_stored_file("uploads/resumes", resume_fname, get_settings())
        client.delete(f"/companies/{company_id}", headers=admin_headers)
