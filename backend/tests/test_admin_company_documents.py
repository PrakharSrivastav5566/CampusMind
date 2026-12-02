"""Integration tests for Admin Company Knowledge Base PDF Management & pgvector RAG lifecycle."""

import uuid
import pymupdf

from app.services import llm_service


def _pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    return doc.tobytes()


def test_admin_company_pdf_lifecycle_and_rbac(client, created_user_factory, monkeypatch):
    _, student_headers = created_user_factory(role="student", name="Student User")
    _, admin_headers = created_user_factory(role="admin", name="Admin User")

    # Mock Gemini so Company Prep Agent answers deterministically over real pgvector retrieved chunks
    svc = llm_service.get_llm_service()

    def fake_generate_text(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
        return llm_service.LLMResponse(
            text=f"RAG Grounded Answer based on retrieved excerpts: {prompt[:160]}",
            model="gemini-2.5-flash",
            prompt_tokens=30,
            completion_tokens=15,
            total_tokens=45,
            latency_ms=5,
        )

    monkeypatch.setattr(svc, "generate_text", fake_generate_text)

    # Create two companies
    c1_resp = client.post(
        "/companies",
        headers=admin_headers,
        json={"name": f"AlphaCorp_{uuid.uuid4().hex[:6]}", "industry": "Cloud"},
    )
    assert c1_resp.status_code == 201
    c1 = c1_resp.json()

    c2_resp = client.post(
        "/companies",
        headers=admin_headers,
        json={"name": f"BetaSys_{uuid.uuid4().hex[:6]}", "industry": "Systems"},
    )
    assert c2_resp.status_code == 201
    c2 = c2_resp.json()

    try:
        # 1. RBAC: Student cannot access admin document endpoints
        assert client.get("/companies/admin/documents", headers=student_headers).status_code == 403

        pdf_v1 = _pdf_bytes(
            "AlphaCorp Campus Placement Brochure 2026.\n"
            "Technical interview focuses on Distributed Systems, Kubernetes, and PostgreSQL indexing."
        )

        # 2. Admin upload + associate with Company 1
        up_resp = client.post(
            "/companies/admin/documents",
            headers=admin_headers,
            data={"company_id": c1["id"], "title": "Alpha Brochure v1"},
            files={"file": ("alpha_v1.pdf", pdf_v1, "application/pdf")},
        )
        assert up_resp.status_code == 201
        doc = up_resp.json()
        doc_id = doc["id"]
        assert doc["company_id"] == c1["id"]
        assert doc["processing_status"] == "indexed"
        assert doc["chunk_count"] >= 1
        assert doc["page_count"] == 1

        # 3. View list, single status, and download original stored PDF
        list_resp = client.get(
            f"/companies/admin/documents?company_id={c1['id']}",
            headers=admin_headers,
        )
        assert list_resp.status_code == 200
        assert any(d["id"] == doc_id for d in list_resp.json())

        status_resp = client.get(f"/companies/admin/documents/{doc_id}", headers=admin_headers)
        assert status_resp.status_code == 200
        assert status_resp.json()["processing_status"] == "indexed"

        dl_resp = client.get(f"/companies/admin/documents/{doc_id}/download", headers=admin_headers)
        assert dl_resp.status_code == 200
        assert dl_resp.content.startswith(b"%PDF-")

        # Student asks Company Prep Agent for Company 1 -> retrieves uploaded brochure chunks
        ask1 = client.post(
            f"/companies/{c1['id']}/ask",
            headers=student_headers,
            json={"question": "How should I prepare for Distributed Systems and Kubernetes rounds?"},
        )
        assert ask1.status_code == 200
        assert len(ask1.json()["citations"]) >= 1
        assert ask1.json()["citations"][0]["document_id"] == doc_id

        # 4. Re-associate document to Company 2 & rename
        patch_resp = client.patch(
            f"/companies/admin/documents/{doc_id}",
            headers=admin_headers,
            json={"title": "Beta Systems Guide", "company_id": c2["id"]},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["title"] == "Beta Systems Guide"
        assert patch_resp.json()["company_id"] == c2["id"]

        # Verify Company 2 RAG now retrieves this document
        ask2 = client.post(
            f"/companies/{c2['id']}/ask",
            headers=student_headers,
            json={"question": "Explain PostgreSQL indexing prep topics."},
        )
        assert ask2.status_code == 200
        assert len(ask2.json()["citations"]) >= 1
        assert ask2.json()["citations"][0]["company_name"] == c2["name"]

        # 5. Replace PDF content with updated brochure
        pdf_v2 = _pdf_bytes(
            "BetaSys Updated Interview Guide 2027.\n"
            "Focus topics: Rust concurrency, Graph Algorithms, and Low-Latency Networking."
        )
        put_resp = client.put(
            f"/companies/admin/documents/{doc_id}",
            headers=admin_headers,
            files={"file": ("beta_v2.pdf", pdf_v2, "application/pdf")},
        )
        assert put_resp.status_code == 200
        replaced = put_resp.json()
        assert replaced["original_filename"] == "beta_v2.pdf"
        assert replaced["processing_status"] == "indexed"
        assert replaced["sha256_hash"] != doc["sha256_hash"]

        ask_v2 = client.post(
            f"/companies/{c2['id']}/ask",
            headers=student_headers,
            json={"question": "What are the Rust concurrency and Graph Algorithms topics?"},
        )
        assert ask_v2.status_code == 200
        assert "Rust concurrency" in ask_v2.json()["citations"][0]["excerpt"]

        # 6. Reprocess stored PDF
        reproc = client.post(f"/companies/admin/documents/{doc_id}/reprocess", headers=admin_headers)
        assert reproc.status_code == 200
        assert reproc.json()["processing_status"] == "indexed"
        assert reproc.json()["chunk_count"] >= 1

        # 7. Delete document & verify cleanup
        del_resp = client.delete(f"/companies/admin/documents/{doc_id}", headers=admin_headers)
        assert del_resp.status_code == 204
        assert client.get(f"/companies/admin/documents/{doc_id}", headers=admin_headers).status_code == 404

        # 8. Background indexing workflow (pending -> indexed via BackgroundTasks)
        bg_pdf = _pdf_bytes("AlphaCorp Background Indexing Verification 2026: System Design & SQL rounds.")
        bg_resp = client.post(
            "/companies/admin/documents",
            headers=admin_headers,
            data={"company_id": c1["id"], "title": "Alpha Background PDF", "background": "true"},
            files={"file": ("alpha_bg.pdf", bg_pdf, "application/pdf")},
        )
        assert bg_resp.status_code == 201
        bg_id = bg_resp.json()["id"]
        assert bg_resp.json()["processing_status"] == "pending"

        # After TestClient completes BackgroundTasks, polling status reports indexed + chunks
        polled = client.get(f"/companies/admin/documents/{bg_id}", headers=admin_headers)
        assert polled.status_code == 200
        assert polled.json()["processing_status"] == "indexed"
        assert polled.json()["chunk_count"] >= 1
        client.delete(f"/companies/admin/documents/{bg_id}", headers=admin_headers)
    finally:
        client.delete(f"/companies/{c1['id']}", headers=admin_headers)
        client.delete(f"/companies/{c2['id']}", headers=admin_headers)
