"""Tests for deterministic intent routing, arithmetic, and resume parsing (0 LLM calls)."""

from app.agents.intent_router import route_intent
from app.utils.text_parsers import parse_resume_deterministically, safe_eval_arithmetic


def test_safe_eval_arithmetic():
    assert safe_eval_arithmetic("25 * 4") == 100.0
    assert safe_eval_arithmetic("(8.5 - 0.75) * 10") == 77.5
    assert safe_eval_arithmetic("10 / 0") is None
    assert safe_eval_arithmetic("import os") is None


def test_deterministic_resume_parser():
    sample = (
        "Aarav Sharma\n"
        "aarav@example.edu | +91 9876543210 | github.com/aarav\n\n"
        "Education\nB.Tech Computer Science, CGPA 8.7\n\n"
        "Technical Skills\nPython, FastAPI, React, PostgreSQL, Docker, LangGraph\n\n"
        "Projects\nCampusMind Placement Platform built with FastAPI and pgvector\n"
    )
    parsed = parse_resume_deterministically(sample)
    assert "Python" in parsed["skills"]
    assert "FastAPI" in parsed["skills"]
    assert "PostgreSQL" in parsed["skills"]
    assert "education" in parsed["sections"]
    assert "projects" in parsed["sections"]
    assert "experience" in parsed["missing_sections"]
    assert parsed["contact_checks"]["has_email"] is True
    assert parsed["contact_checks"]["has_github_or_linkedin"] is True


def test_deterministic_intent_routing(db_session, created_user_factory):
    user, _ = created_user_factory()

    d1 = route_intent(db=db_session, user_id=user.id, message="Hello!")
    assert d1.intent == "greeting"
    assert d1.used_llm is False

    d2 = route_intent(db=db_session, user_id=user.id, message="calculate 120 * 12")
    assert d2.intent == "math"
    assert d2.math_result == 1440.0
    assert d2.used_llm is False

    d3 = route_intent(db=db_session, user_id=user.id, message="Start a voice mock interview")
    assert d3.intent == "voice_interview"
    assert d3.used_llm is False

    d4 = route_intent(db=db_session, user_id=user.id, message="What skills are on my resume?")
    assert d4.intent == "resume_prep"
    assert d4.used_llm is False

    d5 = route_intent(db=db_session, user_id=user.id, message="Summarize this uploaded pdf document")
    assert d5.intent == "pdf_document"
    assert d5.used_llm is False


def test_combined_help_identity_routing_and_classifier_token_budget(db_session, created_user_factory, monkeypatch):
    user, _ = created_user_factory()

    for phrase in (
        "Who are you and what can you help with?",
        "What can you help me with?",
        "How can you help?",
    ):
        decision = route_intent(db=db_session, user_id=user.id, message=phrase)
        assert decision.intent == "help"
        assert decision.target_agents == ["coordinator"]
        assert decision.used_llm is False

    # Ambiguous query should use Gemini classification with raised 512-token budget
    from app.services import llm_service

    captured: dict = {}

    def fake_generate_json(**kwargs):
        captured.update(kwargs)
        return (
            {"intent": "general_placement", "reason": "general prep"},
            llm_service.LLMResponse(
                text='{"intent": "general_placement"}',
                model="openai/gpt-oss-120b",
                prompt_tokens=10,
                completion_tokens=10,
                total_tokens=20,
                latency_ms=5,
            ),
        )

    monkeypatch.setattr(llm_service.get_llm_service(), "generate_json", fake_generate_json)
    ambiguous = route_intent(
        db=db_session,
        user_id=user.id,
        message="How should I balance college exams and placement coding practice?",
    )
    assert ambiguous.intent == "general_placement"
    assert ambiguous.used_llm is True
    assert captured.get("max_output_tokens") == 512
