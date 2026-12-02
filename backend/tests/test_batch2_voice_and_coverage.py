"""Focused Batch 2 tests for voice audio/STT handling, cross-student isolation, health, usage, and validation."""

import io
import os
import types
import uuid
import wave
import pytest
from fastapi import HTTPException
import pymupdf

from app.core.config import Settings, get_settings
from app.db.models import LLMUsageRecord, Resume
from app.services import llm_service, voice_service
from app.services.storage_service import delete_stored_file, validate_audio_bytes


def _pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    return doc.tobytes()


def _tiny_wav_bytes() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 1600)
    return buf.getvalue()


def test_voice_service_transcribe_audio_bytes_and_audio_validation(monkeypatch):
    """Verify local faster-whisper wrapper tempfile handling, segment joining, and audio byte validation."""
    captured: dict[str, object] = {}

    class _FakeSegment:
        def __init__(self, text: str):
            self.text = text

    class _FakeModel:
        def transcribe(self, path: str, **kwargs):
            captured["path"] = path
            captured["exists_during_call"] = os.path.exists(path)
            captured["kwargs"] = kwargs
            info = types.SimpleNamespace(language="en", duration=3.25)
            return [
                _FakeSegment("  Atomicity ensures transactions "),
                _FakeSegment("   "),
                _FakeSegment("are all-or-nothing.  "),
            ], info

    monkeypatch.setattr(voice_service, "_get_whisper_model", lambda: _FakeModel())

    wav = _tiny_wav_bytes()
    result = voice_service.transcribe_audio_bytes(wav, suffix=".wav")
    assert captured["exists_during_call"] is True
    assert not os.path.exists(str(captured["path"]))  # temp file cleaned up automatically
    assert captured["kwargs"] == {"beam_size": 5, "vad_filter": True}
    assert result.transcript == "Atomicity ensures transactions are all-or-nothing."
    assert result.language == "en"
    assert result.duration_sec == 3.25

    # Blank segments -> empty transcript
    class _SilentModel:
        def transcribe(self, path: str, **kwargs):
            return [_FakeSegment("   ")], types.SimpleNamespace(language="en", duration=1.0)

    monkeypatch.setattr(voice_service, "_get_whisper_model", lambda: _SilentModel())
    silent = voice_service.transcribe_audio_bytes(wav, suffix=".webm")
    assert silent.transcript == ""

    # validate_audio_bytes checks
    settings = get_settings()
    assert validate_audio_bytes(wav, "clip.wav", settings) == ".wav"
    assert validate_audio_bytes(wav, "clip.unknown_ext", settings) == ".webm"

    with pytest.raises(HTTPException) as empty_exc:
        validate_audio_bytes(b"", "clip.webm", settings)
    assert empty_exc.value.status_code == 400

    tiny_limit = Settings(max_upload_size_mb=0)
    with pytest.raises(HTTPException) as big_exc:
        validate_audio_bytes(wav, "clip.webm", tiny_limit)
    assert big_exc.value.status_code == 413


def test_answer_audio_error_paths_empty_audio_silent_stt_and_missing_question(
    client, created_user_factory, monkeypatch
):
    """Verify HTTP /interviews/{id}/answer-audio handles empty audio, silent STT (422), and missing question (404)."""
    _, student_headers = created_user_factory(role="student", name="Voice Edge Student")
    svc = llm_service.get_llm_service()
    eval_calls = {"count": 0}

    def fake_generate_json(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
        if operation == "generate_questions":
            return (
                {"questions": [{"question_text": "Explain TCP handshake.", "focus_area": "Net", "difficulty": "easy"}]},
                llm_service.LLMResponse(
                    text="{}", model="gemini-2.5-flash", prompt_tokens=20, completion_tokens=15, total_tokens=35, latency_ms=5
                ),
            )
        eval_calls["count"] += 1
        raise AssertionError("Gemini evaluation must not run when audio/question fails")

    monkeypatch.setattr(svc, "generate_json", fake_generate_json)

    sess = client.post(
        "/interviews",
        headers=student_headers,
        json={"category": "technical", "topic": "Networking", "total_questions": 1},
    ).json()
    session_id = sess["id"]
    q_id = sess["questions"][0]["id"]

    # 1. Missing question_id -> 404 before STT
    bad_q = client.post(
        f"/interviews/{session_id}/answer-audio",
        headers=student_headers,
        data={"question_id": str(uuid.uuid4())},
        files={"audio": ("ans.webm", b"fake-audio", "audio/webm")},
    )
    assert bad_q.status_code == 404

    # 2. Empty audio payload -> 400
    empty_audio = client.post(
        f"/interviews/{session_id}/answer-audio",
        headers=student_headers,
        data={"question_id": q_id},
        files={"audio": ("empty.webm", b"", "audio/webm")},
    )
    assert empty_audio.status_code == 400

    # 3. Silent transcription -> 422 and 0 Gemini eval calls
    from app.api.routes import interviews as interviews_route

    monkeypatch.setattr(
        interviews_route,
        "transcribe_audio_bytes",
        lambda data, suffix=".webm": voice_service.TranscriptionResult(
            transcript="", language="en", duration_sec=0.5
        ),
    )
    silent_resp = client.post(
        f"/interviews/{session_id}/answer-audio",
        headers=student_headers,
        data={"question_id": q_id},
        files={"audio": ("silent.webm", b"fake-silent-bytes", "audio/webm")},
    )
    assert silent_resp.status_code == 422
    assert "no speech detected" in silent_resp.json()["detail"].lower()
    assert eval_calls["count"] == 0


def test_cross_student_resource_isolation_across_resumes_documents_and_interviews(
    client, db_session, created_user_factory, monkeypatch
):
    """Verify Student B gets 404 on every endpoint targeting Student A's resume, document, or interview."""
    _, headers_a = created_user_factory(role="student", name="Owner A")
    _, headers_b = created_user_factory(role="student", name="Intruder B")

    svc = llm_service.get_llm_service()

    def fake_generate_json(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
        return (
            {"questions": [{"question_text": "What is REST?", "focus_area": "API", "difficulty": "easy"}]},
            llm_service.LLMResponse(
                text="{}", model="gemini-2.5-flash", prompt_tokens=10, completion_tokens=10, total_tokens=20, latency_ms=5
            ),
        )

    monkeypatch.setattr(svc, "generate_json", fake_generate_json)

    res_up = client.post(
        "/resumes/upload",
        headers=headers_a,
        files={"file": ("owner_resume.pdf", _pdf_bytes("Owner A\nSkills\nPython, SQL"), "application/pdf")},
    )
    assert res_up.status_code == 201
    resume_id = res_up.json()["id"]
    resume_fname = db_session.get(Resume, uuid.UUID(resume_id)).stored_filename

    doc_up = client.post(
        "/documents/upload",
        headers=headers_a,
        data={"title": "Private Notice"},
        files={"file": ("private.pdf", _pdf_bytes("Confidential placement notice."), "application/pdf")},
    )
    assert doc_up.status_code == 201
    doc_id = doc_up.json()["document"]["id"]

    sess = client.post(
        "/interviews",
        headers=headers_a,
        json={"category": "technical", "topic": "APIs", "total_questions": 1},
    ).json()
    sess_id = sess["id"]
    q_id = sess["questions"][0]["id"]

    try:
        # Student B vs Student A Resume
        assert client.get(f"/resumes/{resume_id}", headers=headers_b).status_code == 404
        assert client.post(f"/resumes/{resume_id}/analyze", headers=headers_b).status_code == 404
        assert client.delete(f"/resumes/{resume_id}", headers=headers_b).status_code == 404

        # Student B vs Student A Document
        assert client.get(f"/documents/{doc_id}", headers=headers_b).status_code == 404
        assert client.post(f"/documents/{doc_id}/ask", headers=headers_b, json={"question": "Summary?"}).status_code == 404
        assert client.post(f"/documents/{doc_id}/summarize", headers=headers_b).status_code == 404
        assert client.get(f"/documents/{doc_id}/summary-pdf", headers=headers_b).status_code == 404
        assert client.delete(f"/documents/{doc_id}", headers=headers_b).status_code == 404

        # Student B vs Student A Interview
        assert client.get(f"/interviews/{sess_id}", headers=headers_b).status_code == 404
        assert (
            client.post(
                f"/interviews/{sess_id}/answer-text",
                headers=headers_b,
                json={"question_id": q_id, "transcript": "REST"},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/interviews/{sess_id}/answer-audio",
                headers=headers_b,
                data={"question_id": q_id},
                files={"audio": ("b.webm", b"abc", "audio/webm")},
            ).status_code
            == 404
        )
        assert client.post(f"/interviews/{sess_id}/complete", headers=headers_b).status_code == 404
        assert client.get(f"/interviews/{sess_id}/report-pdf", headers=headers_b).status_code == 404
    finally:
        client.delete(f"/documents/{doc_id}", headers=headers_a)
        delete_stored_file("uploads/resumes", resume_fname, get_settings())


def test_health_usage_summary_deterministic_chat_turns_and_validation(
    client, db_session, created_user_factory
):
    """Verify root/health endpoints, user-vs-admin /usage/summary scoping, math/help turns, and 409/400 validation."""
    user_s, student_headers = created_user_factory(role="student", name="Usage Student")
    user_other, _ = created_user_factory(role="student", name="Usage Other")
    _, admin_headers = created_user_factory(role="admin", name="Usage Admin")

    # 1. Health & root
    root_resp = client.get("/")
    assert root_resp.status_code == 200
    assert root_resp.json()["status"] == "running"

    health_resp = client.get("/health")
    assert health_resp.status_code == 200
    assert health_resp.json()["status"] == "ok"
    assert health_resp.json()["database"]["pgvector_installed"] is True

    # 2. Usage summary (401 unauth, user-scoped student vs global admin)
    assert client.get("/usage/summary").status_code == 401

    rec_s = LLMUsageRecord(
        user_id=user_s.id,
        agent_name="company_prep_agent",
        operation="company_rag_answer",
        model_name="gemini-2.5-flash",
        prompt_tokens=40,
        completion_tokens=20,
        total_tokens=60,
        latency_ms=120,
        success=True,
    )
    rec_o = LLMUsageRecord(
        user_id=user_other.id,
        agent_name="resume_agent",
        operation="analyze_resume",
        model_name="gemini-2.5-flash",
        prompt_tokens=100,
        completion_tokens=50,
        total_tokens=150,
        latency_ms=200,
        success=True,
    )
    db_session.add_all([rec_s, rec_o])
    db_session.commit()

    student_usage = client.get("/usage/summary", headers=student_headers)
    assert student_usage.status_code == 200
    s_data = student_usage.json()
    assert s_data["total_llm_calls"] == 1
    assert s_data["total_tokens"] == 60
    assert s_data["by_agent"][0]["agent_name"] == "company_prep_agent"

    admin_usage = client.get("/usage/summary", headers=admin_headers)
    assert admin_usage.status_code == 200
    assert admin_usage.json()["total_llm_calls"] >= 2
    assert admin_usage.json()["total_tokens"] >= 210

    # 3. Deterministic coordinator help + math turns
    conv_id = client.post("/conversations", headers=student_headers, json={}).json()["id"]
    help_turn = client.post(
        f"/conversations/{conv_id}/messages",
        headers=student_headers,
        json={"content": "help"},
    )
    assert help_turn.status_code == 200
    assert help_turn.json()["assistant_message"]["used_llm"] is False
    assert help_turn.json()["assistant_message"]["agent_used"] == "coordinator"
    assert "How CampusMind Can Help You" in help_turn.json()["assistant_message"]["content"]

    math_turn = client.post(
        f"/conversations/{conv_id}/messages",
        headers=student_headers,
        json={"content": "calculate 15 * 4"},
    )
    assert math_turn.status_code == 200
    assert math_turn.json()["assistant_message"]["used_llm"] is False
    assert "60" in math_turn.json()["assistant_message"]["content"]

    # 4. Duplicate company (409) & non-PDF upload extension (400)
    co_name = f"DupCo_{uuid.uuid4().hex[:6]}"
    created_co = client.post("/companies", headers=admin_headers, json={"name": co_name})
    assert created_co.status_code == 201
    try:
        dup_co = client.post("/companies", headers=admin_headers, json={"name": co_name})
        assert dup_co.status_code == 409

        txt_upload = client.post(
            "/documents/upload",
            headers=student_headers,
            files={"file": ("notes.txt", b"plain text not pdf", "text/plain")},
        )
        assert txt_upload.status_code == 400
    finally:
        client.delete(f"/companies/{created_co.json()['id']}", headers=admin_headers)


def test_groq_client_params_empty_guard_and_sanitized_error_logging(db_session, created_user_factory, caplog):
    from types import SimpleNamespace
    from app.core.config import Settings
    from app.db.models import LLMUsageRecord
    from app.services.llm_service import CentralizedLLMService, LLMUnavailableError

    user, _ = created_user_factory(role="student")
    fake_secret = "gsk_DummySecretKeyForRedactionTest123456"
    cfg = Settings(
        groq_api_key=fake_secret,
        groq_model="openai/gpt-oss-120b",
        groq_reasoning_effort="low",
    )
    svc = CentralizedLLMService(settings=cfg)
    captured_calls: list[dict] = []

    class FakeCompletions:
        def create(self, **kwargs):
            captured_calls.append(kwargs)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='{"intent": "general_placement", "reason": "ok"}'))],
                usage=SimpleNamespace(prompt_tokens=18, completion_tokens=12, total_tokens=30),
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    svc._client = fake_client

    parsed, resp = svc.generate_json(
        prompt="How should I prepare for placements?",
        system_instruction="Classify intent.",
        agent_name="coordinator",
        operation="intent_classification",
        db=db_session,
        user_id=user.id,
        temperature=0.0,
        max_output_tokens=512,
    )
    assert parsed["intent"] == "general_placement"
    assert resp.model == "openai/gpt-oss-120b"
    assert resp.total_tokens == 30
    assert captured_calls[0]["model"] == "openai/gpt-oss-120b"
    assert captured_calls[0]["reasoning_effort"] == "low"
    assert captured_calls[0]["include_reasoning"] is False
    assert captured_calls[0]["max_completion_tokens"] == 512
    assert captured_calls[0]["response_format"] == {"type": "json_object"}
    assert "reasoning_format" not in captured_calls[0]
    assert "max_tokens" not in captured_calls[0]

    # Empty / None content should raise LLMUnavailableError cleanly
    def return_empty(**kwargs):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=None))],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=0, total_tokens=10),
        )

    fake_client.chat.completions.create = return_empty
    try:
        svc.generate_text(
            prompt="Hello",
            system_instruction="Test",
            agent_name="coordinator",
            operation="empty_guard",
            db=db_session,
            user_id=user.id,
        )
        assert False, "Expected LLMUnavailableError for empty content"
    except LLMUnavailableError as exc:
        assert "empty response" in str(exc).lower()

    # API error should log HTTP status/message cleanly while redacting gsk_ secrets
    class FakeAPIStatusError(Exception):
        def __init__(self):
            self.status_code = 429
            self.body = {"error": {"message": f"Rate limit hit for key={fake_secret}", "type": "rate_limit_error"}}
            super().__init__(self.body["error"]["message"])

    def raise_api_error(**kwargs):
        raise FakeAPIStatusError()

    fake_client.chat.completions.create = raise_api_error

    with caplog.at_level("ERROR", logger="app.services.llm_service"):
        try:
            svc.generate_text(
                prompt="Secret resume contents should not be logged",
                system_instruction="Test",
                agent_name="coordinator",
                operation="intent_classification",
                db=db_session,
                user_id=user.id,
            )
            assert False, "Expected LLMUnavailableError"
        except LLMUnavailableError as exc:
            err_str = str(exc)
            assert "429" in err_str
            assert "rate_limit_error" in err_str
            assert fake_secret not in err_str
            assert "Secret resume contents" not in err_str

    assert "coordinator.intent_classification" in caplog.text
    assert "429" in caplog.text
    assert fake_secret not in caplog.text
    assert "Secret resume contents" not in caplog.text

    rec = (
        db_session.query(LLMUsageRecord)
        .filter(LLMUsageRecord.user_id == user.id, LLMUsageRecord.operation == "intent_classification", LLMUsageRecord.success.is_(False))
        .order_by(LLMUsageRecord.created_at.desc())
        .first()
    )
    assert rec is not None
    assert rec.model_name == "openai/gpt-oss-120b"
    assert rec.error_message is not None
    assert "429" in rec.error_message
    assert fake_secret not in rec.error_message


def test_voice_audio_decode_error_handling_and_ffmpeg_fallback(
    client, created_user_factory, monkeypatch
):
    """Verify corrupted audio returns 422/WS error promptly, and primary decode failure falls back cleanly."""
    from types import SimpleNamespace
    import av
    from app.api.routes import interviews as interviews_route

    # Verify installed PyAV supports metadata_errors='ignore' expected by faster-whisper.decode_audio
    wav = _tiny_wav_bytes()
    with av.open(io.BytesIO(wav), mode="r", metadata_errors="ignore") as container:
        assert len(container.streams.audio) == 1

    _, student_headers = created_user_factory(role="student", name="Audio Error Student")
    token = student_headers["Authorization"].split(" ", 1)[1]
    svc = llm_service.get_llm_service()

    def fake_generate_json(*, prompt, system_instruction, agent_name, operation, db=None, user_id=None, **kwargs):
        return (
            {"questions": [{"question_text": "Describe B-Trees.", "focus_area": "DB", "difficulty": "medium"}]},
            llm_service.LLMResponse(
                text="{}", model="openai/gpt-oss-120b", prompt_tokens=10, completion_tokens=10, total_tokens=20, latency_ms=5
            ),
        )

    monkeypatch.setattr(svc, "generate_json", fake_generate_json)
    sess = client.post(
        "/interviews",
        headers=student_headers,
        json={"category": "technical", "topic": "Databases", "total_questions": 1},
    ).json()
    session_id = sess["id"]
    q_id = sess["questions"][0]["id"]

    # 1. Corrupt bytes failing primary decode + ffmpeg fallback -> AudioTranscriptionError -> HTTP 422 & WS error frame
    class _FailingModel:
        def transcribe(self, path: str, **kwargs):
            raise ValueError("corrupt stream")

    monkeypatch.setattr(voice_service, "_get_whisper_model", lambda: _FailingModel())

    corrupt_http = client.post(
        f"/interviews/{session_id}/answer-audio",
        headers=student_headers,
        data={"question_id": q_id},
        files={"audio": ("bad.webm", b"not-a-valid-audio-stream", "audio/webm")},
    )
    assert corrupt_http.status_code == 422
    assert "decoded" in corrupt_http.json()["detail"].lower()

    with client.websocket_connect(f"/interviews/ws/{session_id}?token={token}") as ws:
        ws.send_json({"type": "select_question", "question_id": q_id})
        assert ws.receive_json()["type"] == "ready"
        ws.send_bytes(b"not-a-valid-audio-stream")
        assert ws.receive_json() == {"type": "status", "stage": "transcribing"}
        err_frame = ws.receive_json()
        assert err_frame["type"] == "error"
        assert "decoded" in err_frame["detail"].lower()

    # 2. Primary decode fails on .webm, ffmpeg transcodes to .wav and succeeds
    seen_paths: list[str] = []

    class _FallbackRecoverModel:
        def transcribe(self, path: str, **kwargs):
            seen_paths.append(path)
            if path.endswith(".webm"):
                raise RuntimeError("Simulated WebM container glitch")
            return [SimpleNamespace(text="Indexes speed up lookups.")], SimpleNamespace(language="en", duration=1.0)

    monkeypatch.setattr(voice_service, "_get_whisper_model", lambda: _FallbackRecoverModel())
    recovered = voice_service.transcribe_audio_bytes(wav, suffix=".webm")
    assert len(seen_paths) == 2
    assert seen_paths[0].endswith(".webm") and seen_paths[1].endswith(".wav")
    assert recovered.transcript == "Indexes speed up lookups."
    assert not any(os.path.exists(p) for p in seen_paths)
