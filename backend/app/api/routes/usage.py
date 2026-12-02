"""LLM usage analytics routes for monitoring API optimization."""

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import Settings, get_settings
from app.db.models import LLMUsageRecord, User
from app.db.session import get_db
from app.schemas.usage import AgentUsageAggregate, LLMUsageRecordResponse, UsageSummaryResponse

router = APIRouter(prefix="/usage", tags=["usage"])


@router.get("/summary", response_model=UsageSummaryResponse)
def get_usage_summary(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> UsageSummaryResponse:
    """Return LLM API call statistics (scoped to user for students, global for admins)."""
    base_filter = (LLMUsageRecord.user_id == current_user.id) if current_user.role != "admin" else None

    agg_stmt = select(
        LLMUsageRecord.agent_name,
        func.count(LLMUsageRecord.id),
        func.coalesce(func.sum(LLMUsageRecord.total_tokens), 0),
        func.coalesce(func.avg(LLMUsageRecord.latency_ms), 0.0),
    )
    if base_filter is not None:
        agg_stmt = agg_stmt.where(base_filter)
    agg_rows = db.execute(agg_stmt.group_by(LLMUsageRecord.agent_name)).all()

    by_agent = [
        AgentUsageAggregate(
            agent_name=row[0],
            call_count=int(row[1]),
            total_tokens=int(row[2]),
            avg_latency_ms=round(float(row[3]), 1),
        )
        for row in agg_rows
    ]

    totals_stmt = select(
        func.count(LLMUsageRecord.id),
        func.count(LLMUsageRecord.id).filter(LLMUsageRecord.success.is_(True)),
        func.coalesce(func.sum(LLMUsageRecord.total_tokens), 0),
    )
    if base_filter is not None:
        totals_stmt = totals_stmt.where(base_filter)
    totals = db.execute(totals_stmt).one()

    recent_stmt = select(LLMUsageRecord).order_by(LLMUsageRecord.created_at.desc()).limit(20)
    if base_filter is not None:
        recent_stmt = recent_stmt.where(base_filter)
    recent = db.execute(recent_stmt).scalars().all()

    return UsageSummaryResponse(
        total_llm_calls=int(totals[0]),
        successful_calls=int(totals[1]),
        total_tokens=int(totals[2]),
        llm_configured=settings.has_valid_llm_key,
        by_agent=by_agent,
        recent_records=[LLMUsageRecordResponse.model_validate(r) for r in recent],
    )
