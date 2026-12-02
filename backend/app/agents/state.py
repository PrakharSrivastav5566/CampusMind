"""LangGraph Coordinator shared state definition."""

from typing import Any, TypedDict


class CoordinatorState(TypedDict, total=False):
    """Typed state flowing through the CampusMind LangGraph workflow."""

    user_id: str
    user_name: str
    conversation_id: str
    message: str
    history: list[dict[str, str]]
    active_company_id: str | None
    active_document_id: str | None

    # Routing decisions
    intent: str
    target_agents: list[str]
    routing_reason: str
    used_llm: bool

    # Specialist outputs
    deterministic_output: dict[str, Any] | None
    company_output: dict[str, Any] | None
    resume_output: dict[str, Any] | None
    document_output: dict[str, Any] | None
    interview_output: dict[str, Any] | None
    general_output: dict[str, Any] | None

    # Final synthesized payload
    final_response: str
    agent_used: str
    citations: list[dict[str, Any]]
    metadata: dict[str, Any]
