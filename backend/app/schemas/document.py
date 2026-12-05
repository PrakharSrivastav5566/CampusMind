"""Student PDF document schemas."""

from datetime import datetime
from typing import Any
import uuid
from pydantic import BaseModel, ConfigDict, Field


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    scope: str
    title: str
    original_filename: str
    file_size_bytes: int
    page_count: int
    ocr_used: bool
    processing_status: str = "indexed"
    processing_error: str | None = None
    chunk_count: int = 0
    summary_json: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime | None = None


class DocumentUploadResponse(BaseModel):
    document: DocumentResponse
    deduplicated_reused: bool


class DocumentQuestionRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=4000)
