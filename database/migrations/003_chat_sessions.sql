-- ============================================================================
-- Chat session persistence
--
-- Moves chat conversation state out of the credit-management service's
-- process memory (see services/credit_management/app/chat/session_store.py)
-- into Postgres, so a service restart doesn't drop every in-flight
-- conversation and the service can run more than one worker/instance
-- without a customer's follow-up message landing on a worker that never
-- saw the rest of the conversation.
--
-- Deliberately its own schema, not folded into `lending` or `core`: this is
-- application/session state (conversation transcript, which customer a
-- session has verified itself as), not an operational banking record — it
-- carries no computed credit value and nothing here is a source of truth
-- for money movement or decisions, consistent with the rest of this
-- schema's discipline.
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS chat;

CREATE TABLE chat.sessions (
  session_id         VARCHAR(64) PRIMARY KEY,
  messages           JSONB NOT NULL DEFAULT '[]'::jsonb,
  bound_customer_id  BIGINT REFERENCES core.customers(customer_id),
  created_at         TIMESTAMP NOT NULL DEFAULT now(),
  updated_at         TIMESTAMP NOT NULL DEFAULT now()
);

-- Supports the periodic stale-session cleanup job (app/scheduler.py) that
-- replaces the old in-memory store's implicit "process restart wipes it
-- all" bound on growth with an explicit TTL sweep.
CREATE INDEX idx_chat_sessions_updated_at ON chat.sessions(updated_at);
