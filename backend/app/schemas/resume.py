"""Resume schemas."""

from datetime import datetime
from typing import Any
import uuid
from pydantic import BaseModel, ConfigDict


class ResumeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    original_filename: str
    file_size_bytes: int
    parsed_sections: dict[str, Any]
    extracted_skills: list[str]
    analysis_json: dict[str, Any] | None = None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class ResumeAnalyzeResponse(BaseModel):
    resume: ResumeResponse
    used_llm: bool
