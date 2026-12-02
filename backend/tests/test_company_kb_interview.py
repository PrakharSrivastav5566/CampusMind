"""Tests for company name identification, alias matching, and KB-verified mock interviews."""

import uuid
import pymupdf

from app.services import llm_service
from app.utils.company_matching import extract_company_name_from_pdf_text, match_company_in_text


def _pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    return doc.tobytes()


def test_extract_company_name_and_alias_matching(db_session):
    sample_text = (
        "GLA University Mail - Register Yourself (Campus Recruitment @ Capgemini Consulting India (P) Ltd. )\n"
        "Dear Student, Campus Recruitment of `Capgemini Consulting India (P) Ltd.` is scheduled on 10.10.2026."
    )
    assert extract_company_name_from_pdf_text(sample_text) == "Capgemini Consulting India (P) Ltd"

    class _DummyCo:
        def __init__(self, name: str, slug: str):
            self.name = name
            self.slug = slug

    cos = [
        _DummyCo("Capgemini Consulting India (P) Ltd", "capgemini-consulting-india-p-ltd"),
        _DummyCo("Gemini Solution Pvt. Ltd", "gemini-solution-pvt-ltd"),
    ]
    assert match_company_in_text(cos, "Tell me about Capgemini placement") is cos[0]
    # "Gemini Flash" must not falsely match Gemini Solution Pvt. Ltd.
    assert match_company_in_text(cos, "Does Gemini Flash handle this?") is None
    assert match_company_in_text(cos, "Prep for Gemini Solutions interview") is cos[1]


def test_interview_requires_kb_company_or_offers_general_fallback(client, created_user_factory, monkeypatch):
    _, student_headers = created_user_factory(role="student", name="Interview Tester")
    _, admin_headers = created_user_factory(role="admin", name="Admin Tester")

    # 1. Unavailable company -> 404 without calling Gemini (0 LLM)
    called_llm = {"count": 0}
    svc = llm_service.get_llm_service()
    orig_json = svc.generate_json

    def spy_generate_json(**kwargs):
        called_llm["count"] += 1
        return orig_json(**kwargs)

    monkeypatch.setattr(svc, "generate_json", spy_generate_json)

    missing_resp = client.post(
        "/interviews",
        headers=student_headers,
        json={"category": "technical", "company_name": "NonExistentCorpXYZ", "total_questions": 2},
    )
    assert missing_resp.status_code == 404
    assert "not currently available in the CampusMind company knowledge base" in missing_resp.json()["detail"]
    assert called_llm["count"] == 0

    # Chat bridge also refuses unlisted company cleanly without calling Gemini
    conv_id = client.post("/conversations", headers=student_headers, json={}).json()["id"]
    chat_missing = client.post(
        f"/conversations/{conv_id}/messages",
        headers=student_headers,
        json={"content": "Start a mock interview for NonExistentCorpXYZ"},
    )
    assert chat_missing.status_code == 200
    assert chat_missing.json()["assistant_message"]["used_llm"] is False
    assert "not currently in the CampusMind company knowledge base" in chat_missing.json()["assistant_message"]["content"]

    # 2. Available KB company + student resume -> verifies KB & injects retrieved PDF chunks
    co_name = f"NovaSoft_{uuid.uuid4().hex[:6]} Technologies Pvt Ltd"
    co = client.post("/companies", headers=admin_headers, json={"name": co_name}).json()
    try:
        pdf = _pdf_bytes(
            f"Campus Recruitment of `{co_name}` is scheduled.\n"
            "Hiring for Distributed Go & Rust Backend Engineers. Minimum CGPA 7.0."
        )
        up = client.post(
            "/companies/admin/documents",
            headers=admin_headers,
            data={"company_id": co["id"], "title": f"{co_name} Brochure"},
            files={"file": ("novasoft.pdf", pdf, "application/pdf")},
        )
        assert up.status_code == 201

        resume_pdf = _pdf_bytes("Student Name\nSkills\nPython, Go, PostgreSQL\nProjects\nDistributed Cache")
        res_up = client.post(
            "/resumes/upload",
            headers=student_headers,
            files={"file": ("student_resume.pdf", resume_pdf, "application/pdf")},
        )
        assert res_up.status_code == 201

        captured_prompts: list[str] = []

        def fake_generate_json(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
            captured_prompts.append(prompt)
            return (
                {
                    "questions": [
                        {
                            "question_text": "How would you design a distributed cache in Go for NovaSoft?",
                            "focus_area": "Distributed Systems",
                            "difficulty": "medium",
                        }
                    ]
                },
                llm_service.LLMResponse(
                    text="{}", model="gemini-2.5-flash", prompt_tokens=30, completion_tokens=20, total_tokens=50, latency_ms=5
                ),
            )

        monkeypatch.setattr(svc, "generate_json", fake_generate_json)

        ok_resp = client.post(
            "/interviews",
            headers=student_headers,
            json={"category": "resume", "company_name": co_name.split()[0], "total_questions": 1},
        )
        assert ok_resp.status_code == 201
        assert ok_resp.json()["company_name"] == co_name
        assert len(captured_prompts) == 1
        assert "Distributed Go & Rust Backend Engineers" in captured_prompts[0]
        assert "Distributed Cache" in captured_prompts[0]
    finally:
        client.delete(f"/companies/{co['id']}", headers=admin_headers)
