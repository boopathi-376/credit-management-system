"""Request/response DTOs for the chat API."""
from __future__ import annotations

from pydantic import BaseModel


class ChatMessageRequest(BaseModel):
    session_id: str
    message: str


class ChatHistoryItem(BaseModel):
    role: str
    content: str


class NewSessionResponse(BaseModel):
    session_id: str
