"""Focused tests for B2: Company + Resume context integration in LangGraph Coordinator."""

import uuid
import pymupdf

from app.services import llm_service
from app.services.storage_service import delete_stored_file
from app.core.config import get_settings
from app.db.models import Resume


def _pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    return doc.tobytes()


def test_company_resume_eligibility_confirmed_unmet_and_unavailable(
    client, db_session, created_user_factory
):
    """
    Scenario 1: Combined company + resume eligibility queries receive company
    criteria in Resume Agent and clearly separate Confirmed, Unmet, and Unavailable
    items deterministically (0 Gemini calls for structured cutoffs).
    """
    student_eligible, eligible_headers = created_user_factory(role="student", name="Eligible Student")
    student_ineligible, ineligible_headers = created_user_factory(role="student", name="Ineligible Student")
    student_partial, partial_headers = created_user_factory(role="student", name="Partial Resume Student")
    _, admin_headers = created_user_factory(role="admin", name="Admin B2")

    co_name = f"CompareCorp_{uuid.uuid4().hex[:6]}"
    comp = client.post("/companies", headers=admin_headers, json={"name": co_name})
    assert comp.status_code == 201
    company_id = comp.json()["id"]

    uploaded_resume_files: list[str] = []
    try:
        role_resp = client.post(
            f"/companies/{company_id}/recruitment-info",
            headers=admin_headers,
            json={
                "job_role": "Backend Engineer",
                "package_lpa": "14 LPA",
                "min_cgpa": 7.5,
                "allowed_branches": ["CSE", "IT"],
                "selection_rounds": ["OA", "Technical", "HR"],
            },
        )
        assert role_resp.status_code == 201

        # 1a. Eligible student (CGPA 8.6 >= 7.5, CSE in [CSE, IT])
        r1_up = client.post(
            "/resumes/upload",
            headers=eligible_headers,
            files={
                "file": (
                    "eligible_resume.pdf",
                    _pdf_bytes(
                        "Student A\nEducation\nB.Tech CSE, CGPA: 8.6\nSkills\nPython, FastAPI, PostgreSQL"
                    ),
                    "application/pdf",
                )
            },
        )
        assert r1_up.status_code == 201
        uploaded_resume_files.append(
            db_session.get(Resume, uuid.UUID(r1_up.json()["id"])).stored_filename
        )

        conv1 = client.post("/conversations", headers=eligible_headers, json={}).json()["id"]
        q1 = client.post(
            f"/conversations/{conv1}/messages",
            headers=eligible_headers,
            json={"content": f"Am I eligible for {co_name} based on my resume?"},
        )
        assert q1.status_code == 200
        m1 = q1.json()["assistant_message"]
        assert m1["agent_used"] == "company_prep + resume_prep"
        assert m1["used_llm"] is False
        assert "Confirmed Eligibility" in m1["content"]
        assert "CGPA Met" in m1["content"]
        assert "Branch Eligible" in m1["content"]
        assert "8.6" in m1["content"]

        # 1b. Ineligible student (CGPA 6.5 < 7.5, MECH outside [CSE, IT])
        r2_up = client.post(
            "/resumes/upload",
            headers=ineligible_headers,
            files={
                "file": (
                    "ineligible_resume.pdf",
                    _pdf_bytes(
                        "Student B\nEducation\nB.Tech Mechanical Engineering, CGPA: 6.5\nSkills\nAutoCAD, Python"
                    ),
                    "application/pdf",
                )
            },
        )
        assert r2_up.status_code == 201
        uploaded_resume_files.append(
            db_session.get(Resume, uuid.UUID(r2_up.json()["id"])).stored_filename
        )

        conv2 = client.post("/conversations", headers=ineligible_headers, json={}).json()["id"]
        q2 = client.post(
            f"/conversations/{conv2}/messages",
            headers=ineligible_headers,
            json={"content": f"Am I eligible for {co_name} based on my resume?"},
        )
        assert q2.status_code == 200
        m2 = q2.json()["assistant_message"]
        assert m2["agent_used"] == "company_prep + resume_prep"
        assert m2["used_llm"] is False
        assert "Unmet Criteria" in m2["content"]
        assert "CGPA Below Cutoff" in m2["content"]
        assert "Branch Mismatch" in m2["content"]

        # 1c. Partial resume (missing CGPA and branch) -> clearly flagged as Information Unavailable
        r3_up = client.post(
            "/resumes/upload",
            headers=partial_headers,
            files={
                "file": (
                    "partial_resume.pdf",
                    _pdf_bytes("Student C\nSkills\nPython, React, SQL\nProjects\nPortfolio Website"),
                    "application/pdf",
                )
            },
        )
        assert r3_up.status_code == 201
        uploaded_resume_files.append(
            db_session.get(Resume, uuid.UUID(r3_up.json()["id"])).stored_filename
        )

        conv3 = client.post("/conversations", headers=partial_headers, json={}).json()["id"]
        q3 = client.post(
            f"/conversations/{conv3}/messages",
            headers=partial_headers,
            json={"content": f"Check my resume eligibility for {co_name}"},
        )
        assert q3.status_code == 200
        m3 = q3.json()["assistant_message"]
        assert "Information Unavailable" in m3["content"]
        assert "CGPA was not found" in m3["content"]
        assert "branch was not detected" in m3["content"]
    finally:
        settings = get_settings()
        for fname in uploaded_resume_files:
            delete_stored_file("uploads/resumes", fname, settings)
        client.delete(f"/companies/{company_id}", headers=admin_headers)


def test_company_resume_with_brochure_rag_passes_company_context_to_resume_llm(
    client, db_session, created_user_factory, monkeypatch
):
    """
    When a company has an indexed PDF brochure and the student asks a tailored
    company+resume question, Resume Agent receives the retrieved company context.
    """
    _, student_headers = created_user_factory(role="student", name="RAG Resume Student")
    _, admin_headers = created_user_factory(role="admin", name="Admin RAG B2")

    co_name = f"BrochureCo_{uuid.uuid4().hex[:6]}"
    comp = client.post("/companies", headers=admin_headers, json={"name": co_name})
    assert comp.status_code == 201
    company_id = comp.json()["id"]

    resume_fname = None
    try:
        brochure = _pdf_bytes(
            f"Campus Recruitment of `{co_name}` is scheduled.\n"
            "Requirements: Strong Go, Kubernetes, and PostgreSQL skills. Minimum CGPA 7.5."
        )
        up_doc = client.post(
            "/companies/admin/documents",
            headers=admin_headers,
            data={"company_id": company_id, "title": f"{co_name} Brochure"},
            files={"file": ("brochure.pdf", brochure, "application/pdf")},
        )
        assert up_doc.status_code == 201

        up_res = client.post(
            "/resumes/upload",
            headers=student_headers,
            files={
                "file": (
                    "rag_resume.pdf",
                    _pdf_bytes("Riya\nB.Tech CSE, CGPA: 8.2\nSkills\nPython, FastAPI, PostgreSQL"),
                    "application/pdf",
                )
            },
        )
        assert up_res.status_code == 201
        resume_fname = db_session.get(Resume, uuid.UUID(up_res.json()["id"])).stored_filename

        svc = llm_service.get_llm_service()
        captured_ops: list[tuple[str, str]] = []

        def fake_generate_text(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
            captured_ops.append((operation, prompt))
            if operation == "resume_company_comparison":
                text = (
                    "#### Confirmed Eligibility\n- CGPA 8.2 meets 7.5 cutoff and PostgreSQL matches.\n\n"
                    "#### Unmet Criteria\n- Kubernetes and Go are not listed in your resume.\n\n"
                    "#### Information Unavailable\n- Branch cutoff not specified in brochure."
                )
            else:
                text = f"{co_name} requires Go, Kubernetes, PostgreSQL, and 7.5 CGPA [Source 1]."
            return llm_service.LLMResponse(
                text=text, model="gemini-2.5-flash", prompt_tokens=50, completion_tokens=30, total_tokens=80, latency_ms=5
            )

        monkeypatch.setattr(svc, "generate_text", fake_generate_text)

        conv_id = client.post("/conversations", headers=student_headers, json={}).json()["id"]
        resp = client.post(
            f"/conversations/{conv_id}/messages",
            headers=student_headers,
            json={"content": f"How well does my resume match {co_name} skills and eligibility?"},
        )
        assert resp.status_code == 200
        msg = resp.json()["assistant_message"]
        assert msg["agent_used"] == "company_prep + resume_prep"
        assert msg["used_llm"] is True
        assert any(op == "resume_company_comparison" for op, _ in captured_ops)

        comp_prompt = next(p for op, p in captured_ops if op == "resume_company_comparison")
        assert co_name in comp_prompt
        assert "Kubernetes" in comp_prompt
        assert "PostgreSQL" in comp_prompt
        assert len(msg["citations_json"]) >= 2  # includes both company brochure citation and resume citation
    finally:
        if resume_fname:
            delete_stored_file("uploads/resumes", resume_fname, get_settings())
        client.delete(f"/companies/{company_id}", headers=admin_headers)


def test_company_resume_missing_company_criteria_and_missing_resume(
    client, db_session, created_user_factory
):
    """
    Scenario 2 & 3:
    - Missing company criteria in KB -> Reports company requirements unavailable without fabrication.
    - Missing active resume -> Reports resume unavailable and prompts upload while showing company criteria.
    """
    _, student_with_resume = created_user_factory(role="student", name="Has Resume")
    _, student_no_resume = created_user_factory(role="student", name="No Resume")
    _, admin_headers = created_user_factory(role="admin", name="Admin Missing Tests")

    empty_co_name = f"EmptyCriteriaCo_{uuid.uuid4().hex[:6]}"
    empty_co_id = client.post("/companies", headers=admin_headers, json={"name": empty_co_name}).json()["id"]

    full_co_name = f"FullCriteriaCo_{uuid.uuid4().hex[:6]}"
    full_co_id = client.post("/companies", headers=admin_headers, json={"name": full_co_name}).json()["id"]

    resume_fname = None
    try:
        client.post(
            f"/companies/{full_co_id}/recruitment-info",
            headers=admin_headers,
            json={
                "job_role": "SDE",
                "package_lpa": "12 LPA",
                "min_cgpa": 7.5,
                "allowed_branches": ["CSE"],
            },
        )

        # Scenario 2: Student has resume, company has no criteria/PDFs in KB
        up_res = client.post(
            "/resumes/upload",
            headers=student_with_resume,
            files={
                "file": (
                    "student_ok.pdf",
                    _pdf_bytes("Kabir\nB.Tech CSE, CGPA: 8.5\nSkills\nPython, SQL"),
                    "application/pdf",
                )
            },
        )
        assert up_res.status_code == 201
        resume_fname = db_session.get(Resume, uuid.UUID(up_res.json()["id"])).stored_filename

        conv_missing_criteria = client.post(
            "/conversations", headers=student_with_resume, json={}
        ).json()["id"]
        resp_empty = client.post(
            f"/conversations/{conv_missing_criteria}/messages",
            headers=student_with_resume,
            json={"content": f"Am I eligible for {empty_co_name} based on my resume?"},
        )
        assert resp_empty.status_code == 200
        body_empty = resp_empty.json()["assistant_message"]
        assert body_empty["agent_used"] == "company_prep + resume_prep"
        assert body_empty["used_llm"] is False
        assert "Information Unavailable" in body_empty["content"]
        assert "no structured recruitment" in body_empty["content"].lower()

        # Also unlisted company + resume
        resp_unlisted = client.post(
            f"/conversations/{conv_missing_criteria}/messages",
            headers=student_with_resume,
            json={"content": "Am I eligible for UnlistedGiantXYZ based on my resume?"},
        )
        assert resp_unlisted.status_code == 200
        body_unlisted = resp_unlisted.json()["assistant_message"]
        assert body_unlisted["used_llm"] is False
        assert "Information Unavailable" in body_unlisted["content"]
        assert "Unlistedgiantxyz" in body_unlisted["content"] or "UnlistedGiantXYZ" in body_unlisted["content"]

        # Scenario 3: Company has criteria, student has NO active resume
        conv_no_resume = client.post(
            "/conversations", headers=student_no_resume, json={}
        ).json()["id"]
        resp_no_res = client.post(
            f"/conversations/{conv_no_resume}/messages",
            headers=student_no_resume,
            json={"content": f"Am I eligible for {full_co_name} based on my resume?"},
        )
        assert resp_no_res.status_code == 200
        body_no_res = resp_no_res.json()["assistant_message"]
        assert body_no_res["agent_used"] == "company_prep + resume_prep"
        assert body_no_res["used_llm"] is False
        assert "12 LPA" in body_no_res["content"]
        assert "active resume" in body_no_res["content"].lower()
        assert "Information Unavailable" in body_no_res["content"]
    finally:
        if resume_fname:
            delete_stored_file("uploads/resumes", resume_fname, get_settings())
        client.delete(f"/companies/{empty_co_id}", headers=admin_headers)
        client.delete(f"/companies/{full_co_id}", headers=admin_headers)


def test_standalone_company_and_resume_flows_preserved(
    client, db_session, created_user_factory
):
    """Scenario 4: Standalone company_prep and resume_prep flows remain unaffected."""
    _, student_headers = created_user_factory(role="student", name="Standalone Student")
    _, admin_headers = created_user_factory(role="admin", name="Standalone Admin")

    co_name = f"SoloCorp_{uuid.uuid4().hex[:6]}"
    company_id = client.post("/companies", headers=admin_headers, json={"name": co_name}).json()["id"]
    resume_fname = None
    try:
        client.post(
            f"/companies/{company_id}/recruitment-info",
            headers=admin_headers,
            json={"job_role": "Analyst", "package_lpa": "10 LPA", "min_cgpa": 7.0},
        )
        up_res = client.post(
            "/resumes/upload",
            headers=student_headers,
            files={
                "file": (
                    "solo_resume.pdf",
                    _pdf_bytes("Solo\nSkills\nPython, Docker, SQL"),
                    "application/pdf",
                )
            },
        )
        resume_fname = db_session.get(Resume, uuid.UUID(up_res.json()["id"])).stored_filename

        conv_id = client.post("/conversations", headers=student_headers, json={}).json()["id"]

        solo_comp = client.post(
            f"/conversations/{conv_id}/messages",
            headers=student_headers,
            json={"content": f"What is the package for {co_name}?"},
        )
        assert solo_comp.status_code == 200
        assert solo_comp.json()["assistant_message"]["agent_used"] == "company_prep"
        assert "10 LPA" in solo_comp.json()["assistant_message"]["content"]

        solo_res = client.post(
            f"/conversations/{conv_id}/messages",
            headers=student_headers,
            json={"content": "What skills are on my resume?"},
        )
        assert solo_res.status_code == 200
        assert solo_res.json()["assistant_message"]["agent_used"] == "resume_prep"
        assert "Python" in solo_res.json()["assistant_message"]["content"]
    finally:
        if resume_fname:
            delete_stored_file("uploads/resumes", resume_fname, get_settings())
        client.delete(f"/companies/{company_id}", headers=admin_headers)
