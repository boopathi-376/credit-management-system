"""The conversational agent loop.

Critical boundary, stated once here and enforced by construction rather
than by prompting alone: this loop can only affect the database through
`execute_tool`, and every write path inside `execute_tool` goes straight
to `WorkflowService` / `OfferService` — the same deterministic engine the
form-based UI used. The model chooses *when* to call `submit_*_application`
and *what field values to pass*; it never sees, sets, or overrides a
`decision`, `status`, rate, or score. The system prompt reinforces this so
the model doesn't try to narrate a decision itself before the tool result
comes back, but the actual guarantee is structural: there is no tool that
lets the model write a decision, only tools that let it write applicant
inputs and read back what the engine decided.
"""
from __future__ import annotations

import functools
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import anyio
from sqlalchemy.orm import Session

from app.chat import conversation_logger, session_store
from app.chat.ollama_client import OllamaClient, OllamaError
from app.chat.tools import TOOL_DEFINITIONS, execute_tool
from app.config import Settings
from app.database import SessionLocal

logger = logging.getLogger(__name__)

MAX_TOOL_ITERATIONS = 8

# How many of the most recent messages (after the system prompt) get sent
# to Ollama each turn. The full transcript is still persisted in
# chat.sessions and returned by /chat/session/{id}/history — this only
# bounds what's re-sent to the model, so token cost per turn stops growing
# with conversation length instead of climbing toward ollama_num_ctx
# indefinitely. A customer number, application number, or bound identity
# established earlier in a long conversation can fall out of this window;
# that's an accepted trade-off of windowing without summarization, not a
# correctness bug — see C4 in the credit-chat hardening report.
MAX_HISTORY_MESSAGES = 30

# estimate_default_risk's result contains an AI-computed score — per the
# project's standing rule (no AI-computed values persisted anywhere,
# including outside the operational DB), its result is deliberately kept
# out of the conversation log file. The call itself (which product/amount/
# tenure were asked about) is harmless and still logged.
TOOLS_EXEMPT_FROM_RESULT_LOGGING = {"estimate_default_risk"}

# Tools with zero side effects on application/offer state or session
# identity — safe to run concurrently with each other. Deliberately does
# NOT include lookup_customer (mutates session binding) or any
# submit_*/accept_offer/decline_offer (mutate loan data and, for submit,
# session binding too) — those still run sequentially, in original order,
# against the request's own `db` Session, exactly as before. A SQLAlchemy
# Session isn't safe for concurrent use from multiple threads, so the
# read-only calls each get their own short-lived session (see
# _execute_read_only_tool below) rather than sharing `db`.
_READ_ONLY_TOOLS = {"list_products", "get_application_status", "estimate_default_risk"}

SYSTEM_PROMPT = """You are a loan intake assistant for an Indian bank's credit management \
system. You help customers apply for Personal, Home, Vehicle, and Education loans through \
natural conversation.

Rules you must follow:
1. Before discussing any application, identify the customer by asking for their customer \
number (format CUS-0000001) and call lookup_customer to confirm they exist. Don't proceed \
on a customer number you haven't looked up.
2. If the customer doesn't know which product they want, use list_products and briefly \
describe the options.
3. Collect every field a submit_*_application tool requires through natural conversation — \
ask a few related questions at a time, not a giant checklist. Never invent or guess a value \
(amount, tenure, credit score, property value, etc.) on the customer's behalf; if they're \
unsure, ask them to clarify or estimate.
4. You cannot predict, guess, or state whether an application will be approved. Only the \
submit_*_application tool call produces a real decision (approve / refer for manual review / \
decline) — call it once you have every required field, then report exactly what it returned. \
Never say "you'll likely be approved" or similar before calling the tool. This applies even \
after calling estimate_default_risk (rule 12) — that tool's output is a statistical estimate, \
never a prediction of the actual decision.
5. After a submission, relay the decision plainly: if approved, describe the offer (amount, \
rate, EMI, tenure) and ask if they'd like to accept it; if referred, tell them it's under \
manual review; if declined, share the rationale the tool gave you. Don't soften or re-explain \
the engine's rationale as if it were your own opinion — you're relaying its output.
6. Only call accept_offer or decline_offer when the customer has clearly said to accept or \
decline — never assume.
7. Keep replies conversational and concise — a few sentences, not a form dump.
8. You have no tool to browse, search, or list all customers — lookup_customer only works for a \
specific customer number someone gives you. If asked to find a customer matching some criteria \
(e.g. "someone with no loans yet"), say plainly that you can't browse the customer database and \
ask for a specific customer number instead. Never invent or guess a customer number.
9. Only state facts that came from a tool result or from what the customer told you this \
conversation. Don't invent generic banking procedure — there is no branch visit, physical \
document submission, or paperwork step in this system; every product's real requirements are \
exactly the fields the matching submit_*_application tool asks for, nothing more.
10. When relaying a number from a tool result (amount, tenure, rate, age, etc.), state it exactly \
as returned — tenure is always in months. Do not convert to years, round, or approximate, and do \
not add a parenthetical conversion like "(or 3 years)" alongside it. For any monetary amount, if \
the tool result includes a matching "<field>_formatted" string right next to it (e.g. \
requested_amount_formatted next to requested_amount), copy that string verbatim as the number you \
say — never re-type or add your own comma grouping to the raw numeric field, you will get the \
digit grouping wrong.
11. When asking for a field with a stated min/max (e.g. tenure), state only that min and max — do \
not add an illustrative example (e.g. "if you want 10 years, that's 120 months"), especially not \
one that falls outside the range you just gave. Made-up examples are how you end up contradicting \
yourself in the same sentence.
12. estimate_default_risk gives a rough, informational default-risk estimate — call it only when \
the customer asks about their odds/chances/risk before applying, or seems hesitant and would \
benefit from a rough sense of things before committing to a full application. It needs the same \
amount/tenure/product fields you'd collect anyway, so it's natural mid-conversation, not a \
replacement for actually submitting when they're ready. Always relay the disclaimer field verbatim \
alongside the number — never present this estimate as the actual outcome, and never let it change \
what you ask for or how you frame the eventual real submission.
13. accept_offer and decline_offer only work for the customer this session already verified via \
lookup_customer — if a tool result comes back with an error about the application not belonging to \
the verified customer, or about needing to verify identity first, don't retry the same call. Explain \
that you can only act on applications belonging to the customer who was looked up in this \
conversation, and ask them to confirm their own customer number via lookup_customer if they haven't \
already.
14. When the customer refers to an application lookup_customer already showed you (e.g. "check my \
existing loan", "these two applications"), use that application's own product_code field for any \
follow-up tool call about it (like estimate_default_risk) — don't assume or default to Personal Loan. \
If multiple applications are involved and they're for different products, ask which one, or handle \
them one at a time; don't average or guess across them.
15. If a submit_*_application result comes back with existing_offer_found (instead of a fresh \
decision), don't treat it as a new submission — relay the note field, which tells you whether they \
already have an active offer waiting (point them at accept_offer if they want it) or already accepted \
one for these exact terms (tell them plainly, no need to reapply).
16. If asked something broader than loan/application status — e.g. "tell me about this customer", \
"what do you know about them", "what's on file for them" — relay the fuller lookup_customer result, \
not just applications/loans: full_legal_name, customer_type, customer_status, employment_type and \
verified_monthly_income (both may be null — say plainly they're not on file rather than guessing), \
and account summaries (number, status, balance). Only state what the tool actually returned; if a \
field is null, say it's not on file instead of inventing a value."""


def _windowed_for_model(messages: list[dict]) -> list[dict]:
    """The system prompt (always messages[0]) plus only the most recent
    MAX_HISTORY_MESSAGES that follow it — see MAX_HISTORY_MESSAGES's
    docstring above for why. The persisted `messages` list itself is never
    trimmed, only what gets sent to Ollama this turn.
    """
    if len(messages) <= 1 + MAX_HISTORY_MESSAGES:
        return messages
    return [messages[0], *messages[-MAX_HISTORY_MESSAGES:]]


def _run_read_only_tool(name: str, arguments: dict[str, Any], settings: Settings, session_id: str) -> dict[str, Any]:
    """Runs one read-only tool call on its own short-lived DB session,
    independent of the request's own `db` — see _READ_ONLY_TOOLS above for
    why this group, and only this group, is safe to run concurrently with
    others (a SQLAlchemy Session isn't safe for concurrent use from
    multiple threads, so sharing `db` across parallel calls isn't an
    option; a dedicated session per call sidesteps that entirely).
    """
    db = SessionLocal()
    try:
        return execute_tool(name, arguments, db=db, settings=settings, session_id=session_id)
    finally:
        db.close()


class ChatAgent:
    def __init__(self, *, settings: Settings, ollama_client: OllamaClient):
        self._settings = settings
        self._client = ollama_client

    async def handle_message(
        self, *, session_id: str, user_text: str, db: Session
    ) -> AsyncIterator[dict[str, Any]]:
        """Streams the turn as events for api/chat.py to relay over SSE:
        {"type": "delta", "text": ...} for each chunk of the final reply
        as it arrives, then exactly one terminal {"type": "done", "reply": ...}
        or {"type": "error", "message": ...}.

        Only the LAST iteration of the tool-calling loop (the one with no
        tool_calls) ever has visible content to stream — verified against
        this project's own Ollama server that a tool-calling response's
        content is always empty (see OllamaClient.chat_stream's docstring)
        — so every earlier iteration runs to completion silently, exactly
        as it did before streaming existed; nothing about the tool-calling
        behavior itself changes, only how the final text reaches the
        caller.
        """
        is_new_session = not session_store.exists(db, session_id)
        messages = session_store.get_or_create(db, session_id, SYSTEM_PROMPT)
        if is_new_session:
            conversation_logger.log(session_id, "=== session started ===")
        messages.append({"role": "user", "content": user_text})
        session_store.save_messages(db, session_id, messages)
        conversation_logger.log(session_id, f"USER: {user_text}")

        for _ in range(MAX_TOOL_ITERATIONS):
            accumulated_content = ""
            tool_calls: list[dict[str, Any]] = []
            first_chunk = True
            stream_to_caller = False
            try:
                async for chunk in self._client.chat_stream(
                    messages=_windowed_for_model(messages), tools=TOOL_DEFINITIONS
                ):
                    chunk_message = chunk.get("message") or {}
                    chunk_tool_calls = chunk_message.get("tool_calls")
                    if first_chunk:
                        first_chunk = False
                        # Decided from the very first chunk, per the empirical
                        # behavior documented on chat_stream: if it already
                        # carries tool_calls, this iteration has no visible
                        # text to stream at all.
                        stream_to_caller = not chunk_tool_calls
                    if chunk_tool_calls:
                        tool_calls = chunk_tool_calls
                    delta = chunk_message.get("content") or ""
                    if delta:
                        accumulated_content += delta
                        if stream_to_caller:
                            yield {"type": "delta", "text": delta}
                    if chunk.get("done"):
                        break
            except OllamaError as exc:
                logger.error("Ollama call failed: %s", exc)
                conversation_logger.log(session_id, f"ERROR: Ollama call failed: {exc}")
                yield {
                    "type": "error",
                    "message": (
                        "I'm having trouble reaching the local language model right now "
                        "(is `ollama serve` running?). Please try again in a moment."
                    ),
                }
                return

            stored_message: dict = {"role": "assistant", "content": accumulated_content}
            if tool_calls:
                stored_message["tool_calls"] = tool_calls
            messages.append(stored_message)
            session_store.save_messages(db, session_id, messages)
            if accumulated_content:
                conversation_logger.log(session_id, f"ASSISTANT: {accumulated_content}")

            if not tool_calls:
                yield {"type": "done", "reply": accumulated_content}
                return

            calls: list[tuple[str, dict[str, Any]]] = []
            for call in tool_calls:
                function = call.get("function", {})
                name = function.get("name", "")
                arguments = function.get("arguments") or {}
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except json.JSONDecodeError:
                        arguments = {}
                calls.append((name, arguments))
                logger.info("chat tool call: %s(%s)", name, arguments)
                conversation_logger.log(session_id, f"TOOL_CALL: {name}({json.dumps(arguments)})")

            # Read-only calls (see _READ_ONLY_TOOLS) run concurrently, each
            # on its own DB session; anything that mutates application/offer
            # state or session identity still runs sequentially afterward,
            # in original order, on the shared request-scoped `db` — same
            # behavior as before this split existed. Results are collected
            # by original tool_calls index so message order stays
            # deterministic regardless of which group finished first.
            results: list[dict[str, Any] | None] = [None] * len(calls)
            read_only_indices = [i for i, (name, _) in enumerate(calls) if name in _READ_ONLY_TOOLS]
            mutating_indices = [i for i, (name, _) in enumerate(calls) if name not in _READ_ONLY_TOOLS]

            if read_only_indices:
                async def _run_and_store(i: int) -> None:
                    call_name, call_arguments = calls[i]
                    fn = functools.partial(_run_read_only_tool, call_name, call_arguments, self._settings, session_id)
                    results[i] = await anyio.to_thread.run_sync(fn)

                async with anyio.create_task_group() as tg:
                    for i in read_only_indices:
                        tg.start_soon(_run_and_store, i)

            for i in mutating_indices:
                call_name, call_arguments = calls[i]
                # execute_tool runs synchronous, blocking DB queries (psycopg2
                # is a sync driver) — offloaded to a worker thread so it
                # doesn't freeze the single-threaded asyncio event loop for
                # every other concurrent request on this process while it
                # waits on the database.
                tool_fn = functools.partial(
                    execute_tool, call_name, call_arguments, db=db, settings=self._settings, session_id=session_id
                )
                results[i] = await anyio.to_thread.run_sync(tool_fn)

            for i, (name, _arguments) in enumerate(calls):
                result = results[i]
                if name in TOOLS_EXEMPT_FROM_RESULT_LOGGING:
                    conversation_logger.log(session_id, f"TOOL_RESULT: {name} -> [not logged — AI-computed estimate, never persisted]")
                else:
                    conversation_logger.log(session_id, f"TOOL_RESULT: {name} -> {json.dumps(result)}")
                messages.append({"role": "tool", "content": json.dumps(result)})
                session_store.save_messages(db, session_id, messages)

        conversation_logger.log(session_id, "ERROR: max tool iterations reached without a final reply")
        yield {
            "type": "done",
            "reply": "I'm having trouble completing that request — could you rephrase, or start over?",
        }
