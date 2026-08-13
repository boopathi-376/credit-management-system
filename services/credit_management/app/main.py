"""FastAPI application entry point.

Every router handler already catches the specific exceptions it expects
and maps them to a status code; the handlers below are a safety net so
that any typed CreditEngineError that slips through a handler still comes
back as a clean 4xx instead of a raw 500 traceback, and so any unhandled
error still is.
"""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import scheduler
from app.api import applications, chat, customers, loans, products
from app.chat.ollama_client import OllamaClient
from app.config import get_settings
from app.core_engine.exceptions import CreditEngineError, UnknownProductCode

settings = get_settings()
logging.basicConfig(level=settings.log_level)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # One OllamaClient (and its one httpx.AsyncClient) for the process
    # lifetime — see app/api/deps.py's get_ollama_client — instead of a
    # fresh client, and fresh TCP connection, per chat request.
    app.state.ollama_client = OllamaClient(
        base_url=settings.ollama_base_url, model=settings.ollama_model, num_ctx=settings.ollama_num_ctx
    )
    scheduler.start()
    try:
        yield
    finally:
        scheduler.stop()
        await app.state.ollama_client.aclose()


app = FastAPI(
    title="Credit Management System",
    description=(
        "Deterministic loan origination and servicing engine — plugin architecture, "
        "one plugin per product. See /docs for the full API."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

# Dev-only CORS: the frontend runs on Vite's dev server (a different origin).
# Regex, not a fixed port, because Vite silently bumps to 5174/5175/... the
# moment 5173 is already taken by another running instance — a fixed
# allowlist here means the app "randomly" stops working depending on what
# else happens to be running. Tightened to a real origin before this ever
# goes anywhere near production.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1):\d+",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(applications.router)
app.include_router(loans.router)
app.include_router(products.router)
app.include_router(customers.router)
app.include_router(chat.router)


@app.exception_handler(UnknownProductCode)
def handle_unknown_product(_request: Request, exc: UnknownProductCode) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(CreditEngineError)
def handle_credit_engine_error(_request: Request, exc: CreditEngineError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.get("/health", tags=["health"])
def health_check() -> dict[str, str]:
    return {"status": "ok"}
