"""Voice mock interview schemas."""

from datetime import datetime
from typing import Any, Literal
import uuid
from pydantic import BaseModel, ConfigDict, Field


class InterviewStartRequest(BaseModel):
    category: Literal["technical", "hr", "resume"] = "technical"
    topic: str | None = Field(default=None, max_length=200)
    company_name: str | None = Field(default=None, max_length=150)
    resume_id: uuid.UUID | None = None
    total_questions: int = Field(default=5, ge=1, le=10)


class InterviewEvaluationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    relevance_score: float
    technical_score: float
    clarity_score: float
    completeness_score: float
    communication_score: float
    overall_score: float
    feedback_text: str
    strengths_json: list[str]
    improvements_json: list[str]
    used_llm: bool


class InterviewAnswerResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    transcript: str
    input_mode: str
    audio_duration_sec: float | None
    created_at: datetime
    evaluation: InterviewEvaluationResponse | None = None


class InterviewQuestionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    question_index: int
    question_text: str
    focus_area: str | None
    difficulty: str
    response: InterviewAnswerResponse | None = None


class InterviewSessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    category: str
    topic: str | None
    company_name: str | None
    resume_id: uuid.UUID | None
    status: str
    total_questions: int
    current_index: int
    final_report_json: dict[str, Any] | None = None
    created_at: datetime
    completed_at: datetime | None = None
    questions: list[InterviewQuestionResponse] = []


class InterviewTextAnswerRequest(BaseModel):
    question_id: uuid.UUID
    transcript: str = Field(..., min_length=2, max_length=8000)


class InterviewAnswerSubmitResult(BaseModel):
    transcript: str
    input_mode: str
    evaluation: InterviewEvaluationResponse
    next_question: InterviewQuestionResponse | None = None
    session_status: str
    final_report: dict[str, Any] | None = None
