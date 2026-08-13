export type ChatRole = "user" | "assistant";

export interface ChatMessage {
  role: ChatRole;
  content: string;
  // Client-only marker for the bubble currently growing via SSE deltas —
  // never sent to or received from the backend, cleared once the reply
  // is done. Exists so "is this the bubble I should keep extending"
  // can be answered by looking at `prev` itself (data), not an external
  // mutable flag — see App.tsx's handleSend for why that distinction
  // matters under React StrictMode's double-invoked updaters.
  streaming?: boolean;
}

export interface NewSessionResponse {
  session_id: string;
}

// One SSE event from POST /chat/message — see api/chat.py's send_message
// docstring for the exact shapes. "delta" arrives zero or more times as
// the reply streams in, followed by exactly one "done" or "error".
export type ChatStreamEvent =
  | { type: "delta"; text: string }
  | { type: "error"; message: string }
  | { type: "done"; session_id: string; reply: string; bound_customer_number: string | null };
