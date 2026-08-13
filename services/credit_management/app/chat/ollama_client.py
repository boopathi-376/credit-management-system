"""Thin async wrapper around a local Ollama server's chat endpoint.

This is the only file that knows Ollama's wire format. Everything else in
app.chat talks in plain dicts (`{"role": ..., "content": ...}` messages,
OpenAI-style tool schemas) so swapping the backing model server later
would mean editing this file only.

One instance is created at app startup (see app.main's lifespan) and
shared across every request via a FastAPI dependency, rather than a fresh
OllamaClient (and therefore a fresh TCP connection) per chat message —
constructing one per call meant paying connection setup cost on every
turn of every conversation, even back-to-back turns from the same user a
few seconds apart. The underlying httpx.AsyncClient is safe to share
across concurrent asyncio tasks.
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx


class OllamaError(RuntimeError):
    """Raised when the Ollama server is unreachable or returns an error."""


class OllamaClient:
    def __init__(self, *, base_url: str, model: str, num_ctx: int, timeout: float = 120.0):
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._num_ctx = num_ctx
        self._client = httpx.AsyncClient(timeout=timeout)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def chat_stream(
        self, *, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream one chat turn, yielding each raw Ollama chunk
        (`{"message": {"role": ..., "content": ..., "tool_calls": [...] | None}, "done": bool}`)
        as it arrives.

        Verified directly against this project's own Ollama server
        (qwen2.5:7b) before relying on it here, since Ollama's incremental
        tool-calling wire format isn't something to assume from memory:
        when the model decides to call a tool, the complete `tool_calls`
        list arrives already fully-formed in the very first chunk with
        empty `content`, immediately followed by a `done: true` chunk —
        never interleaved with real text. When it replies with plain
        text, `content` streams token-by-token and `tool_calls` is always
        None. Callers rely on exactly this: check the first chunk's
        tool_calls before deciding whether to forward any content live to
        a user (see ChatAgent.handle_message).
        """
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "stream": True,
            "options": {"num_ctx": self._num_ctx},
        }
        if tools:
            payload["tools"] = tools

        try:
            async with self._client.stream("POST", f"{self._base_url}/api/chat", json=payload) as response:
                if response.status_code != 200:
                    body = await response.aread()
                    raise OllamaError(f"Ollama returned {response.status_code}: {body.decode(errors='replace')}")
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    chunk = json.loads(line)
                    if not isinstance(chunk.get("message"), dict):
                        raise OllamaError(f"Unexpected Ollama response shape: {chunk}")
                    yield chunk
        except httpx.ConnectError as exc:
            raise OllamaError(
                f"Could not reach Ollama at {self._base_url} — is `ollama serve` running?"
            ) from exc
