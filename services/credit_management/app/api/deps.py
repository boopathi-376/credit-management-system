"""Shared FastAPI dependencies."""
from __future__ import annotations

from fastapi import Request

from app.chat.ollama_client import OllamaClient
from app.config import Settings, get_settings
from app.database import get_db

__all__ = ["get_db", "get_ollama_client", "get_settings", "Settings"]


def get_ollama_client(request: Request) -> OllamaClient:
    """The one OllamaClient (and its one underlying httpx.AsyncClient)
    created at app startup — see app.main's lifespan — shared across every
    chat request instead of a fresh client (and fresh TCP connection) per
    request.
    """
    return request.app.state.ollama_client
