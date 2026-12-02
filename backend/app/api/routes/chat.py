"""Unified Chatbot & LangGraph Coordinator conversation routes."""

from datetime import datetime, timezone
import uuid
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.agents.coordinator import build_coordinator_graph
from app.api.deps import get_current_user
from app.db.models import Company, Conversation, ConversationMessage, Document, User
from app.db.session import get_db
from app.schemas.chat import (
    ChatTurnResponse,
    ConversationContextUpdate,
    ConversationCreate,
    ConversationDetailResponse,
    ConversationResponse,
    MessageCreate,
    MessageResponse,
)

router = APIRouter(prefix="/conversations", tags=["chat"])


def _get_owned_conversation(
    db: Session,
    conversation_id: uuid.UUID,
    user_id: uuid.UUID,
    with_messages: bool = False,
) -> Conversation:
    stmt = select(Conversation).where(
        Conversation.id == conversation_id,
        Conversation.user_id == user_id,
    )
    if with_messages:
        stmt = stmt.options(selectinload(Conversation.messages))
    conv = db.execute(stmt).scalar_one_or_none()
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    return conv


def _validate_context_ids(
    db: Session,
    user_id: uuid.UUID,
    company_id: uuid.UUID | None,
    document_id: uuid.UUID | None,
) -> None:
    if company_id is not None:
        comp = db.execute(select(Company.id).where(Company.id == company_id)).first()
        if comp is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Company not found.")
    if document_id is not None:
        doc = db.execute(
            select(Document.id).where(
                Document.id == document_id,
                Document.owner_id == user_id,
                Document.scope == "student_doc",
            )
        ).first()
        if doc is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")


@router.get("", response_model=list[ConversationResponse])
def list_conversations(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ConversationResponse]:
    """List current user's conversations ordered by most recently updated."""
    rows = (
        db.execute(
            select(Conversation)
            .where(Conversation.user_id == current_user.id)
            .order_by(Conversation.updated_at.desc())
        )
        .scalars()
        .all()
    )
    return [ConversationResponse.model_validate(r) for r in rows]


@router.post("", response_model=ConversationResponse, status_code=status.HTTP_201_CREATED)
def create_conversation(
    payload: ConversationCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConversationResponse:
    """Create a new unified chat conversation."""
    _validate_context_ids(db, current_user.id, payload.active_company_id, payload.active_document_id)
    conv = Conversation(
        user_id=current_user.id,
        title=payload.title.strip(),
        active_company_id=payload.active_company_id,
        active_document_id=payload.active_document_id,
    )
    db.add(conv)
    db.commit()
    db.refresh(conv)
    return ConversationResponse.model_validate(conv)


@router.get("/{conversation_id}", response_model=ConversationDetailResponse)
def get_conversation(
    conversation_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConversationDetailResponse:
    """Retrieve a conversation with its message history."""
    conv = _get_owned_conversation(db, conversation_id, current_user.id, with_messages=True)
    return ConversationDetailResponse.model_validate(conv)


@router.patch("/{conversation_id}", response_model=ConversationResponse)
def update_conversation_context(
    conversation_id: uuid.UUID,
    payload: ConversationContextUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConversationResponse:
    """Update conversation title or active company/document context."""
    conv = _get_owned_conversation(db, conversation_id, current_user.id)
    _validate_context_ids(db, current_user.id, payload.active_company_id, payload.active_document_id)

    if payload.title is not None:
        conv.title = payload.title.strip()
    if "active_company_id" in payload.model_fields_set:
        conv.active_company_id = payload.active_company_id
    if "active_document_id" in payload.model_fields_set:
        conv.active_document_id = payload.active_document_id
    conv.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(conv)
    return ConversationResponse.model_validate(conv)


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(
    conversation_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    """Delete an owned conversation."""
    conv = _get_owned_conversation(db, conversation_id, current_user.id)
    db.delete(conv)
    db.commit()


@router.post("/{conversation_id}/messages", response_model=ChatTurnResponse)
def send_message(
    conversation_id: uuid.UUID,
    payload: MessageCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ChatTurnResponse:
    """Submit a message to the LangGraph Coordinator and persist both turns."""
    conv = _get_owned_conversation(db, conversation_id, current_user.id, with_messages=True)
    _validate_context_ids(db, current_user.id, payload.active_company_id, payload.active_document_id)

    if "active_company_id" in payload.model_fields_set:
        conv.active_company_id = payload.active_company_id
    if "active_document_id" in payload.model_fields_set:
        conv.active_document_id = payload.active_document_id

    if conv.title == "New Placement Chat" and not conv.messages:
        conv.title = payload.content.strip()[:60]

    history = [
        {"role": m.role, "content": m.content, "agent_used": m.agent_used}
        for m in conv.messages[-8:]
    ]

    user_msg = ConversationMessage(
        conversation_id=conv.id,
        role="user",
        content=payload.content.strip(),
        used_llm=False,
    )
    db.add(user_msg)
    db.flush()

    graph = build_coordinator_graph(db)
    result = graph.invoke(
        {
            "user_id": str(current_user.id),
            "user_name": current_user.full_name,
            "conversation_id": str(conv.id),
            "message": payload.content.strip(),
            "history": history,
            "active_company_id": str(conv.active_company_id) if conv.active_company_id else None,
            "active_document_id": str(conv.active_document_id) if conv.active_document_id else None,
        }
    )

    assistant_msg = ConversationMessage(
        conversation_id=conv.id,
        role="assistant",
        content=result.get("final_response", ""),
        agent_used=result.get("agent_used", "coordinator"),
        used_llm=bool(result.get("used_llm", False)),
        citations_json=result.get("citations", []),
        metadata_json=result.get("metadata", {}),
    )
    db.add(assistant_msg)
    conv.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(conv)
    db.refresh(user_msg)
    db.refresh(assistant_msg)

    return ChatTurnResponse(
        conversation=ConversationResponse.model_validate(conv),
        user_message=MessageResponse.model_validate(user_msg),
        assistant_message=MessageResponse.model_validate(assistant_msg),
    )
