"""
Focused tests for A1 fix: Company Preparation Agent KB-miss guard.

Covers the four verification scenarios:
1. Unlisted company mentioned without selecting a company in the UI.
2. Existing company query retrieves ONLY that company's indexed documents.
3. Generic placement-preparation queries without a company name are preserved.
4. Unlisted company query when KB already contains indexed documents from other companies
   returns a KB miss with 0 citations and 0 LLM calls.

Additionally tests case-insensitive and phrasing coverage for
``extract_unlisted_company_candidate``.
"""

import hashlib
import re
import uuid

from app.agents.company_agent import run_company_prep_agent
from app.db.models import Company, CompanyRecruitmentInfo, Document, DocumentChunk
from app.services import llm_service
from app.services.embedding_service import embed_texts
from app.utils.company_matching import extract_unlisted_company_candidate


def _make_company(
    db_session,
    *,
    name: str,
    with_role: bool = False,
    doc_text: str | None = None,
) -> Company:
    """Insert a Company (and optional structured role / indexed KB document) and flush."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    company = Company(
        id=uuid.uuid4(),
        name=name,
        slug=slug,
        industry="Software",
        description=f"Test company {name}",
    )
    db_session.add(company)
    db_session.flush()

    if with_role:
        info = CompanyRecruitmentInfo(
            id=uuid.uuid4(),
            company_id=company.id,
            job_role="Software Engineer",
            package_lpa="12 LPA",
            min_cgpa=7.5,
            allowed_branches=["CSE", "IT"],
            selection_rounds=["OA", "Technical", "HR"],
        )
        db_session.add(info)
        db_session.flush()

    if doc_text:
        doc = Document(
            id=uuid.uuid4(),
            owner_id=None,
            company_id=company.id,
            scope="company_kb",
            title=f"{name} Placement Brochure",
            original_filename=f"{slug}.pdf",
            stored_filename=f"{uuid.uuid4().hex}.pdf",
            mime_type="application/pdf",
            file_size_bytes=1024,
            sha256_hash=hashlib.sha256(doc_text.encode("utf-8")).hexdigest(),
            page_count=1,
            ocr_used=False,
            extracted_text=doc_text,
            processing_status="indexed",
        )
        db_session.add(doc)
        db_session.flush()

        vec = embed_texts([doc_text])[0]
        chunk = DocumentChunk(
            id=uuid.uuid4(),
            document_id=doc.id,
            chunk_index=0,
            page_number=1,
            section_title="Overview",
            content=doc_text,
            embedding=vec,
            metadata_json={"source": "test"},
        )
        db_session.add(chunk)
        db_session.flush()

    return company


def test_unlisted_company_without_ui_selection_returns_kb_miss_no_llm(
    db_session, created_user_factory, monkeypatch
):
    """
    Scenario 1: Unlisted company named explicitly without selecting a company in UI
    returns source='knowledge_base_miss', 0 citations, and 0 Gemini calls.
    """
    user, _ = created_user_factory()
    svc = llm_service.get_llm_service()
    llm_calls = {"count": 0}

    def spy_generate_text(**kwargs):
        llm_calls["count"] += 1
        raise AssertionError("Gemini should not be called for an unlisted company KB miss")

    monkeypatch.setattr(svc, "generate_text", spy_generate_text)

    for query in (
        "Tell me about the selection process at Google",
        "what is the package at netflix?",
        "What is Zomato's package?",
    ):
        result = run_company_prep_agent(
            db=db_session,
            user_id=user.id,
            query=query,
            company_id=None,
        )
        assert result["source"] == "knowledge_base_miss", f"Failed for query: {query}"
        assert result["used_llm"] is False
        assert result["citations"] == []
        assert "knowledge base" in result["answer"].lower()

    assert llm_calls["count"] == 0


def test_existing_company_query_retrieves_only_that_company_documents(
    db_session, created_user_factory, monkeypatch
):
    """
    Scenario 2: Querying an existing KB company (case-insensitively or via company_id)
    retrieves ONLY that company's indexed PDF chunks and never mixes other companies.
    """
    user, _ = created_user_factory()
    suffix = uuid.uuid4().hex[:6]
    target_name = f"TargetAlpha_{suffix}"
    other_name = f"OtherBeta_{suffix}"

    target_co = _make_company(
        db_session,
        name=target_name,
        doc_text=(
            f"{target_name} Campus Recruitment Brochure: Online Coding Test on Graph Algorithms "
            "followed by System Design and HR round. CTC package is 18 LPA."
        ),
    )
    other_co = _make_company(
        db_session,
        name=other_name,
        doc_text=(
            f"{other_name} Campus Recruitment Brochure: Online Coding Test, Technical Interview, "
            "and HR round. CTC package is 9 LPA."
        ),
    )
    db_session.commit()

    captured_prompts: list[str] = []
    svc = llm_service.get_llm_service()

    def fake_generate_text(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
        captured_prompts.append(prompt)
        return llm_service.LLMResponse(
            text=f"Based on [Source 1], {target_name} includes Graph Algorithms and offers 18 LPA.",
            model="gemini-2.5-flash",
            prompt_tokens=60,
            completion_tokens=20,
            total_tokens=80,
            latency_ms=8,
        )

    monkeypatch.setattr(svc, "generate_text", fake_generate_text)

    try:
        # Case-insensitive company name in query with no company_id selected in UI
        res_by_name = run_company_prep_agent(
            db=db_session,
            user_id=user.id,
            query=f"How should I prepare for {target_name.lower()} coding and technical interview?",
            company_id=None,
        )
        assert res_by_name["source"] == "rag_plus_llm"
        assert res_by_name["used_llm"] is True
        assert len(res_by_name["citations"]) >= 1
        assert all(c["company_name"] == target_name for c in res_by_name["citations"])
        assert all(other_name not in c["excerpt"] for c in res_by_name["citations"])
        assert target_name in captured_prompts[-1]
        assert other_name not in captured_prompts[-1]

        # Explicit company_id selection in UI
        res_by_id = run_company_prep_agent(
            db=db_session,
            user_id=user.id,
            query="Explain the selection pattern and preparation tips from the brochure",
            company_id=str(target_co.id),
        )
        assert res_by_id["source"] == "rag_plus_llm"
        assert len(res_by_id["citations"]) >= 1
        assert all(c["company_name"] == target_name for c in res_by_id["citations"])
        assert other_name not in captured_prompts[-1]
    finally:
        db_session.delete(target_co)
        db_session.delete(other_co)
        db_session.commit()


def test_generic_placement_queries_not_blocked_as_kb_miss(
    db_session, created_user_factory, monkeypatch
):
    """
    Scenario 3: Generic placement-preparation queries with no company name must NOT
    be misclassified as an unlisted company KB miss.
    """
    user, _ = created_user_factory()
    svc = llm_service.get_llm_service()

    def fake_generate_text(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
        return llm_service.LLMResponse(
            text="Standard placement preparation covers DSA, CS fundamentals, and HR behavioral questions.",
            model="gemini-2.5-flash",
            prompt_tokens=40,
            completion_tokens=20,
            total_tokens=60,
            latency_ms=5,
        )

    monkeypatch.setattr(svc, "generate_text", fake_generate_text)

    generic_queries = (
        "What are the common selection rounds in campus placements?",
        "How should I prepare for coding rounds?",
        "Tips for online assessment and aptitude test?",
        "What is the salary package for freshers?",
        "How to prepare for software engineer interviews?",
    )
    for query in generic_queries:
        # Ensure extract_unlisted_company_candidate itself treats them as generic
        assert extract_unlisted_company_candidate(query) is None, (
            f"False positive unlisted company detected for generic query: {query}"
        )
        result = run_company_prep_agent(
            db=db_session,
            user_id=user.id,
            query=query,
            company_id=None,
        )
        assert result["source"] != "knowledge_base_miss", (
            f"Generic placement query falsely blocked as KB miss: {query}"
        )
        assert isinstance(result["answer"], str) and len(result["answer"]) > 0


def test_unlisted_company_does_not_retrieve_or_cite_other_company_documents(
    db_session, created_user_factory, monkeypatch
):
    """
    Scenario 4: Even when indexed PDF documents from other companies strongly match
    the query terms ('recruitment process', 'package', 'selection rounds'), asking about
    an unlisted company must return knowledge_base_miss with 0 citations and 0 LLM calls.
    """
    user, _ = created_user_factory()
    suffix = uuid.uuid4().hex[:6]
    co1 = _make_company(
        db_session,
        name=f"InfraCorp_{suffix}",
        with_role=True,
        doc_text=(
            f"InfraCorp_{suffix} recruitment process includes Online Assessment, Technical Interview, "
            "and HR selection rounds. Package is 14 LPA with 7.0 CGPA cutoff."
        ),
    )
    co2 = _make_company(
        db_session,
        name=f"DataSystems_{suffix}",
        with_role=True,
        doc_text=(
            f"DataSystems_{suffix} hiring process consists of coding rounds and system design. "
            "Salary package is 16 LPA for CSE and IT branches."
        ),
    )
    db_session.commit()

    svc = llm_service.get_llm_service()
    llm_calls = {"count": 0}

    def spy_generate_text(**kwargs):
        llm_calls["count"] += 1
        raise AssertionError("Gemini must not be invoked when named company is absent from KB")

    monkeypatch.setattr(svc, "generate_text", spy_generate_text)

    try:
        for query in (
            "Explain the recruitment process at UnlistedCorpXYZ",
            "what is the package and hiring process at stripe?",
            "UnlistedStartup99 selection rounds and CTC",
        ):
            result = run_company_prep_agent(
                db=db_session,
                user_id=user.id,
                query=query,
                company_id=None,
            )
            assert result["source"] == "knowledge_base_miss", f"Failed for: {query}"
            assert result["used_llm"] is False
            assert result["citations"] == [], (
                f"Unrelated citations returned for unlisted company query: {query}"
            )
            assert co1.name not in result["answer"]
            assert co2.name not in result["answer"]

        assert llm_calls["count"] == 0
    finally:
        db_session.delete(co1)
        db_session.delete(co2)
        db_session.commit()


class TestExtractUnlistedCompanyCandidate:
    """Unit tests for case-insensitive unlisted company detection."""

    def test_uppercase_and_mixed_case_company_detected(self):
        assert extract_unlisted_company_candidate("Start a mock interview for Google") == "Google"
        assert extract_unlisted_company_candidate("Tell me about IBM") == "IBM"
        assert extract_unlisted_company_candidate("prepare for Adobe technical round") == "Adobe"

    def test_lowercase_company_detected(self):
        assert extract_unlisted_company_candidate("tell me about hiring at amazon") == "Amazon"
        assert extract_unlisted_company_candidate("package at google") == "Google"
        assert extract_unlisted_company_candidate("eligibility criteria of stripe") == "Stripe"

    def test_subject_before_keyword_and_possessive_detected(self):
        assert extract_unlisted_company_candidate("What is Google's package?") == "Google"
        assert extract_unlisted_company_candidate("Amazon hiring process") == "Amazon"
        assert extract_unlisted_company_candidate("nvidia cgpa cutoff") == "Nvidia"
        assert extract_unlisted_company_candidate("Does Netflix hire freshers?") == "Netflix"

    def test_preposition_regarding_and_multiword_company(self):
        assert extract_unlisted_company_candidate("any info regarding Flipkart placement?") == "Flipkart"
        result = extract_unlisted_company_candidate("prepare for Tata Consultancy Services interview")
        assert result == "Tata Consultancy Services"

    def test_generic_queries_and_numbers_return_none(self):
        for generic_query in (
            "What are common coding round questions?",
            "Start a mock interview for Technical",
            "How should I prepare for coding rounds?",
            "Tips for online assessment",
            "What is the salary package for freshers?",
            "Minimum CGPA of 7.5 eligibility",
            "Prepare for software engineer role",
        ):
            assert extract_unlisted_company_candidate(generic_query) is None, (
                f"Expected None for generic query: {generic_query}"
            )
