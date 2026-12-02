"""Hybrid deterministic-first intent router with Groq LLM fallback classification."""

from dataclasses import dataclass
import re
import uuid
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Company, Document, Resume
from app.services.llm_service import LLMUnavailableError, get_llm_service
from app.utils.company_matching import extract_unlisted_company_candidate, match_company_in_text
from app.utils.text_parsers import format_history_context, safe_eval_arithmetic

GREETING_PATTERNS = re.compile(
    r"^(hi|hello|hey|good\s+(morning|afternoon|evening)|greetings|hola|namaste|thanks|thank\s+you|bye|goodbye)[\s!.,?]*$",
    re.IGNORECASE,
)

HELP_PATTERNS = re.compile(
    r"^("
    r"help|/help|capabilities|features"
    r"|who\s+are\s+you(\s+(and\s+)?(what\s+can\s+you\s+(do|help(\s+me)?\s+with)|how\s+can\s+you\s+help(\s+me)?))?"
    r"|what\s+(are\s+your\s+(capabilities|features)|can\s+you\s+(do|help(\s+me)?\s+with))"
    r"|how\s+can\s+you\s+help(\s+me)?"
    r")[\s?!.]*$",
    re.IGNORECASE,
)

VOICE_INTERVIEW_KEYWORDS = (
    "mock interview",
    "voice interview",
    "start interview",
    "practice interview",
    "hr interview practice",
    "technical interview practice",
    "interview me",
    "conduct an interview",
    "interview session",
    "interview report",
)

RESUME_KEYWORDS = (
    "resume",
    "cv",
    "curriculum vitae",
    "my skills",
    "my projects",
    "my experience",
    "improve my resume",
    "analyze my resume",
    "resume review",
    "resume questions",
)

DOCUMENT_KEYWORDS = (
    "this document",
    "uploaded document",
    "uploaded pdf",
    "this pdf",
    "summarize document",
    "summarize pdf",
    "summary pdf",
    "placement notice",
    "circular",
    "offer letter",
    "the document",
    "the pdf",
)

AMBIGUOUS_DOCUMENT_KEYWORDS = (
    "required documents",
    "documents required",
)

COMPANY_KEYWORDS = (
    "company",
    "package",
    "ctc",
    "lpa",
    "eligibility",
    "eligible",
    "cgpa",
    "selection rounds",
    "recruitment process",
    "hiring process",
    "campus drive",
    "brochure",
    "which companies",
    "list companies",
    "available companies",
    "job role",
    "salary",
    "coding round",
    "hr round",
    "technical round",
)


@dataclass(frozen=True)
class IntentDecision:
    """Routing decision produced by deterministic rules or LLM fallback."""

    intent: str
    target_agents: list[str]
    reason: str
    used_llm: bool
    matched_company_id: str | None = None
    math_result: float | None = None


def _find_mentioned_company(db: Session, message_lower: str) -> Company | None:
    companies = db.execute(select(Company)).scalars().all()
    return match_company_in_text(companies, message_lower)


def _lookup_active_context_labels(
    db: Session,
    *,
    user_id: uuid.UUID,
    active_company_id: str | None,
    active_document_id: str | None,
) -> tuple[str | None, str | None]:
    """Resolve human-readable active company name and document title for intent disambiguation."""
    company_name: str | None = None
    doc_title: str | None = None
    if active_company_id:
        try:
            comp = db.execute(
                select(Company.name).where(Company.id == uuid.UUID(active_company_id))
            ).scalar_one_or_none()
            if comp:
                company_name = comp
        except ValueError:
            pass
    if active_document_id:
        try:
            title = db.execute(
                select(Document.title).where(
                    Document.id == uuid.UUID(active_document_id),
                    Document.owner_id == user_id,
                )
            ).scalar_one_or_none()
            if title:
                doc_title = title
        except ValueError:
            pass
    return company_name, doc_title


def _last_assistant_agent(history: list[dict[str, str]] | None) -> str | None:
    if not history:
        return None
    for msg in reversed(history):
        if msg.get("role") == "assistant" and msg.get("agent_used"):
            return str(msg["agent_used"])
    return None


def route_intent(
    *,
    db: Session,
    user_id: uuid.UUID,
    message: str,
    active_company_id: str | None = None,
    active_document_id: str | None = None,
    history: list[dict[str, str]] | None = None,
) -> IntentDecision:
    """Classify user intent deterministically first, invoking LLM only when ambiguous."""
    text = message.strip()
    lower = text.lower()

    # 1. Pure greeting / closing
    if GREETING_PATTERNS.match(text):
        return IntentDecision(
            intent="greeting",
            target_agents=["coordinator"],
            reason="Matched deterministic greeting rule.",
            used_llm=False,
        )

    # 2. Help / capabilities
    if HELP_PATTERNS.match(text):
        return IntentDecision(
            intent="help",
            target_agents=["coordinator"],
            reason="Matched deterministic help/capabilities rule.",
            used_llm=False,
        )

    # 3. Simple arithmetic expression (e.g. "calculate 8.5 * 9.5" or "250 / 5")
    math_expr = re.sub(r"^(calculate|compute|eval|what is)\s+", "", lower).rstrip("?").strip()
    math_val = safe_eval_arithmetic(math_expr)
    if math_val is not None:
        return IntentDecision(
            intent="math",
            target_agents=["coordinator"],
            reason="Evaluated deterministic arithmetic expression.",
            used_llm=False,
            math_result=math_val,
        )

    # 4. Deterministic keyword & context matching
    mentioned_company = _find_mentioned_company(db, lower)
    has_resume_intent = any(kw in lower for kw in RESUME_KEYWORDS)
    has_interview_intent = any(kw in lower for kw in VOICE_INTERVIEW_KEYWORDS)
    has_explicit_doc_intent = any(kw in lower for kw in DOCUMENT_KEYWORDS)
    has_ambiguous_doc_intent = any(kw in lower for kw in AMBIGUOUS_DOCUMENT_KEYWORDS)
    has_company_keyword = any(kw in lower for kw in COMPANY_KEYWORDS)

    # Only check unlisted company regex when an ambiguous document phrase (e.g. "required documents for Google")
    # appears without explicit personal-PDF words ("this pdf", "uploaded document").
    has_explicit_company = (
        mentioned_company is not None
        or has_company_keyword
        or (
            has_ambiguous_doc_intent
            and not has_explicit_doc_intent
            and extract_unlisted_company_candidate(text) is not None
        )
    )
    has_doc_intent = has_explicit_doc_intent or (
        has_ambiguous_doc_intent
        and not has_explicit_company
        and (bool(active_document_id) or not active_company_id)
    )
    has_company_intent = has_explicit_company

    # Combined Company + Resume personalization (e.g., "Am I eligible for Acme based on my resume?")
    if has_company_intent and has_resume_intent:
        return IntentDecision(
            intent="multi_company_resume",
            target_agents=["company_prep", "resume_prep"],
            reason="Matched both company preparation and resume context rules.",
            used_llm=False,
            matched_company_id=str(mentioned_company.id) if mentioned_company else active_company_id,
        )

    if has_interview_intent:
        return IntentDecision(
            intent="voice_interview",
            target_agents=["voice_interview"],
            reason="Matched deterministic voice/mock interview rule.",
            used_llm=False,
            matched_company_id=str(mentioned_company.id) if mentioned_company else active_company_id,
        )

    if has_resume_intent:
        return IntentDecision(
            intent="resume_prep",
            target_agents=["resume_prep"],
            reason="Matched deterministic resume preparation rule.",
            used_llm=False,
        )

    if has_doc_intent:
        return IntentDecision(
            intent="pdf_document",
            target_agents=["pdf_document"],
            reason="Matched deterministic PDF/document rule.",
            used_llm=False,
        )

    if has_company_intent:
        return IntentDecision(
            intent="company_prep",
            target_agents=["company_prep"],
            reason="Matched deterministic company preparation rule.",
            used_llm=False,
            matched_company_id=str(mentioned_company.id) if mentioned_company else active_company_id,
        )

    # Context fallback: if user selected an active document or company in this chat
    if active_document_id and not active_company_id:
        return IntentDecision(
            intent="pdf_document",
            target_agents=["pdf_document"],
            reason="Routed via active conversation document context.",
            used_llm=False,
        )
    if active_company_id and not active_document_id:
        return IntentDecision(
            intent="company_prep",
            target_agents=["company_prep"],
            reason="Routed via active conversation company context.",
            used_llm=False,
            matched_company_id=active_company_id,
        )

    # 5. Ambiguous query (including when both active_company_id and active_document_id are selected)
    # -> Groq LLM intent classifier aware of both active selections and conversation history
    has_resume = (
        db.execute(
            select(Resume.id).where(Resume.user_id == user_id, Resume.is_active.is_(True))
        ).first()
        is not None
    )
    has_docs = (
        db.execute(
            select(Document.id).where(Document.owner_id == user_id, Document.scope == "student_doc")
        ).first()
        is not None
    )
    company_names = [c.name for c in db.execute(select(Company)).scalars().all()]
    active_company_name, active_document_title = _lookup_active_context_labels(
        db,
        user_id=user_id,
        active_company_id=active_company_id,
        active_document_id=active_document_id,
    )
    history_block = format_history_context(history, limit=4)

    llm = get_llm_service()
    prompt = (
        f"Classify this student message into one primary intent.\n"
        f"Message: {text}\n"
        f"Selected Active Company in UI: {active_company_name or 'None'}\n"
        f"Selected Active PDF Document in UI: {active_document_title or 'None'}\n"
        f"Recent Conversation:\n{history_block or 'None'}\n\n"
        f"Available companies in DB: {company_names}\n"
        f"Student has active resume: {has_resume}\n"
        f"Student has uploaded documents: {has_docs}\n\n"
        "Allowed intents:\n"
        "- company_prep (asking about the selected/mentioned company, roles, packages, selection rounds, prep)\n"
        "- resume_prep (resume review, skills, projects, personalized prep)\n"
        "- multi_company_resume (comparing active resume against company requirements)\n"
        "- voice_interview (practicing interviews, mock interview, speaking practice)\n"
        "- pdf_document (asking about the selected/uploaded placement circular or personal PDF)\n"
        "- general_placement (general DSA/CS/placement advice not tied to above)\n\n"
        'Return JSON: {"intent": "<intent>", "reason": "<short reason>"}'
    )
    try:
        parsed, _ = llm.generate_json(
            prompt=prompt,
            system_instruction="You are a concise intent router for CampusMind.",
            agent_name="coordinator",
            operation="intent_classification",
            db=db,
            user_id=user_id,
            temperature=0.0,
            max_output_tokens=512,
        )
        chosen = str(parsed.get("intent", "general_placement")).strip()
        valid = {
            "company_prep",
            "resume_prep",
            "multi_company_resume",
            "voice_interview",
            "pdf_document",
            "general_placement",
        }
        if chosen not in valid:
            chosen = "general_placement"
        targets = (
            ["company_prep", "resume_prep"]
            if chosen == "multi_company_resume"
            else [chosen if chosen != "general_placement" else "coordinator"]
        )
        return IntentDecision(
            intent=chosen,
            target_agents=targets,
            reason=f"LLM intent classifier: {parsed.get('reason', 'ambiguous query')}",
            used_llm=True,
            matched_company_id=active_company_id if chosen in ("company_prep", "multi_company_resume", "voice_interview") else None,
        )
    except LLMUnavailableError:
        if active_company_id and active_document_id:
            last_agent = _last_assistant_agent(history)
            if last_agent == "company_prep":
                return IntentDecision(
                    intent="company_prep",
                    target_agents=["company_prep"],
                    reason="Dual-context follow-up preserved recent company_prep context (LLM unavailable).",
                    used_llm=False,
                    matched_company_id=active_company_id,
                )
            return IntentDecision(
                intent="pdf_document",
                target_agents=["pdf_document"],
                reason="Dual-context fallback routed to active document context (LLM unavailable).",
                used_llm=False,
                matched_company_id=active_company_id,
            )

        last_agent = _last_assistant_agent(history)
        if last_agent == "company_prep":
            return IntentDecision(
                intent="company_prep",
                target_agents=["company_prep"],
                reason="Follow-up routed via recent company_prep conversation history.",
                used_llm=False,
                matched_company_id=active_company_id,
            )
        if last_agent == "pdf_document" and has_docs:
            return IntentDecision(
                intent="pdf_document",
                target_agents=["pdf_document"],
                reason="Follow-up routed via recent pdf_document conversation history.",
                used_llm=False,
            )
        if last_agent == "resume_prep" and has_resume:
            return IntentDecision(
                intent="resume_prep",
                target_agents=["resume_prep"],
                reason="Follow-up routed via recent resume_prep conversation history.",
                used_llm=False,
            )

        return IntentDecision(
            intent="general_placement",
            target_agents=["coordinator"],
            reason="Ambiguous query fallback (LLM unavailable).",
            used_llm=False,
        )
