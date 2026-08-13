"""Chat API — the conversational front door onto the credit management
engine. See app.chat.agent for the loop and the decision-boundary
guarantee; this file is just the thin HTTP wrapper around it.
"""
from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import Settings, get_db, get_ollama_client, get_settings
from app.chat import session_store
from app.chat.agent import ChatAgent
from app.chat.ollama_client import OllamaClient
from app.database import SessionLocal
from app.repositories.customer_repository import CustomerRepository
from app.schemas.chat import ChatHistoryItem, ChatMessageRequest, NewSessionResponse

router = APIRouter(prefix="/chat", tags=["chat"])


def _check_session_ownership(db: Session, session_id: str, customer_number: str | None) -> None:
    """Mirrors the ownership pattern app/chat/tools.py already enforces for
    accept_offer/decline_offer: a bare session_id is no longer sufficient
    on its own to read or wipe a conversation once that session has
    verified itself as a specific customer via lookup_customer — the
    caller must also prove they know that customer's number. A session
    that hasn't verified anyone yet has nothing to protect, so it's left
    alone (this still isn't real authentication — see session_store.py's
    caveat on that).
    """
    bound_customer_id = session_store.get_bound_customer_id(db, session_id)
    if bound_customer_id is None:
        return
    if customer_number is None:
        raise HTTPException(status_code=403, detail="customer_number is required for a verified chat session.")
    customer = CustomerRepository(db).get_by_customer_number(customer_number)
    if customer is None or customer.customer_id != bound_customer_id:
        raise HTTPException(
            status_code=403, detail="customer_number does not match this session's verified customer."
        )


@router.post("/session", response_model=NewSessionResponse, status_code=201)
def create_session() -> NewSessionResponse:
    return NewSessionResponse(session_id=str(uuid.uuid4()))


@router.post("/message")
async def send_message(
    body: ChatMessageRequest,
    settings: Settings = Depends(get_settings),
    ollama_client: OllamaClient = Depends(get_ollama_client),
) -> StreamingResponse:
    """Server-Sent Events stream of the turn as it's generated, one JSON
    object per `data:` line:
      {"type": "delta", "text": "..."}                              — a chunk of the reply, as it streams
      {"type": "error", "message": "..."}                           — terminal; Ollama unreachable etc.
      {"type": "done", "session_id": ..., "reply": "...", "bound_customer_number": ...}  — terminal

    Uses its own DB session rather than the usual `Depends(get_db)`
    deliberately: FastAPI tears down `yield`-based dependencies as soon as
    the route function returns, which happens as soon as the
    StreamingResponse object is constructed — before its body generator
    (which keeps using the DB well after that point, across every tool
    call) has actually run. A session scoped to the generator's own
    lifetime, closed in its own `finally`, avoids that entirely — the same
    pattern app.scheduler already uses for its own out-of-request-cycle
    DB access.
    """
    agent = ChatAgent(settings=settings, ollama_client=ollama_client)

    async def event_stream():
        db = SessionLocal()
        try:
            async for event in agent.handle_message(session_id=body.session_id, user_text=body.message, db=db):
                if event["type"] == "done":
                    bound_customer_number = None
                    bound_customer_id = session_store.get_bound_customer_id(db, body.session_id)
                    if bound_customer_id is not None:
                        customer = CustomerRepository(db).get_by_id(bound_customer_id)
                        bound_customer_number = customer.customer_number if customer else None
                    payload = {
                        "type": "done",
                        "session_id": body.session_id,
                        "reply": event["reply"],
                        "bound_customer_number": bound_customer_number,
                    }
                else:
                    payload = event
                yield f"data: {json.dumps(payload)}\n\n"
        finally:
            db.close()

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@router.get("/session/{session_id}/history", response_model=list[ChatHistoryItem])
def get_history(
    session_id: str, customer_number: str | None = None, db: Session = Depends(get_db)
) -> list[ChatHistoryItem]:
    _check_session_ownership(db, session_id, customer_number)
    return [ChatHistoryItem(**m) for m in session_store.history(db, session_id)]


@router.delete("/session/{session_id}", status_code=204, response_model=None)
def reset_session(session_id: str, customer_number: str | None = None, db: Session = Depends(get_db)) -> None:
    _check_session_ownership(db, session_id, customer_number)
    session_store.reset(db, session_id)
