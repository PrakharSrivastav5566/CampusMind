"""End-to-end tests for LangGraph Coordinator and all 4 specialist agent workflows."""

import uuid
import pymupdf

from app.services import llm_service


def _pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    return doc.tobytes()


def test_coordinator_deterministic_and_company_workflows(client, created_user_factory):
    _, student_headers = created_user_factory(role="student", name="Rohan Verma")
    _, admin_headers = created_user_factory(role="admin", name="Placement Admin")

    co_name = f"AcmeTech_{uuid.uuid4().hex[:6]}"
    c_resp = client.post(
        "/companies",
        headers=admin_headers,
        json={"name": co_name, "industry": "Cloud Software", "description": "Cloud engineering drives."},
    )
    assert c_resp.status_code == 201
    company_id = c_resp.json()["id"]

    try:
        role_resp = client.post(
            f"/companies/{company_id}/recruitment-info",
            headers=admin_headers,
            json={
                "job_role": "Software Engineer",
                "package_lpa": "14 LPA",
                "min_cgpa": 7.5,
                "allowed_branches": ["CSE", "IT"],
                "selection_rounds": ["Online Assessment", "Technical Interview", "HR"],
            },
        )
        assert role_resp.status_code == 201

        conv_id = client.post("/conversations", headers=student_headers, json={}).json()["id"]

        # Greeting (0 LLM)
        r1 = client.post(
            f"/conversations/{conv_id}/messages",
            headers=student_headers,
            json={"content": "Hi"},
        )
        assert r1.status_code == 200
        assert r1.json()["assistant_message"]["used_llm"] is False
        assert r1.json()["assistant_message"]["agent_used"] == "coordinator"

        # Structured Company DB query (0 LLM)
        r2 = client.post(
            f"/conversations/{conv_id}/messages",
            headers=student_headers,
            json={"content": f"What is the package and eligibility criteria for {co_name}?"},
        )
        assert r2.status_code == 200
        msg2 = r2.json()["assistant_message"]
        assert msg2["agent_used"] == "company_prep"
        assert msg2["used_llm"] is False
        assert "14 LPA" in msg2["content"]
    finally:
        client.delete(f"/companies/{company_id}", headers=admin_headers)


def test_resume_document_and_interview_workflows(client, created_user_factory, monkeypatch):
    _, student_headers = created_user_factory(role="student", name="Ananya Roy")

    # Mock only external Gemini HTTP responses so full DB/pgvector/LangGraph/ReportLab stack runs live
    svc = llm_service.get_llm_service()

    def fake_generate_text(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
        return llm_service.LLMResponse(
            text="Based on [Excerpt 1], minimum CGPA is 7.0 and deadline is October 25.",
            model="gemini-2.5-flash",
            prompt_tokens=50,
            completion_tokens=20,
            total_tokens=70,
            latency_ms=10,
        )

    def fake_generate_json(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
        if operation == "analyze_resume":
            data = {
                "overall_assessment": "Strong backend and Python foundation.",
                "score_out_of_10": 8.4,
                "technical_skills": ["Python", "FastAPI", "PostgreSQL"],
                "project_analysis": [
                    {
                        "project_name": "CampusMind",
                        "assessment": "Well-structured multi-agent project.",
                        "suggested_improvements": "Add latency benchmarks.",
                    }
                ],
                "strengths": ["Clear project architecture"],
                "weaknesses": ["No internship section"],
                "missing_information": ["GitHub link"],
                "improvement_recommendations": ["Quantify API throughput"],
                "placement_prep_suggestions": ["Practice SQL joins and system design"],
                "interview_questions": [
                    {"question": "How does pgvector HNSW indexing work?", "category": "Technical", "focus_area": "Databases"}
                ],
            }
        elif operation == "summarize_document":
            data = {
                "executive_summary": "Campus recruitment circular for 2026 graduates.",
                "eligibility_criteria": "7.0 CGPA",
                "important_dates": ["2026-10-25"],
                "package_details": "11 LPA",
                "selection_process": ["Coding Test", "Technical Interview"],
                "required_documents": ["Resume", "College ID"],
                "key_notes": ["Carry government ID"],
            }
        elif operation == "generate_questions":
            data = {
                "questions": [
                    {"question_text": "Explain ACID properties in PostgreSQL.", "focus_area": "DBMS", "difficulty": "medium"}
                ]
            }
        elif operation == "evaluate_answer":
            data = {
                "relevance_score": 8.5,
                "technical_score": 8.0,
                "clarity_score": 8.5,
                "completeness_score": 8.0,
                "communication_score": 8.5,
                "overall_score": 8.3,
                "feedback_text": "Clear explanation of atomicity and durability.",
                "strengths": ["Accurate definitions"],
                "improvements": ["Mention isolation levels"],
            }
        else:
            data = {
                "overall_summary": "Strong interview performance.",
                "strengths": ["Clear technical depth"],
                "areas_for_improvement": ["Give concrete examples"],
                "recommendations": ["Review transaction isolation levels"],
            }
        return data, llm_service.LLMResponse(
            text="{}", model="gemini-2.5-flash", prompt_tokens=40, completion_tokens=40, total_tokens=80, latency_ms=10
        )

    monkeypatch.setattr(svc, "generate_text", fake_generate_text)
    monkeypatch.setattr(svc, "generate_json", fake_generate_json)

    # 1. Resume upload + deterministic skills + cached Gemini analysis
    resume_bytes = _pdf_bytes(
        "Ananya Roy\nananya@college.edu\nSkills\nPython, FastAPI, PostgreSQL, React\nProjects\nCampusMind AI"
    )
    res_up = client.post(
        "/resumes/upload",
        headers=student_headers,
        files={"file": ("ananya_resume.pdf", resume_bytes, "application/pdf")},
    )
    assert res_up.status_code == 201
    resume_id = res_up.json()["id"]
    assert "Python" in res_up.json()["extracted_skills"]

    ana1 = client.post(f"/resumes/{resume_id}/analyze", headers=student_headers)
    assert ana1.status_code == 200
    assert ana1.json()["used_llm"] is True
    ana2 = client.post(f"/resumes/{resume_id}/analyze", headers=student_headers)
    assert ana2.status_code == 200
    assert ana2.json()["used_llm"] is False

    # 2. Student PDF upload + Q&A + ReportLab summary PDF
    doc_bytes = _pdf_bytes(
        "Campus Placement Circular 2026. Minimum CGPA is 7.0. Deadline is October 25. Package is 11 LPA."
    )
    doc_up = client.post(
        "/documents/upload",
        headers=student_headers,
        data={"title": "Placement Circular"},
        files={"file": ("circular.pdf", doc_bytes, "application/pdf")},
    )
    assert doc_up.status_code == 201
    doc_id = doc_up.json()["document"]["id"]

    qa = client.post(
        f"/documents/{doc_id}/ask",
        headers=student_headers,
        json={"question": "What is the minimum CGPA and deadline?"},
    )
    assert qa.status_code == 200
    assert len(qa.json()["citations"]) >= 1

    pdf_summary = client.get(f"/documents/{doc_id}/summary-pdf", headers=student_headers)
    assert pdf_summary.status_code == 200
    assert pdf_summary.content.startswith(b"%PDF-")

    # 3. Mock interview session + text fallback evaluation + ReportLab PDF report
    sess = client.post(
        "/interviews",
        headers=student_headers,
        json={"category": "technical", "topic": "DBMS", "total_questions": 1},
    )
    assert sess.status_code == 201
    sess_data = sess.json()
    q_id = sess_data["questions"][0]["id"]

    ans = client.post(
        f"/interviews/{sess_data['id']}/answer-text",
        headers=student_headers,
        json={"question_id": q_id, "transcript": "ACID stands for Atomicity, Consistency, Isolation, Durability."},
    )
    assert ans.status_code == 200
    assert ans.json()["session_status"] == "completed"
    assert ans.json()["final_report"]["overall_score"] == 8.3

    report_pdf = client.get(f"/interviews/{sess_data['id']}/report-pdf", headers=student_headers)
    assert report_pdf.status_code == 200
    assert report_pdf.content.startswith(b"%PDF-")
