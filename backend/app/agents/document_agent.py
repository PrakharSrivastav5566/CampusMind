"""Agent 4 — PDF & Document Agent (shared extraction/OCR/pgvector + summarization + Q&A)."""

from typing import Any
import uuid
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Document
from app.services.llm_service import LLMUnavailableError, get_llm_service
from app.services.rag_service import retrieve_relevant_chunks
from app.utils.text_parsers import format_history_context


def summarize_student_document(
    *,
    db: Session,
    document: Document,
    user_id: uuid.UUID,
    force_refresh: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Generate a structured summary of a student-uploaded placement document (cached per document)."""
    if document.summary_json and not force_refresh:
        return document.summary_json, False

    if not document.extracted_text.strip():
        raise LLMUnavailableError("No readable text could be extracted from this PDF.")

    prompt = (
        f"Document Title: {document.title} ({document.original_filename})\n"
        f"Pages: {document.page_count} | OCR Used: {document.ocr_used}\n\n"
        f"Document Content:\n{document.extracted_text[:12000]}\n\n"
        "Extract and summarize this placement document into JSON with keys:\n"
        "- executive_summary (string)\n"
        "- eligibility_criteria (string or null)\n"
        "- important_dates (array of strings)\n"
        "- package_details (string or null)\n"
        "- selection_process (array of strings)\n"
        "- required_documents (array of strings)\n"
        "- key_notes (array of concise bullet strings)"
    )
    system_instruction = (
        "You are CampusMind's PDF & Document Agent. Summarize only facts explicitly stated in the document. "
        "Leave fields null or empty arrays if not mentioned."
    )

    llm = get_llm_service()
    summary, _ = llm.generate_json(
        prompt=prompt,
        system_instruction=system_instruction,
        agent_name="pdf_document_agent",
        operation="summarize_document",
        db=db,
        user_id=user_id,
        temperature=0.2,
        max_output_tokens=1800,
    )
    document.summary_json = summary
    db.commit()
    db.refresh(document)
    return summary, True


def run_document_agent(
    *,
    db: Session,
    user_id: uuid.UUID,
    query: str,
    document_id: str | None = None,
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Answer questions or summarize a student's uploaded placement PDF using pgvector + Groq LLM."""
    target_doc: Document | None = None
    if document_id:
        try:
            target_doc = db.execute(
                select(Document).where(
                    Document.id == uuid.UUID(document_id),
                    Document.owner_id == user_id,
                    Document.scope == "student_doc",
                )
            ).scalar_one_or_none()
        except ValueError:
            target_doc = None

    if target_doc is None:
        target_doc = db.execute(
            select(Document)
            .where(Document.owner_id == user_id, Document.scope == "student_doc")
            .order_by(Document.created_at.desc())
        ).scalar_one_or_none()

    if target_doc is None:
        return {
            "answer": (
                "You haven't uploaded any placement PDF documents yet. Upload a PDF in the **Documents** workspace "
                "or attach one in chat, and I will extract its text (including OCR for scanned PDFs), summarize it, and answer your questions."
            ),
            "used_llm": False,
            "citations": [],
        }

    lower = query.lower()
    if any(k in lower for k in ("summarize", "summary", "important points", "concise notes")):
        try:
            summary, used_llm = summarize_student_document(db=db, document=target_doc, user_id=user_id)
            notes = "\n".join(f"- {n}" for n in summary.get("key_notes", []))
            dates = ", ".join(summary.get("important_dates", [])) or "Not specified"
            docs_req = ", ".join(summary.get("required_documents", [])) or "Not specified"
            return {
                "answer": (
                    f"### Summary: {target_doc.title}\n"
                    f"{summary.get('executive_summary', '')}\n\n"
                    f"- **Eligibility:** {summary.get('eligibility_criteria') or 'Not specified'}\n"
                    f"- **Package:** {summary.get('package_details') or 'Not specified'}\n"
                    f"- **Important Dates:** {dates}\n"
                    f"- **Required Documents:** {docs_req}\n\n"
                    f"#### Key Notes\n{notes}\n\n"
                    f"You can also download this summary as a PDF from the **Documents** workspace."
                ),
                "used_llm": used_llm,
                "citations": [{"document_id": str(target_doc.id), "title": target_doc.title, "filename": target_doc.original_filename}],
            }
        except LLMUnavailableError as exc:
            return {
                "answer": f"Extracted {target_doc.page_count} page(s) from **{target_doc.original_filename}**.\n\n> **Note:** {exc}",
                "used_llm": False,
                "citations": [],
            }

    chunks = retrieve_relevant_chunks(
        db=db,
        query=query,
        scope="student_doc",
        owner_id=user_id,
        document_id=target_doc.id,
        top_k=5,
    )
    citations = [c.to_citation() for c in chunks]

    if not chunks:
        return {
            "answer": f"No indexed text chunks were found in **{target_doc.original_filename}**.",
            "used_llm": False,
            "citations": [],
        }

    excerpts = "\n\n".join(
        f"[Excerpt {i}: {c.document_title}, Page {c.page_number or 'N/A'}"
        f"{f', Section: {c.section_title}' if c.section_title else ''}]\n{c.content}"
        for i, c in enumerate(chunks, start=1)
    )
    history_block = format_history_context(history, limit=4)
    prompt = (
        f"Recent Conversation:\n{history_block or 'None'}\n\n"
        f"Student Question: {query}\n\n"
        f"Document Excerpts:\n{excerpts}"
    )
    system_instruction = (
        "You are CampusMind's PDF & Document Agent. Answer strictly from the provided document excerpts. "
        "Cite page numbers and sections inline as [Excerpt 1], etc. If the answer is not present in the document, state so clearly."
    )

    llm = get_llm_service()
    try:
        resp = llm.generate_text(
            prompt=prompt,
            system_instruction=system_instruction,
            agent_name="pdf_document_agent",
            operation="document_qa",
            db=db,
            user_id=user_id,
            temperature=0.2,
            max_output_tokens=1400,
        )
        return {
            "answer": resp.text,
            "used_llm": True,
            "citations": citations,
        }
    except LLMUnavailableError as exc:
        preview = chunks[0].content[:500]
        return {
            "answer": f"Most relevant excerpt (Page {chunks[0].page_number}):\n\n> {preview}\n\n> **Note:** {exc}",
            "used_llm": False,
            "citations": citations,
        }
