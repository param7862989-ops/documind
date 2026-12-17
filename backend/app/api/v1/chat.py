import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.rate_limiter import rate_limiter
from app.models.user import User
from app.models.conversation import Conversation, Message, MessageRole
from app.models.document import Document
from app.schemas.chat import (
    MessageCreate,
    MessageResponse,
    ConversationResponse,
    ConversationSummary,
    CompareRequest,
)
from app.api.deps import get_current_active_user
from app.services.rag import rag_service
from app.services.ai_usage import ai_usage_service
from app.config import settings

logger = logging.getLogger(__name__)
router = APIRouter()


def owned_document_ids(db: Session, user_id: str, document_ids: List[str]) -> List[str]:
    """Returns the given IDs that still exist and belong to the user, in the same order."""
    if not document_ids:
        return []
    rows = db.query(Document.id).filter(Document.id.in_(document_ids), Document.user_id == user_id).all()
    owned = {row[0] for row in rows}
    return [doc_id for doc_id in dict.fromkeys(document_ids) if doc_id in owned]


def run_ai_operation(db: Session, user_id: str, operation: str, generate: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    """Counts the operation against the user's quota, runs it, and reports AI failures as 502."""
    usage_id = ai_usage_service.reserve(db, user_id, operation, settings.AI_QUOTA_PER_USER_DAILY)
    try:
        result = generate()
    except RuntimeError as e:  # raised by the AI providers, details are for the log only
        logger.exception("%s failed: %s", operation, e)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The AI service is not available right now. Please try again in a moment."
        ) from e
    ai_usage_service.record_result(db, usage_id, result)
    return result


def find_conversation(db: Session, user_id: str, conversation_id: str) -> Conversation:
    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.user_id == user_id)
        .first()
    )
    if not conversation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found or access denied."
        )
    return conversation


@router.post("", response_model=MessageResponse)
def send_chat_message(
    request: Request,
    payload: MessageCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    asked_at = datetime.now(timezone.utc)
    user_id = current_user.id
    rate_limiter.check(request, action_name="chat_message", max_requests=40, window_seconds=60, user_id=user_id)

    # Validate that all requested document IDs belong to current user
    selected_ids = payload.document_ids or []
    if len(owned_document_ids(db, user_id, selected_ids)) != len(set(selected_ids)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="One or more selected documents do not belong to your account."
        )

    history = []
    if payload.conversation_id:
        conversation = find_conversation(db, user_id, payload.conversation_id)
        if payload.document_ids is None:
            # Keep the previous selection, without documents deleted since then.
            selected_ids = owned_document_ids(db, user_id, conversation.selected_document_ids)

        # Load recent conversation history (newest 10 messages, ordered chronologically)
        recent_msgs = (
            db.query(Message)
            .filter(Message.conversation_id == conversation.id)
            .order_by(Message.created_at.desc())
            .limit(10)
            .all()
        )
        history = [{"role": m.role.value, "content": m.content} for m in reversed(recent_msgs)]

    def answer_question():
        retrieved_chunks = rag_service.retrieve_relevant_chunks(
            db=db,
            query=payload.content,
            user_id=user_id,
            document_ids=selected_ids,  # empty means all documents
        )
        db.commit()  # give the connection back while the AI writes the answer
        return rag_service.generate_grounded_answer(
            query=payload.content,
            retrieved_chunks=retrieved_chunks,
            conversation_history=history
        )

    rag_result = run_ai_operation(db, user_id, "chat_message", answer_question)

    # Save question and answer together, so a failed answer leaves no half-finished conversation.
    if payload.conversation_id:
        conversation = find_conversation(db, user_id, payload.conversation_id)
        conversation.selected_document_ids = selected_ids
        conversation.updated_at = datetime.now(timezone.utc)
    else:
        title = payload.content[:45] + ("..." if len(payload.content) > 45 else "")
        conversation = Conversation(user_id=user_id, title=title, selected_document_ids=selected_ids)
        db.add(conversation)
        db.flush()

    assistant_msg = Message(
        conversation_id=conversation.id,
        role=MessageRole.ASSISTANT,
        content=rag_result["answer"],
        citations=[c.model_dump() for c in rag_result["citations"]]
    )
    db.add_all([
        Message(
            conversation_id=conversation.id,
            role=MessageRole.USER,
            content=payload.content,
            citations=[],
            created_at=asked_at,
        ),
        assistant_msg,
    ])
    db.commit()
    db.refresh(assistant_msg)

    return assistant_msg


@router.get("/conversations", response_model=List[ConversationSummary])
def list_conversations(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    List user conversations ordered by recent activity.
    """
    conversations = (
        db.query(Conversation)
        .filter(Conversation.user_id == current_user.id)
        .order_by(Conversation.updated_at.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )
    return conversations


@router.get("/conversations/{conversation_id}", response_model=ConversationResponse)
def get_conversation(
    conversation_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    Retrieve full conversation history and message stream.
    """
    conversation = find_conversation(db, current_user.id, conversation_id)
    response = ConversationResponse.model_validate(conversation)
    response.selected_document_ids = owned_document_ids(db, current_user.id, response.selected_document_ids)
    return response


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(
    conversation_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    Delete a conversation and its messages with ownership verification.
    """
    conversation = find_conversation(db, current_user.id, conversation_id)
    db.delete(conversation)
    db.commit()
    return None


@router.post("/compare")
def compare_documents(
    request: Request,
    payload: CompareRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """
    Performs multi-document comparison by retrieving relevant evidence independently
    from each selected document to prevent any single document from dominating.
    Rate limited to 20 comparisons/minute per user/IP.
    """
    user_id = current_user.id
    rate_limiter.check(request, action_name="chat_compare", max_requests=20, window_seconds=60, user_id=user_id)

    document_ids = list(dict.fromkeys(payload.document_ids))
    if len(document_ids) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please select at least two documents to compare."
        )

    # Validate that current user owns all requested documents
    if len(owned_document_ids(db, user_id, document_ids)) != len(document_ids):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="One or more selected documents do not belong to your account."
        )

    query = payload.query or "Compare the main terms, obligations, termination clauses, and key differences."

    def compare():
        query_vector = rag_service.embedding_service.get_query_embedding(query)
        # Independent retrieval per document
        all_chunks = []
        for doc_id in document_ids:
            all_chunks.extend(rag_service.retrieve_relevant_chunks(
                db=db,
                query=query,
                user_id=user_id,
                document_ids=[doc_id],
                top_k=4,
                query_vector=query_vector,
            ))
        db.commit()  # give the connection back while the AI writes the answer
        return rag_service.generate_grounded_answer(
            query=query,
            retrieved_chunks=all_chunks,
            is_comparison=True
        )

    return run_ai_operation(db, user_id, "compare_documents", compare)
