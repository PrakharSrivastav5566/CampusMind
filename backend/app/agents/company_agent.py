"""Agent 1 — Company Preparation Agent (deterministic DB lookups + pgvector RAG + Groq LLM)."""

import re
import uuid
from typing import Any
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db.models import Company
from app.services.llm_service import LLMUnavailableError, get_llm_service
from app.services.rag_service import retrieve_relevant_chunks
from app.utils.company_matching import extract_unlisted_company_candidate, match_company_in_text
from app.utils.text_parsers import format_history_context

STRUCTURED_ONLY_KEYWORDS = (
    "which companies",
    "list companies",
    "available companies",
    "package",
    "ctc",
    "salary",
    "lpa",
    "eligibility",
    "eligible",
    "cgpa",
    "cutoff",
    "branches",
    "deadline",
    "job role",
    "roles",
    "selection rounds",
)

DEEP_PREP_KEYWORDS = (
    "prepare",
    "strategy",
    "tips",
    "how to",
    "explain",
    "questions",
    "coding",
    "technical interview",
    "hr interview",
    "syllabus",
    "pattern",
    "brochure",
    "previous",
)


def _build_company_context(
    *,
    status: str,
    target_company: Company | None = None,
    company_name_override: str | None = None,
    chunks: list[Any] | None = None,
    structured_text: str = "",
) -> dict[str, Any]:
    """Build structured company recruitment context for downstream Coordinator/Resume synthesis."""
    structured_records = []
    if target_company and target_company.recruitment_info:
        for info in target_company.recruitment_info:
            structured_records.append(
                {
                    "job_role": info.job_role,
                    "academic_year": info.academic_year,
                    "package_lpa": info.package_lpa,
                    "min_cgpa": info.min_cgpa,
                    "allowed_branches": list(info.allowed_branches or []),
                    "eligibility_criteria": info.eligibility_criteria,
                    "selection_rounds": list(info.selection_rounds or []),
                    "application_deadline": info.application_deadline,
                    "notes": info.notes,
                }
            )
    excerpts = [
        {
            "document_title": ch.document_title,
            "page_number": ch.page_number,
            "section_title": ch.section_title,
            "content": ch.content,
        }
        for ch in (chunks or [])
    ]
    return {
        "status": status,
        "company_id": str(target_company.id) if target_company else None,
        "company_name": target_company.name if target_company else company_name_override,
        "structured_records": structured_records,
        "retrieved_excerpts": excerpts,
        "summary_markdown": structured_text,
    }


def _format_company_structured_markdown(company: Company) -> str:
    lines = [f"### {company.name}"]
    if company.industry:
        lines.append(f"- **Industry:** {company.industry}")
    if company.website:
        lines.append(f"- **Website:** {company.website}")
    if company.description:
        lines.append(f"- **Overview:** {company.description}")

    if not company.recruitment_info:
        lines.append("\nNo structured recruitment roles have been added for this company yet.")
        return "\n".join(lines)

    lines.append("\n#### Structured Recruitment Information")
    for info in company.recruitment_info:
        rounds = " → ".join(info.selection_rounds) if info.selection_rounds else "Not specified"
        branches = ", ".join(info.allowed_branches) if info.allowed_branches else "Not specified"
        lines.append(
            f"- **{info.job_role}** ({info.academic_year})\n"
            f"  - **Package:** {info.package_lpa or 'Not specified'}\n"
            f"  - **Min CGPA:** {info.min_cgpa if info.min_cgpa is not None else 'Not specified'}\n"
            f"  - **Allowed Branches:** {branches}\n"
            f"  - **Eligibility:** {info.eligibility_criteria or 'Not specified'}\n"
            f"  - **Selection Rounds:** {rounds}\n"
            f"  - **Deadline:** {info.application_deadline or 'Not specified'}"
        )
        if info.notes:
            lines.append(f"  - **Notes:** {info.notes}")
    return "\n".join(lines)


def run_company_prep_agent(
    *,
    db: Session,
    user_id: uuid.UUID,
    query: str,
    company_id: str | None = None,
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Answer company placement questions using deterministic DB data first, then pgvector RAG + Groq LLM."""
    lower = query.lower()

    # 1. Deterministic listing of all companies in knowledge base
    if any(kw in lower for kw in ("which companies", "list companies", "available companies")):
        companies = (
            db.execute(select(Company).options(selectinload(Company.recruitment_info)).order_by(Company.name))
            .scalars()
            .all()
        )
        if not companies:
            return {
                "answer": "No companies have been added to the knowledge base yet. An administrator can add companies and upload placement brochures in the **Company Prep** section.",
                "used_llm": False,
                "citations": [],
                "source": "deterministic_db",
            }
        summary_lines = ["Here are the companies currently in the **CampusMind Knowledge Base**:\n"]
        for c in companies:
            roles = ", ".join(r.job_role for r in c.recruitment_info) or "No roles listed yet"
            summary_lines.append(f"- **{c.name}** ({c.industry or 'General'}) — Roles: {roles}")
        return {
            "answer": "\n".join(summary_lines),
            "used_llm": False,
            "citations": [],
            "source": "deterministic_db",
        }

    # 2. Resolve target company if specified
    target_company: Company | None = None
    if company_id:
        try:
            target_company = db.execute(
                select(Company)
                .options(selectinload(Company.recruitment_info))
                .where(Company.id == uuid.UUID(company_id))
            ).scalar_one_or_none()
        except ValueError:
            target_company = None

    if target_company is None:
        all_companies = (
            db.execute(select(Company).options(selectinload(Company.recruitment_info))).scalars().all()
        )
        target_company = match_company_in_text(all_companies, lower)
    else:
        all_companies = []

    # --- A1 KB-miss guard ---------------------------------------------------
    # If no company matched the query, check whether the user explicitly named
    # a *specific* company (e.g. "Tell me about Google" or "prepare for amazon").
    # If they did, we must NOT perform an unscoped retrieval across all 16 KB
    # PDFs — that would return unrelated citations.  Return a clear miss message
    # immediately with zero LLM calls and zero citations.
    # Generic placement queries that contain company-related keywords but name
    # NO specific company (e.g. "What are common selection rounds?") are allowed
    # through so they receive a helpful general answer.
    if target_company is None:
        named_company = extract_unlisted_company_candidate(query)
        if named_company:
            return {
                "answer": (
                    f"**{named_company}** is not currently in the CampusMind knowledge base. "
                    "No placement brochures or recruitment details have been uploaded for it, so I will not "
                    "retrieve unrelated company documents or fabricate any information.\n\n"
                    "An administrator can add this company and upload its placement PDF in the "
                    "**Company Prep** portal. In the meantime, you can ask about any of the companies "
                    "already in the knowledge base (e.g. *\"Which companies are available?\"*)."
                ),
                "used_llm": False,
                "citations": [],
                "source": "knowledge_base_miss",
                "company_context": _build_company_context(
                    status="missing_company",
                    company_name_override=named_company,
                ),
            }

        # Follow-up resolution: if current query did not name any company, check recent user turns
        if history:
            for prev in reversed(history):
                if prev.get("role") == "user":
                    prev_text = str(prev.get("content", ""))
                    matched_prev = match_company_in_text(all_companies, prev_text)
                    if matched_prev is not None:
                        target_company = matched_prev
                        break
    # ------------------------------------------------------------------------

    structured_text = _format_company_structured_markdown(target_company) if target_company else ""

    # 3. If purely structured query and we have structured info, return deterministically (0 LLM calls!)
    asks_structured = any(kw in lower for kw in STRUCTURED_ONLY_KEYWORDS)
    asks_deep_prep = any(kw in lower for kw in DEEP_PREP_KEYWORDS)
    if target_company and target_company.recruitment_info and asks_structured and not asks_deep_prep:
        return {
            "answer": f"{structured_text}\n\n*Retrieved directly from structured company database records.*",
            "used_llm": False,
            "citations": [],
            "source": "deterministic_db",
            "company_context": _build_company_context(
                status="available",
                target_company=target_company,
                structured_text=structured_text,
            ),
        }

    # 4. Retrieve semantic chunks from company_kb via pgvector
    chunks = retrieve_relevant_chunks(
        db=db,
        query=query,
        scope="company_kb",
        top_k=5,
        company_id=target_company.id if target_company else None,
    )
    citations = [c.to_citation() for c in chunks]

    # Guard against fabrication if neither structured records nor document chunks exist
    if not target_company and not chunks:
        return {
            "answer": (
                "I could not find information about that company in the CampusMind knowledge base. "
                "Please check the company name or ask an administrator to add its recruitment details and placement PDFs in the **Company Prep** portal."
            ),
            "used_llm": False,
            "citations": [],
            "source": "knowledge_base_miss",
            "company_context": _build_company_context(status="missing_company"),
        }

    if target_company and not target_company.recruitment_info and not chunks:
        return {
            "answer": (
                f"**{target_company.name}** exists in the knowledge base, but no structured recruitment details "
                "or placement PDFs have been uploaded for it yet. I will not fabricate eligibility criteria, packages, or rounds."
            ),
            "used_llm": False,
            "citations": [],
            "source": "knowledge_base_empty",
            "company_context": _build_company_context(
                status="missing_criteria",
                target_company=target_company,
            ),
        }

    if not chunks and target_company and target_company.recruitment_info and not re.search(r"(strategy|prepare|tips|question)", lower):
        return {
            "answer": structured_text,
            "used_llm": False,
            "citations": [],
            "source": "deterministic_db",
            "company_context": _build_company_context(
                status="available",
                target_company=target_company,
                structured_text=structured_text,
            ),
        }

    # 5. Grounded LLM answer combining structured DB context + RAG chunks
    rag_context_blocks = []
    for idx, ch in enumerate(chunks, start=1):
        loc = f"Page {ch.page_number}" if ch.page_number else "Page N/A"
        sec = f", Section: {ch.section_title}" if ch.section_title else ""
        comp = f" ({ch.company_name})" if ch.company_name else ""
        rag_context_blocks.append(
            f"[Source {idx}: {ch.document_title}{comp}, {loc}{sec}]\n{ch.content}"
        )

    history_block = format_history_context(history, limit=4)
    prompt = (
        f"Recent Conversation:\n{history_block or 'None'}\n\n"
        f"Student question: {query}\n\n"
        f"Structured Company Database Records:\n{structured_text or 'None'}\n\n"
        f"Retrieved Company Knowledge Base Excerpts:\n"
        f"{chr(10).join(rag_context_blocks) if rag_context_blocks else 'No document excerpts available.'}"
    )
    system_instruction = (
        "You are CampusMind's Company Preparation Agent. Answer the student's question accurately using ONLY the "
        "provided structured records and retrieved document excerpts. Never invent salaries, eligibility cutoffs, "
        "dates, or policies. If something is missing from the provided context, explicitly state that it is unavailable "
        "in the knowledge base. Cite sources inline as [Source 1], [Source 2], etc., when referencing document excerpts."
    )

    company_ctx = _build_company_context(
        status="available",
        target_company=target_company,
        chunks=chunks,
        structured_text=structured_text,
    )
    llm = get_llm_service()
    try:
        resp = llm.generate_text(
            prompt=prompt,
            system_instruction=system_instruction,
            agent_name="company_prep_agent",
            operation="company_rag_answer",
            db=db,
            user_id=user_id,
            temperature=0.25,
            max_output_tokens=1400,
        )
        return {
            "answer": resp.text,
            "used_llm": True,
            "citations": citations,
            "source": "rag_plus_llm",
            "company_context": company_ctx,
        }
    except LLMUnavailableError as exc:
        fallback = structured_text or "Retrieved excerpts are available, but AI generation is currently unavailable."
        return {
            "answer": f"{fallback}\n\n> **Note:** {exc}",
            "used_llm": False,
            "citations": citations,
            "source": "deterministic_fallback",
            "company_context": company_ctx,
        }
