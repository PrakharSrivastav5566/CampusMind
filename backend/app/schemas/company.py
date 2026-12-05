"""Company knowledge base schemas."""

from datetime import datetime
import uuid
from pydantic import BaseModel, ConfigDict, Field


class RecruitmentInfoCreate(BaseModel):
    academic_year: str = Field(default="2026-27", max_length=20)
    job_role: str = Field(..., min_length=2, max_length=150)
    package_lpa: str | None = Field(default=None, max_length=80)
    eligibility_criteria: str | None = None
    min_cgpa: float | None = Field(default=None, ge=0.0, le=10.0)
    allowed_branches: list[str] = Field(default_factory=list)
    selection_rounds: list[str] = Field(default_factory=list)
    application_deadline: str | None = Field(default=None, max_length=80)
    notes: str | None = None


class RecruitmentInfoResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    company_id: uuid.UUID
    academic_year: str
    job_role: str
    package_lpa: str | None
    eligibility_criteria: str | None
    min_cgpa: float | None
    allowed_branches: list[str]
    selection_rounds: list[str]
    application_deadline: str | None
    notes: str | None
    updated_at: datetime


class CompanyCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=150)
    industry: str | None = Field(default=None, max_length=120)
    website: str | None = Field(default=None, max_length=255)
    description: str | None = None


class CompanyDocumentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    original_filename: str
    file_size_bytes: int = 0
    page_count: int
    chunk_count: int = 0
    ocr_used: bool
    processing_status: str = "indexed"
    processing_error: str | None = None
    created_at: datetime
    updated_at: datetime | None = None


class AdminCompanyDocumentResponse(BaseModel):
    """Detailed company knowledge base document payload for admin management."""

    id: uuid.UUID
    company_id: uuid.UUID | None
    company_name: str | None = None
    scope: str
    title: str
    original_filename: str
    file_size_bytes: int
    sha256_hash: str
    page_count: int
    chunk_count: int = 0
    ocr_used: bool
    processing_status: str
    processing_error: str | None = None
    created_at: datetime
    updated_at: datetime


class AdminCompanyDocumentUpdateRequest(BaseModel):
    """Update document title and/or company association."""

    title: str | None = Field(default=None, min_length=1, max_length=255)
    company_id: uuid.UUID | None = None


class CompanyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    industry: str | None
    website: str | None
    description: str | None
    created_at: datetime
    updated_at: datetime
    recruitment_info: list[RecruitmentInfoResponse] = []
    documents: list[CompanyDocumentSummary] = []


class CompanyAskRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=4000)
