"""Agent 3 — Voice Interview Agent (question generation, STT integration, multi-criteria evaluation, report)."""

from datetime import datetime, timezone
from typing import Any
import uuid
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db.models import (
    Company,
    Document,
    DocumentChunk,
    InterviewEvaluation,
    InterviewQuestion,
    InterviewResponse,
    InterviewSession,
    Resume,
)
from app.services.llm_service import LLMUnavailableError, get_llm_service
from app.services.rag_service import retrieve_relevant_chunks
from app.utils.company_matching import (
    extract_unlisted_company_candidate,
    match_company_in_text,
)


class CompanyNotInKnowledgeBaseError(ValueError):
    """Raised when a requested company has no processed knowledge-base records or PDFs."""

    def __init__(self, requested_company: str) -> None:
        self.requested_company = requested_company
        super().__init__(
            f"'{requested_company}' is not currently available in the CampusMind company knowledge base. "
            "No company-specific recruitment information will be fabricated. You can leave the company "
            "field blank to start a general or resume-based mock interview instead."
        )


class ResumeNotAvailableError(ValueError):
    """Raised when a resume-based interview (or explicit resume_id) lacks an available owned resume."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        self.status_code = status_code
        super().__init__(message)


def _load_verified_company_context(
    db: Session,
    *,
    company_name: str,
    category: str,
    topic: str | None,
) -> tuple[Company, str]:
    """Verify company exists with processed KB data or structured info, and retrieve relevant context."""
    companies = (
        db.execute(
            select(Company).options(selectinload(Company.recruitment_info))
        )
        .scalars()
        .all()
    )
    matched = match_company_in_text(companies, company_name)
    if matched is None:
        raise CompanyNotInKnowledgeBaseError(company_name.strip())

    indexed_doc_exists = (
        db.execute(
            select(Document.id)
            .join(DocumentChunk, DocumentChunk.document_id == Document.id)
            .where(
                Document.company_id == matched.id,
                Document.scope == "company_kb",
                Document.processing_status == "indexed",
            )
            .limit(1)
        ).first()
        is not None
    )

    if not matched.recruitment_info and not indexed_doc_exists:
        raise CompanyNotInKnowledgeBaseError(matched.name)

    rag_query = f"{matched.name} {category} {topic or ''} selection rounds eligibility skills interview"
    chunks = retrieve_relevant_chunks(
        db=db,
        query=rag_query,
        scope="company_kb",
        top_k=5,
        company_id=matched.id,
    )

    sections: list[str] = [f"Verified KB Company: {matched.name}"]
    if matched.recruitment_info:
        role_lines = []
        for r in matched.recruitment_info:
            rounds = " -> ".join(r.selection_rounds) if r.selection_rounds else "Not specified"
            role_lines.append(
                f"- Role: {r.job_role} | Package: {r.package_lpa or 'N/A'} | Min CGPA: {r.min_cgpa or 'N/A'} | Rounds: {rounds}"
            )
        sections.append("Structured Recruitment Records:\n" + "\n".join(role_lines))

    if chunks:
        excerpt_lines = [
            f"[KB Source: {c.document_title}, Page {c.page_number or '?'}]\n{c.content}"
            for c in chunks
        ]
        sections.append("Preprocessed Company PDF Excerpts:\n" + "\n\n".join(excerpt_lines))

    return matched, "\n\n".join(sections)


def start_interview_session(
    *,
    db: Session,
    user_id: uuid.UUID,
    category: str,
    topic: str | None = None,
    company_name: str | None = None,
    resume_id: uuid.UUID | None = None,
    total_questions: int = 5,
) -> tuple[InterviewSession, bool]:
    """Create an interview session, verifying KB companies deterministically before generating questions."""
    resume_context = ""
    resolved_resume_id = None
    verified_company_name: str | None = None
    company_context = ""

    if company_name and company_name.strip():
        matched_company, company_context = _load_verified_company_context(
            db,
            company_name=company_name.strip(),
            category=category,
            topic=topic,
        )
        verified_company_name = matched_company.name

    if category == "resume" or resume_id is not None:
        if resume_id is not None:
            resume = db.execute(
                select(Resume).where(Resume.user_id == user_id, Resume.id == resume_id)
            ).scalar_one_or_none()
            if resume is None:
                raise ResumeNotAvailableError(
                    "Selected resume was not found. Please upload or choose an available resume.",
                    status_code=404,
                )
        else:
            resume = (
                db.execute(
                    select(Resume)
                    .where(Resume.user_id == user_id)
                    .order_by(Resume.is_active.desc(), Resume.created_at.desc())
                    .limit(1)
                )
                .scalars()
                .first()
            )
            if resume is None:
                raise ResumeNotAvailableError(
                    "No uploaded resume found for a Resume-Based interview. "
                    "Please upload your PDF resume in Resume Analyzer first, or choose Technical / HR mode.",
                    status_code=400,
                )

        resolved_resume_id = resume.id
        resume_context = (
            f"Candidate Skills: {resume.extracted_skills}\n"
            f"Resume Excerpt:\n{resume.raw_text[:4500]}"
        )

    prompt = (
        f"Generate {total_questions} realistic campus placement interview questions.\n"
        f"Category: {category}\n"
        f"Topic/Role Focus: {topic or 'General Software/Placement Preparation'}\n"
        f"Target Company: {verified_company_name or 'General Campus Placement'}\n"
        f"Verified Company Knowledge Base Context:\n{company_context or 'None (General Placement Mode)'}\n\n"
        f"Resume Context:\n{resume_context or 'None provided'}\n\n"
        'Return JSON: {"questions": [{"question_text": "...", "focus_area": "...", "difficulty": "easy|medium|hard"}]}'
    )
    system_instruction = (
        "You are CampusMind's Voice Interview Agent. Generate concise, spoken-friendly interview questions "
        "appropriate for university campus placements, progressing naturally from foundational to deeper follow-ups. "
        "When Verified Company Knowledge Base Context is provided, tailor questions directly to that company's role, "
        "skills, and selection process without fabricating unlisted company policies."
    )

    llm = get_llm_service()
    parsed, _ = llm.generate_json(
        prompt=prompt,
        system_instruction=system_instruction,
        agent_name="voice_interview_agent",
        operation="generate_questions",
        db=db,
        user_id=user_id,
        temperature=0.4,
        max_output_tokens=1600,
    )
    raw_questions = parsed.get("questions", [])[:total_questions]
    if not raw_questions:
        raise LLMUnavailableError("AI service did not return interview questions.")

    session = InterviewSession(
        user_id=user_id,
        category=category,
        topic=topic,
        company_name=verified_company_name,
        resume_id=resolved_resume_id,
        status="in_progress",
        total_questions=len(raw_questions),
        current_index=0,
    )
    db.add(session)
    db.flush()

    for idx, q in enumerate(raw_questions):
        db.add(
            InterviewQuestion(
                session_id=session.id,
                question_index=idx,
                question_text=str(q.get("question_text", "")).strip(),
                focus_area=str(q.get("focus_area", category))[:120],
                difficulty=str(q.get("difficulty", "medium"))[:30],
            )
        )

    db.commit()
    loaded = db.execute(
        select(InterviewSession)
        .options(selectinload(InterviewSession.questions))
        .where(InterviewSession.id == session.id)
    ).scalar_one()
    return loaded, True


def evaluate_interview_answer(
    *,
    db: Session,
    session: InterviewSession,
    question: InterviewQuestion,
    transcript: str,
    input_mode: str,
    audio_duration_sec: float | None = None,
) -> tuple[InterviewResponse, InterviewEvaluation]:
    """Store student response and evaluate across 5 placement interview criteria using Groq LLM."""
    cleaned = transcript.strip()
    if not cleaned:
        raise ValueError("Transcript cannot be empty.")

    # Upsert cleanly if re-submitted for same question
    existing_resp = db.execute(
        select(InterviewResponse).where(InterviewResponse.question_id == question.id)
    ).scalar_one_or_none()
    if existing_resp is not None:
        db.delete(existing_resp)
        db.flush()

    response = InterviewResponse(
        question_id=question.id,
        transcript=cleaned,
        input_mode=input_mode,
        audio_duration_sec=audio_duration_sec,
    )
    db.add(response)
    db.flush()

    prompt = (
        f"Interview Category: {session.category}\n"
        f"Question: {question.question_text}\n"
        f"Focus Area: {question.focus_area}\n"
        f"Candidate Spoken/Typed Answer:\n{cleaned}\n\n"
        "Evaluate the answer constructively on a 1-10 scale for each criterion and return JSON:\n"
        "{\n"
        '  "relevance_score": 0-10,\n'
        '  "technical_score": 0-10,\n'
        '  "clarity_score": 0-10,\n'
        '  "completeness_score": 0-10,\n'
        '  "communication_score": 0-10,\n'
        '  "overall_score": 0-10,\n'
        '  "feedback_text": "constructive paragraph",\n'
        '  "strengths": ["..."],\n'
        '  "improvements": ["..."]\n'
        "}"
    )
    system_instruction = (
        "You are CampusMind's Interview Evaluator. Give constructive, balanced, actionable placement interview "
        "feedback rather than binary right/wrong scoring."
    )

    llm = get_llm_service()
    ev_data, _ = llm.generate_json(
        prompt=prompt,
        system_instruction=system_instruction,
        agent_name="voice_interview_agent",
        operation="evaluate_answer",
        db=db,
        user_id=session.user_id,
        temperature=0.25,
        max_output_tokens=1200,
    )

    def _clamp(val: Any) -> float:
        try:
            return round(max(0.0, min(10.0, float(val))), 1)
        except (TypeError, ValueError):
            return 5.0

    rel = _clamp(ev_data.get("relevance_score"))
    tech = _clamp(ev_data.get("technical_score"))
    clar = _clamp(ev_data.get("clarity_score"))
    comp = _clamp(ev_data.get("completeness_score"))
    comm = _clamp(ev_data.get("communication_score"))
    overall = _clamp(ev_data.get("overall_score") or (rel + tech + clar + comp + comm) / 5.0)

    evaluation = InterviewEvaluation(
        response_id=response.id,
        relevance_score=rel,
        technical_score=tech,
        clarity_score=clar,
        completeness_score=comp,
        communication_score=comm,
        overall_score=overall,
        feedback_text=str(ev_data.get("feedback_text", "")),
        strengths_json=list(ev_data.get("strengths", [])),
        improvements_json=list(ev_data.get("improvements", [])),
        used_llm=True,
    )
    db.add(evaluation)

    next_index = question.question_index + 1
    if next_index > session.current_index:
        session.current_index = min(next_index, session.total_questions)

    db.commit()
    db.refresh(response)
    db.refresh(evaluation)
    return response, evaluation


def finalize_interview_session(
    *,
    db: Session,
    session_id: uuid.UUID,
    user_id: uuid.UUID,
) -> dict[str, Any]:
    """Generate final structured interview assessment report across all answered questions."""
    session = db.execute(
        select(InterviewSession)
        .options(
            selectinload(InterviewSession.questions)
            .selectinload(InterviewQuestion.response)
            .selectinload(InterviewResponse.evaluation)
        )
        .where(InterviewSession.id == session_id, InterviewSession.user_id == user_id)
        .execution_options(populate_existing=True)
    ).scalar_one()

    if session.final_report_json and session.status == "completed":
        return session.final_report_json

    breakdown = []
    scores = []
    for q in session.questions:
        resp = q.response
        ev = resp.evaluation if resp else None
        if ev:
            scores.append(ev.overall_score)
        breakdown.append(
            {
                "question_index": q.question_index + 1,
                "question_text": q.question_text,
                "focus_area": q.focus_area,
                "transcript": resp.transcript if resp else "",
                "input_mode": resp.input_mode if resp else None,
                "overall_score": ev.overall_score if ev else 0.0,
                "criteria": (
                    {
                        "relevance": ev.relevance_score,
                        "technical": ev.technical_score,
                        "clarity": ev.clarity_score,
                        "completeness": ev.completeness_score,
                        "communication": ev.communication_score,
                    }
                    if ev
                    else {}
                ),
                "feedback": ev.feedback_text if ev else "Unanswered",
            }
        )

    avg_score = round(sum(scores) / len(scores), 1) if scores else 0.0
    summary_prompt = (
        f"Category: {session.category} | Topic: {session.topic or 'General'} | Avg Score: {avg_score}/10\n"
        f"Question & Evaluation Breakdown:\n{str(breakdown)[:8000]}\n\n"
        "Generate final assessment JSON:\n"
        "{\n"
        '  "overall_summary": "...",\n'
        '  "strengths": ["..."],\n'
        '  "areas_for_improvement": ["..."],\n'
        '  "recommendations": ["..."]\n'
        "}"
    )

    llm = get_llm_service()
    try:
        report_llm, _ = llm.generate_json(
            prompt=summary_prompt,
            system_instruction="You are CampusMind's Interview Assessment Agent. Synthesize constructive final placement feedback.",
            agent_name="voice_interview_agent",
            operation="final_assessment",
            db=db,
            user_id=user_id,
            temperature=0.25,
            max_output_tokens=1400,
        )
    except LLMUnavailableError:
        report_llm = {
            "overall_summary": f"Completed {len(scores)} of {session.total_questions} questions with an average score of {avg_score}/10.",
            "strengths": ["Completed structured mock interview practice."],
            "areas_for_improvement": ["Configure GROQ_API_KEY for synthesized narrative assessment."],
            "recommendations": ["Review per-question feedback above."],
        }

    final_report = {
        "session_id": str(session.id),
        "category": session.category,
        "topic": session.topic,
        "company_name": session.company_name,
        "overall_score": avg_score,
        "answered_count": len(scores),
        "total_questions": session.total_questions,
        "overall_summary": report_llm.get("overall_summary", ""),
        "strengths": report_llm.get("strengths", []),
        "areas_for_improvement": report_llm.get("areas_for_improvement", []),
        "recommendations": report_llm.get("recommendations", []),
        "question_breakdown": breakdown,
    }

    session.status = "completed"
    session.completed_at = datetime.now(timezone.utc)
    session.final_report_json = final_report
    db.commit()
    return final_report


def _resolve_company_for_bridge(
    db: Session,
    *,
    query: str,
    company_id: str | None,
    history: list[dict[str, Any]] | None,
) -> tuple[Company | None, str | None]:
    """Resolve target KB company or unlisted candidate from query, active context, or recent history."""
    companies = db.execute(select(Company).options(selectinload(Company.recruitment_info))).scalars().all()
    matched = match_company_in_text(companies, query)
    if matched is not None:
        return matched, None

    candidate = extract_unlisted_company_candidate(query)
    if candidate:
        return None, candidate

    if company_id:
        try:
            cid = uuid.UUID(company_id)
            by_id = next((c for c in companies if c.id == cid), None)
            if by_id is not None:
                return by_id, None
        except ValueError:
            pass

    if history:
        for prev in reversed(history):
            if prev.get("role") == "user":
                matched_prev = match_company_in_text(companies, str(prev.get("content", "")))
                if matched_prev is not None:
                    return matched_prev, None
    return None, None


def run_interview_chat_bridge(
    *,
    db: Session,
    user_id: uuid.UUID,
    query: str,
    company_id: str | None = None,
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Handle mock-interview queries arriving via the unified Coordinator chat."""
    companies = db.execute(select(Company).options(selectinload(Company.recruitment_info))).scalars().all()
    query_company = match_company_in_text(companies, query)
    active_company: Company | None = None
    if company_id:
        try:
            cid = uuid.UUID(company_id)
            active_company = next((c for c in companies if c.id == cid), None)
        except ValueError:
            active_company = None

    lower = query.lower()
    if "report" in lower:
        completed = (
            db.execute(
                select(InterviewSession)
                .where(
                    InterviewSession.user_id == user_id,
                    InterviewSession.final_report_json.isnot(None),
                )
                .order_by(InterviewSession.completed_at.desc(), InterviewSession.created_at.desc())
            )
            .scalars()
            .all()
        )
        if completed:
            report_session: InterviewSession | None = None
            if query_company is not None:
                report_session = next(
                    (s for s in completed if s.company_name and s.company_name.lower() == query_company.name.lower()),
                    None,
                )
                if report_session is None:
                    return {
                        "answer": (
                            f"You do not have a completed mock interview report for **{query_company.name}** yet. "
                            "Open the **Voice Interview Studio** to launch and complete an interview for this company."
                        ),
                        "used_llm": False,
                        "citations": [],
                        "action": {
                            "type": "navigate",
                            "path": "/interviews",
                            "company_name": query_company.name,
                        },
                    }
            else:
                if active_company is not None:
                    report_session = next(
                        (s for s in completed if s.company_name and s.company_name.lower() == active_company.name.lower()),
                        None,
                    )
                if report_session is None:
                    report_session = completed[0]

            r = report_session.final_report_json or {}
            company_label = r.get("company_name") or report_session.company_name
            title_suffix = f" — {company_label}" if company_label else ""
            action_payload: dict[str, Any] = {
                "type": "open_interview",
                "path": "/interviews",
                "session_id": str(report_session.id),
            }
            if company_label:
                action_payload["company_name"] = company_label
            return {
                "answer": (
                    f"### Latest Mock Interview Report ({r.get('category', '').upper()}{title_suffix})\n"
                    f"**Overall Score:** {r.get('overall_score')}/10 ({r.get('answered_count')}/{r.get('total_questions')} answered)\n\n"
                    f"{r.get('overall_summary', '')}\n\n"
                    "Open the **Voice Interview Studio** to inspect full question-by-question transcripts or download the PDF report."
                ),
                "used_llm": False,
                "citations": [],
                "action": action_payload,
            }

    # Verify any requested/active company against the processed knowledge base deterministically (0 LLM)
    matched, candidate = _resolve_company_for_bridge(
        db, query=query, company_id=company_id, history=history
    )
    if matched is not None:
        chunks = retrieve_relevant_chunks(
            db=db,
            query=query,
            scope="company_kb",
            top_k=3,
            company_id=matched.id,
        )
        if matched.recruitment_info or chunks:
            return {
                "answer": (
                    f"**{matched.name}** is verified in the CampusMind knowledge base "
                    f"({len(chunks)} relevant excerpt(s) ready).\n\n"
                    "Open the **Voice Interview Studio**, select **"
                    f"{matched.name}** in Target Company (and choose **Resume-Based Interview** if you want questions tailored to your active resume), "
                    "and click **Launch Mock Interview**."
                ),
                "used_llm": False,
                "citations": [c.to_citation() for c in chunks],
                "action": {"type": "navigate", "path": "/interviews", "company_name": matched.name},
            }
        return {
            "answer": (
                f"**{matched.name}** is listed in the catalog, but no processed recruitment details or PDFs are available yet. "
                "I will not fabricate company-specific interview details. You can still start a **general or resume-based mock interview** "
                "in the **Voice Interview Studio** without specifying a company."
            ),
            "used_llm": False,
            "citations": [],
            "action": {"type": "navigate", "path": "/interviews"},
        }

    if candidate:
        return {
            "answer": (
                f"**{candidate}** is not currently in the CampusMind company knowledge base, so I cannot generate "
                "company-specific recruitment questions or fabricate company details for it.\n\n"
                "You can still practice with a **general Technical, HR, or Resume-Based mock interview** "
                "in the **Voice Interview Studio**."
            ),
            "used_llm": False,
            "citations": [],
            "action": {"type": "navigate", "path": "/interviews"},
        }

    return {
        "answer": (
            "I can launch a **Voice Mock Interview** for you right away!\n\n"
            "Head over to the **Voice Interview Studio** (via the sidebar) to choose **Technical**, **HR**, or **Resume-Based** mode "
            "(optionally paired with any company in the CampusMind knowledge base), "
            "hear questions via speech synthesis, record spoken answers with `faster-whisper` transcription (or use text fallback), "
            "and receive multi-criteria AI evaluation + a downloadable PDF assessment report."
        ),
        "used_llm": False,
        "citations": [],
        "action": {"type": "navigate", "path": "/interviews"},
    }
