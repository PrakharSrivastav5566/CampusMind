"""Agent 2 — Resume & Preparation Agent (deterministic parsing + cached Groq LLM analysis)."""

import re
from typing import Any
import uuid
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Resume
from app.services.document_processor import InvalidPDFError, extract_pdf_text
from app.services.llm_service import LLMUnavailableError, get_llm_service
from app.services.storage_service import StoredFile
from app.utils.text_parsers import (
    extract_student_academic_profile,
    format_history_context,
    parse_resume_deterministically,
)


def create_resume_record(
    *,
    db: Session,
    user_id: uuid.UUID,
    stored_file: StoredFile,
) -> Resume:
    """Extract PDF text, parse sections/skills deterministically, and set as user's active resume."""
    try:
        extracted = extract_pdf_text(stored_file.absolute_path)
    except InvalidPDFError:
        stored_file.absolute_path.unlink(missing_ok=True)
        raise
    parsed = parse_resume_deterministically(extracted.full_text)

    # Mark previous resumes inactive so latest becomes active context
    db.execute(update(Resume).where(Resume.user_id == user_id).values(is_active=False))

    resume = Resume(
        user_id=user_id,
        original_filename=stored_file.original_filename,
        stored_filename=stored_file.stored_filename,
        file_size_bytes=stored_file.file_size_bytes,
        sha256_hash=stored_file.sha256_hash,
        raw_text=extracted.full_text,
        parsed_sections=parsed,
        extracted_skills=parsed["skills"],
        is_active=True,
    )
    db.add(resume)
    db.commit()
    db.refresh(resume)
    return resume


def analyze_resume_with_llm(
    *,
    db: Session,
    resume: Resume,
    force_refresh: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Generate structured resume assessment and interview questions using Groq LLM (cached per resume)."""
    if resume.analysis_json and not force_refresh:
        return resume.analysis_json, False

    parsed = resume.parsed_sections or {}
    prompt = (
        f"Resume Filename: {resume.original_filename}\n"
        f"Deterministically Detected Skills: {resume.extracted_skills}\n"
        f"Missing Standard Sections: {parsed.get('missing_sections', [])}\n"
        f"Contact Checks: {parsed.get('contact_checks', {})}\n\n"
        f"Resume Full Text (truncated to 9000 chars if longer):\n{resume.raw_text[:9000]}\n\n"
        "Provide a thorough, honest campus placement resume analysis in JSON with keys:\n"
        "- overall_assessment (string)\n"
        "- score_out_of_10 (number)\n"
        "- technical_skills (array of strings)\n"
        "- project_analysis (array of objects: {project_name, assessment, suggested_improvements})\n"
        "- strengths (array of strings)\n"
        "- weaknesses (array of strings)\n"
        "- missing_information (array of strings)\n"
        "- improvement_recommendations (array of strings)\n"
        "- placement_prep_suggestions (array of strings)\n"
        "- interview_questions (array of objects: {question, category, focus_area})"
    )
    system_instruction = (
        "You are CampusMind's Resume & Placement Preparation Agent. Base every observation strictly on the provided "
        "resume text. Never invent projects, grades, or internships not present in the resume."
    )

    llm = get_llm_service()
    analysis, _ = llm.generate_json(
        prompt=prompt,
        system_instruction=system_instruction,
        agent_name="resume_agent",
        operation="analyze_resume",
        db=db,
        user_id=resume.user_id,
        temperature=0.25,
        max_output_tokens=2200,
    )
    resume.analysis_json = analysis
    db.commit()
    db.refresh(resume)
    return analysis, True


def _normalize_branch_tokens(branches: list[str]) -> set[str]:
    """Normalize branch names/codes for reliable deterministic eligibility matching."""
    alias_map = {
        "computer science": "cse",
        "computer science and engineering": "cse",
        "computer science & engineering": "cse",
        "cs": "cse",
        "cse": "cse",
        "information technology": "it",
        "it": "it",
        "ece": "ece",
        "electronics and communication": "ece",
        "electronics & communication": "ece",
        "eee": "eee",
        "electrical and electronics": "eee",
        "mech": "mech",
        "mechanical": "mech",
        "mechanical engineering": "mech",
        "civil": "civil",
        "civil engineering": "civil",
        "aiml": "ai/ml",
        "ai/ml": "ai/ml",
        "ai": "ai/ml",
    }
    normalized: set[str] = set()
    for b in branches:
        low = b.strip().lower()
        if not low:
            continue
        normalized.add(alias_map.get(low, low))
    return normalized


def _compare_resume_with_company(
    *,
    db: Session,
    user_id: uuid.UUID,
    query: str,
    resume: Resume | None,
    company_context: dict[str, Any],
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compare active resume against resolved company requirements, distinguishing confirmed, unmet, and unavailable items."""
    status = company_context.get("status", "missing_company")
    company_name = company_context.get("company_name") or "the requested company"

    if status in ("missing_company", "missing_criteria"):
        resume_note = (
            f"Active resume `{resume.original_filename}` was found "
            f"({len(resume.extracted_skills)} skills detected), "
            if resume is not None
            else "No active resume is uploaded yet, "
        )
        return {
            "answer": (
                f"#### Confirmed Eligibility\n"
                f"- None verified — recruitment requirements for **{company_name}** are unavailable in the knowledge base.\n\n"
                f"#### Unmet Criteria\n"
                f"- Cannot be evaluated without **{company_name}**'s eligibility criteria.\n\n"
                f"#### Information Unavailable\n"
                f"- **{company_name}** has no structured recruitment criteria or indexed placement PDFs in the CampusMind knowledge base.\n"
                f"- {resume_note}so a requirement-by-requirement comparison cannot be completed without fabricating company rules."
            ),
            "used_llm": False,
            "citations": [{"title": resume.original_filename, "filename": resume.original_filename}] if resume else [],
        }

    if resume is None:
        return {
            "answer": (
                f"#### Confirmed Eligibility\n"
                f"- Cannot be evaluated because no active resume has been uploaded.\n\n"
                f"#### Unmet Criteria\n"
                f"- Cannot be determined without your resume details.\n\n"
                f"#### Information Unavailable\n"
                f"- Your **active resume** (CGPA, branch, skills, and projects) is missing. "
                f"Upload your PDF resume in **Resume Analyzer** to evaluate your eligibility for **{company_name}**."
            ),
            "used_llm": False,
            "citations": [],
        }

    profile = extract_student_academic_profile(resume.raw_text)
    student_cgpa: float | None = profile["cgpa"]
    student_branches: list[str] = profile["branches"]
    student_branch_norm = _normalize_branch_tokens(student_branches)

    structured_records: list[dict[str, Any]] = company_context.get("structured_records") or []
    excerpts: list[dict[str, Any]] = company_context.get("retrieved_excerpts") or []

    confirmed: list[str] = []
    unmet: list[str] = []
    unavailable: list[str] = []
    has_unstructured_criteria = False

    if not structured_records:
        unavailable.append(
            f"Structured CGPA and branch cutoffs for **{company_name}** are not present in database records."
        )
    else:
        for rec in structured_records:
            role = rec.get("job_role") or "Role"
            min_cgpa = rec.get("min_cgpa")
            allowed_branches = rec.get("allowed_branches") or []
            if rec.get("eligibility_criteria") or rec.get("notes"):
                has_unstructured_criteria = True

            if min_cgpa is None:
                unavailable.append(f"**{role}** minimum CGPA requirement is not specified by {company_name}.")
            elif student_cgpa is None:
                unavailable.append(
                    f"**{role}** requires minimum CGPA **{min_cgpa}**, but CGPA was not found in `{resume.original_filename}`."
                )
            elif student_cgpa >= float(min_cgpa):
                confirmed.append(
                    f"**{role} — CGPA Met:** Your resume lists `{student_cgpa}` (minimum required: `{min_cgpa}`)."
                )
            else:
                unmet.append(
                    f"**{role} — CGPA Below Cutoff:** Your resume lists `{student_cgpa}`, below `{min_cgpa}`."
                )

            if not allowed_branches:
                unavailable.append(f"**{role}** allowed branches are not specified by {company_name}.")
            elif not student_branches:
                unavailable.append(
                    f"**{role}** allows `{', '.join(allowed_branches)}`, but your branch was not detected in `{resume.original_filename}`."
                )
            else:
                allowed_norm = _normalize_branch_tokens(allowed_branches)
                if student_branch_norm & allowed_norm:
                    confirmed.append(
                        f"**{role} — Branch Eligible:** Detected `{', '.join(student_branches)}` matches allowed branches (`{', '.join(allowed_branches)}`)."
                    )
                else:
                    unmet.append(
                        f"**{role} — Branch Mismatch:** Detected `{', '.join(student_branches)}`, which is outside `{', '.join(allowed_branches)}`."
                    )

    if not confirmed:
        confirmed_md = "- No eligibility criteria could be deterministically confirmed from the available structured records."
    else:
        confirmed_md = "\n".join(f"- {item}" for item in confirmed)

    unmet_md = "\n".join(f"- {item}" for item in unmet) if unmet else "- No unmet criteria identified from the checked structured requirements."
    unavailable_md = "\n".join(f"- {item}" for item in unavailable) if unavailable else "- None."

    skills_preview = ", ".join(resume.extracted_skills[:15]) or "None detected automatically"
    deterministic_summary = (
        f"#### Confirmed Eligibility\n{confirmed_md}\n\n"
        f"#### Unmet Criteria\n{unmet_md}\n\n"
        f"#### Information Unavailable\n{unavailable_md}\n\n"
        f"#### Active Resume Snapshot (`{resume.original_filename}`)\n"
        f"- **Detected CGPA:** `{student_cgpa if student_cgpa is not None else 'Not found'}`\n"
        f"- **Detected Branch:** `{', '.join(student_branches) if student_branches else 'Not found'}`\n"
        f"- **Detected Skills:** {skills_preview}"
    )

    lower = query.lower()
    needs_llm_synthesis = bool(excerpts) or has_unstructured_criteria or bool(
        re.search(r"(skill|gap|improve|prepare|project|tailor|tips|question|match|fit)", lower)
    )
    resume_citations = [{"title": resume.original_filename, "filename": resume.original_filename}]

    if not needs_llm_synthesis:
        return {
            "answer": deterministic_summary,
            "used_llm": False,
            "citations": resume_citations,
        }

    excerpt_blocks = "\n\n".join(
        f"[{ex['document_title']} — Page {ex.get('page_number') or 'N/A'}]\n{ex['content']}"
        for ex in excerpts
    )
    history_block = format_history_context(history, limit=4)
    prompt = (
        f"Recent Conversation:\n{history_block or 'None'}\n\n"
        f"Student Question: {query}\n\n"
        f"Target Company: {company_name}\n"
        f"Structured Company Records:\n{company_context.get('summary_markdown') or 'None'}\n\n"
        f"Retrieved Company Brochure Excerpts:\n{excerpt_blocks or 'None'}\n\n"
        f"Pre-Verified Deterministic Eligibility Checks:\n{deterministic_summary}\n\n"
        f"Student Resume (`{resume.original_filename}`):\n"
        f"- Detected CGPA: {student_cgpa}\n"
        f"- Detected Branches: {student_branches}\n"
        f"- Extracted Skills: {resume.extracted_skills}\n"
        f"- Resume Text:\n{resume.raw_text[:6500]}"
    )
    system_instruction = (
        "You are CampusMind's Resume & Placement Preparation Agent performing a company-specific resume comparison. "
        "Compare ONLY the actual student resume facts against ONLY the provided company requirements and brochure excerpts. "
        "Do NOT contradict the pre-verified deterministic CGPA/branch checks and NEVER invent missing cutoffs, grades, or skills. "
        "Organize your response with explicit headings:\n"
        "#### Confirmed Eligibility\n"
        "#### Unmet Criteria\n"
        "#### Information Unavailable\n"
        "#### Tailored Preparation & Skill Alignment"
    )

    llm = get_llm_service()
    try:
        resp = llm.generate_text(
            prompt=prompt,
            system_instruction=system_instruction,
            agent_name="resume_agent",
            operation="resume_company_comparison",
            db=db,
            user_id=user_id,
            temperature=0.25,
            max_output_tokens=1500,
        )
        return {
            "answer": resp.text,
            "used_llm": True,
            "citations": resume_citations,
        }
    except LLMUnavailableError as exc:
        return {
            "answer": f"{deterministic_summary}\n\n> **Note:** {exc}",
            "used_llm": False,
            "citations": resume_citations,
        }


def run_resume_prep_agent(
    *,
    db: Session,
    user_id: uuid.UUID,
    query: str,
    company_context: dict[str, Any] | None = None,
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Answer conversational queries about the student's active resume, optionally comparing with company context."""
    resume = db.execute(
        select(Resume)
        .where(Resume.user_id == user_id, Resume.is_active.is_(True))
        .order_by(Resume.created_at.desc())
    ).scalar_one_or_none()

    if company_context is not None:
        return _compare_resume_with_company(
            db=db,
            user_id=user_id,
            query=query,
            resume=resume,
            company_context=company_context,
            history=history,
        )

    if resume is None:
        return {
            "answer": (
                "You haven't uploaded a resume yet. Upload your PDF resume in the **Resume Analyzer** tab "
                "(or attach it here in chat), and I will extract your skills, projects, improvement tips, and personalized interview questions."
            ),
            "used_llm": False,
            "citations": [],
        }

    lower = query.lower()
    parsed = resume.parsed_sections or {}

    # Deterministic shortcuts when asking strictly for extracted skills / missing sections
    if any(k in lower for k in ("what skills", "list skills", "detected skills", "skills on my resume")):
        skills_md = ", ".join(f"`{s}`" for s in resume.extracted_skills) or "None detected automatically."
        return {
            "answer": (
                f"**Active Resume:** `{resume.original_filename}`\n\n"
                f"**Deterministically Identified Technical Skills:** {skills_md}\n\n"
                f"**Detected Sections:** {', '.join(parsed.get('sections', {}).keys()) or 'None'}\n"
                f"**Missing Standard Sections:** {', '.join(parsed.get('missing_sections', [])) or 'None'}"
            ),
            "used_llm": False,
            "citations": [{"title": resume.original_filename, "filename": resume.original_filename}],
        }

    # If full analysis already cached and user asks for general review/analysis, return formatted cached report (0 LLM!)
    if resume.analysis_json and any(
        k in lower for k in ("analyze my resume", "review my resume", "resume feedback", "resume analysis")
    ):
        a = resume.analysis_json
        strengths = "\n".join(f"- {s}" for s in a.get("strengths", []))
        recs = "\n".join(f"- {r}" for r in a.get("improvement_recommendations", []))
        qs = "\n".join(
            f"- **{q.get('category', 'Tech')}:** {q.get('question', '')}"
            for q in a.get("interview_questions", [])[:5]
        )
        return {
            "answer": (
                f"### Resume Assessment ({resume.original_filename})\n"
                f"**Score:** {a.get('score_out_of_10', 'N/A')}/10\n\n"
                f"{a.get('overall_assessment', '')}\n\n"
                f"#### Strengths\n{strengths}\n\n"
                f"#### Improvement Recommendations\n{recs}\n\n"
                f"#### Resume-Based Interview Questions\n{qs}\n\n"
                "*Served from your cached resume analysis.*"
            ),
            "used_llm": False,
            "citations": [{"title": resume.original_filename, "filename": resume.original_filename}],
        }

    # Personalized LLM Q&A grounded on the student's active resume
    analysis_snippet = str(resume.analysis_json)[:2000] if resume.analysis_json else "Not yet analyzed."
    history_block = format_history_context(history, limit=4)
    prompt = (
        f"Recent Conversation:\n{history_block or 'None'}\n\n"
        f"Student Question: {query}\n\n"
        f"Active Resume Filename: {resume.original_filename}\n"
        f"Extracted Skills: {resume.extracted_skills}\n"
        f"Cached Analysis Summary: {analysis_snippet}\n\n"
        f"Resume Text:\n{resume.raw_text[:7500]}"
    )
    system_instruction = (
        "You are CampusMind's Resume & Placement Preparation Agent. Answer the student's question directly using "
        "their uploaded resume. Provide concrete, actionable feedback, tailored preparation plans, or technical/project "
        "interview questions grounded in their actual skills, internships, and projects."
    )
    llm = get_llm_service()
    try:
        resp = llm.generate_text(
            prompt=prompt,
            system_instruction=system_instruction,
            agent_name="resume_agent",
            operation="resume_qa",
            db=db,
            user_id=user_id,
            temperature=0.3,
            max_output_tokens=1400,
        )
        return {
            "answer": resp.text,
            "used_llm": True,
            "citations": [{"title": resume.original_filename, "filename": resume.original_filename}],
        }
    except LLMUnavailableError as exc:
        return {
            "answer": (
                f"Your active resume **{resume.original_filename}** has {len(resume.extracted_skills)} detected skills "
                f"({', '.join(resume.extracted_skills[:12])}).\n\n> **Note:** {exc}"
            ),
            "used_llm": False,
            "citations": [{"title": resume.original_filename, "filename": resume.original_filename}],
        }
