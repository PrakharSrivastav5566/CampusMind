"""LLM usage analytics schemas."""

from datetime import datetime
import uuid
from pydantic import BaseModel, ConfigDict


class LLMUsageRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    agent_name: str
    operation: str
    model_name: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: int
    success: bool
    error_message: str | None = None
    created_at: datetime


class AgentUsageAggregate(BaseModel):
    agent_name: str
    call_count: int
    total_tokens: int
    avg_latency_ms: float


class UsageSummaryResponse(BaseModel):
    total_llm_calls: int
    successful_calls: int
    total_tokens: int
    llm_configured: bool
    by_agent: list[AgentUsageAggregate]
    recent_records: list[LLMUsageRecordResponse]
