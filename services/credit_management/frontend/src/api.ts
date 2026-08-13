import type { ChatMessage, ChatStreamEvent, NewSessionResponse } from "./types";

const BASE_URL = "http://localhost:8000";

async function parseOrThrow<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const body = await response.text().catch(() => "");
    throw new Error(`${response.status} ${response.statusText}: ${body}`);
  }
  return response.json() as Promise<T>;
}

export async function createSession(): Promise<string> {
  const response = await fetch(`${BASE_URL}/chat/session`, { method: "POST" });
  const body = await parseOrThrow<NewSessionResponse>(response);
  return body.session_id;
}

// Streams the reply as it's generated: onEvent fires for each SSE frame
// (see ChatStreamEvent) in order — "delta"* then one "done"/"error". The
// returned promise resolves once the stream ends (not once the reply is
// complete in the response body sense — those are the same moment here,
// but the distinction matters if this endpoint ever adds events after "done").
export async function sendMessage(
  sessionId: string,
  message: string,
  onEvent: (event: ChatStreamEvent) => void,
): Promise<void> {
  const response = await fetch(`${BASE_URL}/chat/message`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, message }),
  });
  if (!response.ok || !response.body) {
    const body = await response.text().catch(() => "");
    throw new Error(`${response.status} ${response.statusText}: ${body}`);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const frames = buffer.split("\n\n");
    buffer = frames.pop() ?? "";
    for (const frame of frames) {
      const dataLine = frame.split("\n").find((line) => line.startsWith("data: "));
      if (!dataLine) continue;
      onEvent(JSON.parse(dataLine.slice("data: ".length)) as ChatStreamEvent);
    }
  }
}

// customerNumber is only required once the session has verified itself as
// a specific customer (see api/chat.py's _check_session_ownership) — the
// backend rejects a verified session's history/reset without it. Passed
// through as a query param, echoed back to us on every sendMessage() reply.
export async function fetchHistory(sessionId: string, customerNumber: string | null): Promise<ChatMessage[]> {
  const query = customerNumber ? `?customer_number=${encodeURIComponent(customerNumber)}` : "";
  const response = await fetch(`${BASE_URL}/chat/session/${sessionId}/history${query}`);
  return parseOrThrow<ChatMessage[]>(response);
}

export async function resetSession(sessionId: string, customerNumber: string | null): Promise<void> {
  const query = customerNumber ? `?customer_number=${encodeURIComponent(customerNumber)}` : "";
  await fetch(`${BASE_URL}/chat/session/${sessionId}${query}`, { method: "DELETE" });
}
