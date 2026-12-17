from datetime import datetime
from typing import Annotated, Optional, List
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from app.models.conversation import MessageRole

Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]


class Citation(BaseModel):
    document_id: str
    document_title: str
    page_number: Optional[int] = None
    section_title: Optional[str] = None
    excerpt: str
    score: Optional[float] = None


class MessageCreate(BaseModel):
    content: Question
    conversation_id: Optional[str] = None
    document_ids: Optional[List[str]] = None  # Specific documents to scope query to


class MessageResponse(BaseModel):
    id: str
    conversation_id: str
    role: MessageRole
    content: str
    citations: List[Citation] = []
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ConversationSummary(BaseModel):
    id: str
    user_id: str
    title: str
    selected_document_ids: List[str] = []
    created_at: datetime
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class ConversationResponse(ConversationSummary):
    messages: List[MessageResponse] = []


class CompareRequest(BaseModel):
    document_ids: List[str] = Field(max_length=20)
    query: Optional[Question] = None
