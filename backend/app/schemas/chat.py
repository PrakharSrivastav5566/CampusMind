"""Chat and conversation schemas."""

from datetime import datetime
from typing import Any
import uuid
from pydantic import BaseModel, ConfigDict, Field


class ConversationCreate(BaseModel):
    title: str = Field(default="New Placement Chat", min_length=1, max_length=200)
    active_company_id: uuid.UUID | None = None
    active_document_id: uuid.UUID | None = None


class ConversationContextUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    active_company_id: uuid.UUID | None = None
    active_document_id: uuid.UUID | None = None


class MessageCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=8000)
    active_company_id: uuid.UUID | None = None
    active_document_id: uuid.UUID | None = None


class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID
    role: str
    content: str
    agent_used: str | None = None
    used_llm: bool
    citations_json: list[dict[str, Any]]
    metadata_json: dict[str, Any]
    created_at: datetime


class ConversationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    active_company_id: uuid.UUID | None = None
    active_document_id: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class ConversationDetailResponse(ConversationResponse):
    messages: list[MessageResponse] = []


class ChatTurnResponse(BaseModel):
    conversation: ConversationResponse
    user_message: MessageResponse
    assistant_message: MessageResponse
