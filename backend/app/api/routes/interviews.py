"""Voice Interview Agent routes (session lifecycle, faster-whisper audio + WebSocket + text fallback, PDF report)."""

import asyncio
import io
import json
import uuid
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import StreamingResponse
import jwt
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.agents.interview_agent import (
    CompanyNotInKnowledgeBaseError,
    ResumeNotAvailableError,
    evaluate_interview_answer,
    finalize_interview_session,
    start_interview_session,
)
from app.api.deps import get_current_user
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.security import decode_access_token
from app.db.models import InterviewQuestion, InterviewResponse, InterviewSession, User
from app.db.session import SessionLocal, get_db
from app.schemas.interview import (
    InterviewAnswerSubmitResult,
    InterviewEvaluationResponse,
    InterviewQuestionResponse,
    InterviewSessionResponse,
    InterviewStartRequest,
    InterviewTextAnswerRequest,
)
from app.services.llm_service import LLMUnavailableError
from app.services.pdf_generator import generate_interview_report_pdf
from app.services.storage_service import validate_audio_bytes
from app.services.voice_service import AudioTranscriptionError, transcribe_audio_bytes

logger = get_logger(__name__)
router = APIRouter(prefix="/interviews", tags=["interviews"])


def _get_owned_session(db: Session, session_id: uuid.UUID, user_id: uuid.UUID) -> InterviewSession:
    session = db.execute(
        select(InterviewSession)
        .options(
            selectinload(InterviewSession.questions)
            .selectinload(InterviewQuestion.response)
            .selectinload(InterviewResponse.evaluation)
        )
        .where(InterviewSession.id == session_id, InterviewSession.user_id == user_id)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interview session not found.")
    return session


def _build_submit_result(
    db: Session,
    session: InterviewSession,
    question: InterviewQuestion,
    transcript: str,
    input_mode: str,
    duration_sec: float | None = None,
) -> InterviewAnswerSubmitResult:
    response, evaluation = evaluate_interview_answer(
        db=db,
        session=session,
        question=question,
        transcript=transcript,
        input_mode=input_mode,
        audio_duration_sec=duration_sec,
    )

    refreshed = _get_owned_session(db, session.id, session.user_id)
    next_q = next((q for q in refreshed.questions if q.response is None), None)
    final_report = None
    if next_q is None:
        final_report = finalize_interview_session(
            db=db, session_id=session.id, user_id=session.user_id
        )
        refreshed = _get_owned_session(db, session.id, session.user_id)

    return InterviewAnswerSubmitResult(
        transcript=response.transcript,
        input_mode=response.input_mode,
        evaluation=InterviewEvaluationResponse.model_validate(evaluation),
        next_question=InterviewQuestionResponse.model_validate(next_q) if next_q else None,
        session_status=refreshed.status,
        final_report=final_report,
    )


@router.post("", response_model=InterviewSessionResponse, status_code=status.HTTP_201_CREATED)
def create_interview(
    payload: InterviewStartRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InterviewSessionResponse:
    """Start a new mock interview session with generated questions."""
    try:
        session, _ = start_interview_session(
            db=db,
            user_id=current_user.id,
            category=payload.category,
            topic=payload.topic,
            company_name=payload.company_name,
            resume_id=payload.resume_id,
            total_questions=payload.total_questions,
        )
    except CompanyNotInKnowledgeBaseError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ResumeNotAvailableError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    except LLMUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    return InterviewSessionResponse.model_validate(session)


@router.get("", response_model=list[InterviewSessionResponse])
def list_interviews(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[InterviewSessionResponse]:
    """List current user's mock interview sessions."""
    rows = (
        db.execute(
            select(InterviewSession)
            .options(
                selectinload(InterviewSession.questions)
                .selectinload(InterviewQuestion.response)
                .selectinload(InterviewResponse.evaluation)
            )
            .where(InterviewSession.user_id == current_user.id)
            .order_by(InterviewSession.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [InterviewSessionResponse.model_validate(r) for r in rows]


@router.get("/{session_id}", response_model=InterviewSessionResponse)
def get_interview(
    session_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InterviewSessionResponse:
    """Get full details for an owned interview session."""
    return InterviewSessionResponse.model_validate(
        _get_owned_session(db, session_id, current_user.id)
    )


def _validate_session_question_sync(
    db: Session,
    session_id: uuid.UUID,
    user_id: uuid.UUID,
    question_id: uuid.UUID,
) -> None:
    """Verify interview session ownership and question existence in a worker thread."""
    session = _get_owned_session(db, session_id, user_id)
    question = next((q for q in session.questions if q.id == question_id), None)
    if question is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question not found.")


def _submit_answer_by_ids_sync(
    db: Session,
    session_id: uuid.UUID,
    user_id: uuid.UUID,
    question_id: uuid.UUID,
    transcript: str,
    input_mode: str,
    duration_sec: float | None = None,
) -> InterviewAnswerSubmitResult | None:
    """Load session/question, evaluate answer with Groq LLM, and finalize session in a worker thread."""
    session = _get_owned_session(db, session_id, user_id)
    question = next((q for q in session.questions if q.id == question_id), None)
    if question is None:
        return None
    return _build_submit_result(
        db, session, question, transcript, input_mode, duration_sec
    )


def _verify_ws_session_sync(session_id: uuid.UUID, user_id: uuid.UUID) -> tuple[bool, str]:
    """Verify WebSocket session ownership and active status before accepting the connection."""
    with SessionLocal() as db:
        session = db.execute(
            select(InterviewSession.id, InterviewSession.status).where(
                InterviewSession.id == session_id,
                InterviewSession.user_id == user_id,
            )
        ).first()
        if session is None:
            return False, "Interview session not found."
        if session.status == "completed":
            return False, "Interview session is already completed."
        return True, ""


def _resolve_ws_audio_question_sync(
    session_id: uuid.UUID,
    user_id: uuid.UUID,
    pending_question_id: uuid.UUID | None,
) -> tuple[uuid.UUID | None, str | None]:
    """Resolve the active target question ID for an incoming WebSocket audio frame."""
    with SessionLocal() as db:
        session = db.execute(
            select(InterviewSession)
            .options(selectinload(InterviewSession.questions).selectinload(InterviewQuestion.response))
            .where(InterviewSession.id == session_id, InterviewSession.user_id == user_id)
        ).scalar_one_or_none()
        if session is None:
            return None, "Interview session not found."
        if session.status == "completed":
            return None, "Interview session is already completed."
        question = (
            next((q for q in session.questions if q.id == pending_question_id), None)
            if pending_question_id
            else next((q for q in session.questions if q.response is None), None)
        )
        if question is None:
            return None, "No active question."
        if question.response is not None:
            return None, "Question has already been answered."
        return question.id, None


def _handle_ws_answer_sync(
    session_id: uuid.UUID,
    user_id: uuid.UUID,
    question_id: uuid.UUID,
    transcript: str,
    input_mode: str,
    duration_sec: float | None = None,
) -> tuple[InterviewAnswerSubmitResult | None, str | None]:
    """Evaluate a WebSocket text or transcribed voice answer using an isolated DB session."""
    with SessionLocal() as db:
        session = db.execute(
            select(InterviewSession)
            .options(
                selectinload(InterviewSession.questions)
                .selectinload(InterviewQuestion.response)
                .selectinload(InterviewResponse.evaluation)
            )
            .where(InterviewSession.id == session_id, InterviewSession.user_id == user_id)
        ).scalar_one_or_none()
        if session is None:
            return None, "Interview session not found."
        if session.status == "completed":
            return None, "Interview session is already completed."
        question = next((q for q in session.questions if q.id == question_id), None)
        if question is None:
            return None, "Question not found."
        if question.response is not None:
            return None, "Question has already been answered."
        result = _build_submit_result(
            db, session, question, transcript, input_mode, duration_sec
        )
        return result, None


@router.post("/{session_id}/answer-audio", response_model=InterviewAnswerSubmitResult)
async def submit_audio_answer(
    session_id: uuid.UUID,
    question_id: uuid.UUID = Form(...),
    audio: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> InterviewAnswerSubmitResult:
    """Transcribe spoken audio via local faster-whisper and evaluate with Groq LLM."""
    await asyncio.to_thread(
        _validate_session_question_sync, db, session_id, current_user.id, question_id
    )

    audio_bytes = await audio.read()
    suffix = validate_audio_bytes(audio_bytes, audio.filename, settings)
    try:
        stt = await asyncio.to_thread(transcribe_audio_bytes, audio_bytes, suffix=suffix)
    except AudioTranscriptionError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    if not stt.transcript:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No speech detected in audio recording. Please speak clearly or use text fallback.",
        )

    try:
        result = await asyncio.to_thread(
            _submit_answer_by_ids_sync,
            db,
            session_id,
            current_user.id,
            question_id,
            stt.transcript,
            "voice",
            stt.duration_sec,
        )
    except LLMUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))

    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question not found.")
    return result


@router.post("/{session_id}/answer-text", response_model=InterviewAnswerSubmitResult)
def submit_text_answer(
    session_id: uuid.UUID,
    payload: InterviewTextAnswerRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InterviewAnswerSubmitResult:
    """Text-based fallback answer submission when microphone/audio is unavailable."""
    session = _get_owned_session(db, session_id, current_user.id)
    question = next((q for q in session.questions if q.id == payload.question_id), None)
    if question is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question not found.")

    try:
        return _build_submit_result(db, session, question, payload.transcript, "text", None)
    except LLMUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


@router.post("/{session_id}/complete")
def complete_interview(
    session_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Finalize interview session and generate final assessment report."""
    _get_owned_session(db, session_id, current_user.id)
    return finalize_interview_session(db=db, session_id=session_id, user_id=current_user.id)


@router.get("/{session_id}/report-pdf")
def download_interview_report_pdf(
    session_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> StreamingResponse:
    """Download final mock interview assessment report as a ReportLab PDF."""
    session = _get_owned_session(db, session_id, current_user.id)
    report = session.final_report_json or finalize_interview_session(
        db=db, session_id=session.id, user_id=current_user.id
    )
    pdf_bytes = generate_interview_report_pdf(report)
    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="interview_report_{session.id.hex[:8]}.pdf"'},
    )


@router.websocket("/ws/{session_id}")
async def interview_websocket(
    websocket: WebSocket,
    session_id: uuid.UUID,
    token: str = Query(...),
) -> None:
    """Real-time WebSocket endpoint for streaming recorded voice answers during an interview."""
    settings = get_settings()
    try:
        payload = decode_access_token(token, settings)
        user_id = uuid.UUID(str(payload.get("sub")))
    except (jwt.PyJWTError, ValueError):
        await websocket.close(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Invalid or expired authentication token.",
        )
        return

    ok, close_reason = await asyncio.to_thread(_verify_ws_session_sync, session_id, user_id)
    if not ok:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=close_reason)
        return

    await websocket.accept()
    try:
        pending_question_id: uuid.UUID | None = None

        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            if msg.get("text"):
                try:
                    data = json.loads(msg["text"])
                    msg_type = data.get("type")
                except (json.JSONDecodeError, TypeError, AttributeError):
                    await websocket.send_json({"type": "error", "detail": "Invalid JSON message."})
                    continue

                if msg_type == "select_question":
                    try:
                        pending_question_id = uuid.UUID(str(data["question_id"]))
                    except (KeyError, ValueError, TypeError):
                        await websocket.send_json({"type": "error", "detail": "Invalid question_id."})
                        continue
                    await websocket.send_json({"type": "ready", "question_id": str(pending_question_id)})
                elif msg_type == "text_answer":
                    try:
                        qid = uuid.UUID(str(data["question_id"]))
                        transcript = str(data.get("transcript", "")).strip()
                    except (KeyError, ValueError, TypeError):
                        await websocket.send_json({"type": "error", "detail": "Invalid text_answer payload."})
                        continue
                    if not transcript:
                        await websocket.send_json({"type": "error", "detail": "Transcript cannot be empty."})
                        continue
                    try:
                        result, err_detail = await asyncio.to_thread(
                            _handle_ws_answer_sync,
                            session_id,
                            user_id,
                            qid,
                            transcript,
                            "text",
                            None,
                        )
                    except LLMUnavailableError as exc:
                        await websocket.send_json({"type": "error", "detail": str(exc)})
                        continue
                    if result is None:
                        await websocket.send_json({"type": "error", "detail": err_detail or "Question not found."})
                        continue
                    await websocket.send_json({"type": "result", "data": result.model_dump(mode="json")})
            elif msg.get("bytes"):
                audio_bytes = msg["bytes"]
                question_id, err_detail = await asyncio.to_thread(
                    _resolve_ws_audio_question_sync, session_id, user_id, pending_question_id
                )
                if question_id is None:
                    await websocket.send_json({"type": "error", "detail": err_detail or "No active question."})
                    continue

                try:
                    suffix = validate_audio_bytes(audio_bytes, "recording.webm", settings)
                except HTTPException as exc:
                    await websocket.send_json({"type": "error", "detail": str(exc.detail)})
                    continue

                await websocket.send_json({"type": "status", "stage": "transcribing"})
                try:
                    stt = await asyncio.to_thread(transcribe_audio_bytes, audio_bytes, suffix=suffix)
                except AudioTranscriptionError as exc:
                    await websocket.send_json({"type": "error", "detail": str(exc)})
                    continue
                if not stt.transcript:
                    await websocket.send_json(
                        {"type": "error", "detail": "No speech detected. Try again or use text fallback."}
                    )
                    continue

                await websocket.send_json({"type": "status", "stage": "evaluating", "transcript": stt.transcript})
                try:
                    result, err_detail = await asyncio.to_thread(
                        _handle_ws_answer_sync,
                        session_id,
                        user_id,
                        question_id,
                        stt.transcript,
                        "voice",
                        stt.duration_sec,
                    )
                except LLMUnavailableError as exc:
                    await websocket.send_json({"type": "error", "detail": str(exc)})
                    continue
                if result is None:
                    await websocket.send_json({"type": "error", "detail": err_detail or "Question not found."})
                    continue
                pending_question_id = None
                await websocket.send_json({"type": "result", "data": result.model_dump(mode="json")})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.exception("Unhandled error in interview websocket for session %s", session_id)
        try:
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            await websocket.send_json({"type": "error", "detail": detail})
        except Exception:
            pass
