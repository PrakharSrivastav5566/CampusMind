"""LangGraph Coordinator orchestrating deterministic rules and the 4 specialist agents."""

from typing import Any
from langgraph.graph import END, StateGraph
from sqlalchemy.orm import Session

from app.agents.company_agent import run_company_prep_agent
from app.agents.document_agent import run_document_agent
from app.agents.intent_router import route_intent
from app.agents.interview_agent import run_interview_chat_bridge
from app.agents.resume_agent import run_resume_prep_agent
from app.agents.state import CoordinatorState
from app.services.llm_service import LLMUnavailableError, get_llm_service
from app.utils.text_parsers import format_history_context


def build_coordinator_graph(db: Session):
    """Build and compile the LangGraph StateGraph bound to the current DB session."""

    def classify_intent_node(state: CoordinatorState) -> dict[str, Any]:
        import uuid

        decision = route_intent(
            db=db,
            user_id=uuid.UUID(state["user_id"]),
            message=state["message"],
            active_company_id=state.get("active_company_id"),
            active_document_id=state.get("active_document_id"),
            history=state.get("history"),
        )
        return {
            "intent": decision.intent,
            "target_agents": decision.target_agents,
            "routing_reason": decision.reason,
            "used_llm": decision.used_llm,
            "active_company_id": decision.matched_company_id or state.get("active_company_id"),
            "metadata": {
                "math_result": decision.math_result,
                "routing_reason": decision.reason,
            },
        }

    def deterministic_node(state: CoordinatorState) -> dict[str, Any]:
        intent = state.get("intent", "greeting")
        name = state.get("user_name", "there").split()[0]

        if intent == "greeting":
            answer = (
                f"Hello {name}! I'm **CampusMind**, your campus placement assistant. "
                "Ask me about target companies, upload or analyze your resume, query placement PDFs, or start a voice mock interview."
            )
        elif intent == "help":
            answer = (
                "### How CampusMind Can Help You\n"
                "- **Company Preparation:** Ask about eligibility, packages, selection rounds, or interview prep for companies in the knowledge base.\n"
                "- **Resume & Prep:** Upload your PDF resume once, get structured feedback, and ask for tailored technical/project questions anytime.\n"
                "- **PDF & Document Assistant:** Upload placement circulars or job descriptions for OCR, Q&A, and downloadable PDF summaries.\n"
                "- **Voice Mock Interviews:** Practice Technical, HR, or Resume-based interviews with spoken questions, local `faster-whisper` transcription, and scored reports."
            )
        elif intent == "math":
            val = (state.get("metadata") or {}).get("math_result")
            formatted = int(val) if val is not None and float(val).is_integer() else val
            answer = f"**Result:** `{formatted}` *(computed deterministically without LLM)*"
        else:
            answer = "How can I help with your placement preparation today?"

        return {
            "deterministic_output": {"answer": answer, "used_llm": False, "citations": []},
        }

    def company_node(state: CoordinatorState) -> dict[str, Any]:
        import uuid

        out = run_company_prep_agent(
            db=db,
            user_id=uuid.UUID(state["user_id"]),
            query=state["message"],
            company_id=state.get("active_company_id"),
            history=state.get("history"),
        )
        return {"company_output": out}

    def resume_node(state: CoordinatorState) -> dict[str, Any]:
        import uuid

        company_output = (
            state.get("company_output") if state.get("intent") == "multi_company_resume" else None
        )
        out = run_resume_prep_agent(
            db=db,
            user_id=uuid.UUID(state["user_id"]),
            query=state["message"],
            company_context=(company_output or {}).get("company_context") if company_output else None,
            history=state.get("history"),
        )
        return {"resume_output": out}

    def document_node(state: CoordinatorState) -> dict[str, Any]:
        import uuid

        out = run_document_agent(
            db=db,
            user_id=uuid.UUID(state["user_id"]),
            query=state["message"],
            document_id=state.get("active_document_id"),
            history=state.get("history"),
        )
        return {"document_output": out}

    def interview_node(state: CoordinatorState) -> dict[str, Any]:
        import uuid

        out = run_interview_chat_bridge(
            db=db,
            user_id=uuid.UUID(state["user_id"]),
            query=state["message"],
            company_id=state.get("active_company_id"),
            history=state.get("history"),
        )
        return {"interview_output": out}

    def general_placement_node(state: CoordinatorState) -> dict[str, Any]:
        import uuid

        history_lines = format_history_context(state.get("history"), limit=4)
        prompt = (
            f"Recent Conversation:\n{history_lines or 'None'}\n\n"
            f"Student Message: {state['message']}"
        )
        system_instruction = (
            "You are CampusMind's Coordinator Agent. Provide clear, practical, structured guidance for "
            "campus placement preparation (DSA, CS fundamentals, interview tips). Suggest specialized tools "
            "(Company Prep, Resume Analyzer, Document Assistant, Voice Interview Studio) when relevant."
        )
        llm = get_llm_service()
        try:
            resp = llm.generate_text(
                prompt=prompt,
                system_instruction=system_instruction,
                agent_name="coordinator",
                operation="general_placement_answer",
                db=db,
                user_id=uuid.UUID(state["user_id"]),
                temperature=0.35,
                max_output_tokens=1200,
            )
            return {
                "general_output": {"answer": resp.text, "used_llm": True, "citations": []},
            }
        except LLMUnavailableError as exc:
            return {
                "general_output": {
                    "answer": (
                        "I understood your general placement query, but the AI service is currently unavailable.\n\n"
                        f"> **Note:** {exc}\n\n"
                        "Deterministic features—such as structured company queries, PDF extraction/OCR, resume skill parsing, "
                        "and local `faster-whisper` transcription—remain available."
                    ),
                    "used_llm": False,
                    "citations": [],
                }
            }

    def synthesize_node(state: CoordinatorState) -> dict[str, Any]:
        intent = state.get("intent", "general_placement")
        used_llm = bool(state.get("used_llm", False))
        citations: list[dict[str, Any]] = []
        metadata = dict(state.get("metadata") or {})

        if intent == "multi_company_resume":
            comp = state.get("company_output") or {}
            res = state.get("resume_output") or {}
            used_llm = used_llm or bool(comp.get("used_llm")) or bool(res.get("used_llm"))
            citations.extend(comp.get("citations") or [])
            citations.extend(res.get("citations") or [])
            comp_source = comp.get("source", "")
            comp_heading = (
                "Company Knowledge Base Status"
                if comp_source in ("knowledge_base_miss", "knowledge_base_empty")
                else "Company Knowledge Base Insights"
            )
            combined = (
                f"### {comp_heading}\n{comp.get('answer', '')}\n\n"
                f"---\n\n### Resume-Based Eligibility & Comparison\n{res.get('answer', '')}"
            )
            return {
                "final_response": combined,
                "agent_used": "company_prep + resume_prep",
                "used_llm": used_llm,
                "citations": citations,
                "metadata": metadata,
            }

        mapping = [
            ("deterministic_output", "coordinator"),
            ("company_output", "company_prep"),
            ("resume_output", "resume_prep"),
            ("document_output", "pdf_document"),
            ("interview_output", "voice_interview"),
            ("general_output", "coordinator"),
        ]
        for key, agent_label in mapping:
            out = state.get(key)
            if out:
                used_llm = used_llm or bool(out.get("used_llm"))
                citations.extend(out.get("citations") or [])
                if out.get("action"):
                    metadata["action"] = out["action"]
                return {
                    "final_response": out["answer"],
                    "agent_used": agent_label,
                    "used_llm": used_llm,
                    "citations": citations,
                    "metadata": metadata,
                }

        return {
            "final_response": "I was unable to process that request. Please try rephrasing.",
            "agent_used": "coordinator",
            "used_llm": used_llm,
            "citations": [],
            "metadata": metadata,
        }

    def route_edge(state: CoordinatorState) -> str:
        intent = state.get("intent", "general_placement")
        if intent in ("greeting", "help", "math"):
            return "deterministic"
        if intent == "multi_company_resume":
            return "company_then_resume"
        if intent in ("company_prep", "resume_prep", "pdf_document", "voice_interview"):
            return intent
        return "general_placement"

    graph = StateGraph(CoordinatorState)
    graph.add_node("classify_intent", classify_intent_node)
    graph.add_node("deterministic", deterministic_node)
    graph.add_node("company_prep", company_node)
    graph.add_node("resume_prep", resume_node)
    graph.add_node("pdf_document", document_node)
    graph.add_node("voice_interview", interview_node)
    graph.add_node("general_placement", general_placement_node)

    # Combined multi-specialist path (only invokes Company + Resume when explicitly needed)
    graph.add_node("multi_company", company_node)
    graph.add_node("multi_resume", resume_node)

    graph.add_node("synthesize", synthesize_node)

    graph.set_entry_point("classify_intent")
    graph.add_conditional_edges(
        "classify_intent",
        route_edge,
        {
            "deterministic": "deterministic",
            "company_prep": "company_prep",
            "resume_prep": "resume_prep",
            "pdf_document": "pdf_document",
            "voice_interview": "voice_interview",
            "general_placement": "general_placement",
            "company_then_resume": "multi_company",
        },
    )

    graph.add_edge("deterministic", "synthesize")
    graph.add_edge("company_prep", "synthesize")
    graph.add_edge("resume_prep", "synthesize")
    graph.add_edge("pdf_document", "synthesize")
    graph.add_edge("voice_interview", "synthesize")
    graph.add_edge("general_placement", "synthesize")
    graph.add_edge("multi_company", "multi_resume")
    graph.add_edge("multi_resume", "synthesize")
    graph.add_edge("synthesize", END)

    return graph.compile()
