import { useEffect, useRef, useState } from "react";
import { createSession, fetchHistory, resetSession, sendMessage } from "./api";
import { ChatInput } from "./components/ChatInput";
import { MessageBubble } from "./components/MessageBubble";
import { TypingIndicator } from "./components/TypingIndicator";
import type { ChatMessage } from "./types";

const SESSION_STORAGE_KEY = "credit-chat-session-id";
// Which customer this session verified itself as (echoed back by
// /chat/message once lookup_customer runs) — required alongside
// session_id for history/reset once a session is bound, see api.ts.
const CUSTOMER_STORAGE_KEY = "credit-chat-customer-number";

const WELCOME_MESSAGE: ChatMessage = {
  role: "assistant",
  content:
    "Hi, I'm your loan application assistant. To get started, could you share your customer number (e.g. CUS-0000021)?",
};

function App() {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [boundCustomerNumber, setBoundCustomerNumber] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [isSending, setIsSending] = useState(false);
  // True once the reply has started streaming in (an assistant bubble
  // exists and is growing) — distinct from isSending, which also covers
  // the silent stretch while the model is still deciding/making tool
  // calls, before any visible text exists yet.
  const [isStreamingReply, setIsStreamingReply] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const initRef = useRef(false);
  const scrollAnchorRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (initRef.current) return;
    initRef.current = true;

    const existing = localStorage.getItem(SESSION_STORAGE_KEY);
    const existingCustomer = localStorage.getItem(CUSTOMER_STORAGE_KEY);
    if (existing) {
      fetchHistory(existing, existingCustomer)
        .then((history) => {
          setSessionId(existing);
          setBoundCustomerNumber(existingCustomer);
          setMessages(history.length > 0 ? history : [WELCOME_MESSAGE]);
        })
        .catch(() => startNewSession());
    } else {
      startNewSession();
    }
  }, []);

  useEffect(() => {
    scrollAnchorRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, isSending]);

  async function startNewSession() {
    try {
      const id = await createSession();
      localStorage.setItem(SESSION_STORAGE_KEY, id);
      localStorage.removeItem(CUSTOMER_STORAGE_KEY);
      setSessionId(id);
      setBoundCustomerNumber(null);
      setMessages([WELCOME_MESSAGE]);
      setError(null);
    } catch {
      setError("Could not reach the credit management backend. Is it running on :8000?");
    }
  }

  async function handleNewConversation() {
    if (sessionId) await resetSession(sessionId, boundCustomerNumber).catch(() => undefined);
    await startNewSession();
  }

  async function handleSend(text: string) {
    if (!sessionId) return;
    setMessages((prev) => [...prev, { role: "user", content: text }]);
    setIsSending(true);
    setError(null);

    // Accumulated OUTSIDE any setState updater, so by the time an updater
    // runs it's just reading a stable, already-computed value — safe to
    // call twice with identical results, which React 18 StrictMode
    // deliberately does in dev to catch impure updaters. An earlier
    // version mutated a plain `let` flag *inside* the updater itself; under
    // that double-invocation the "is this the first delta" check flipped
    // on the throwaway call, so the real update appended the delta onto
    // the wrong (the user's own) message instead of a new assistant one.
    let accumulated = "";

    // Replaces the in-progress bubble (marked `streaming: true`) if the
    // last message already is one, otherwise appends a new one — decided
    // from `prev` itself, not an external flag, so it can't drift from
    // reality no matter how many times React calls it.
    function upsertStreamingBubble(content: string) {
      setMessages((prev) => {
        const last = prev[prev.length - 1];
        if (last?.role === "assistant" && last.streaming) {
          const next = [...prev];
          next[next.length - 1] = { role: "assistant", content, streaming: true };
          return next;
        }
        return [...prev, { role: "assistant", content, streaming: true }];
      });
    }

    try {
      await sendMessage(sessionId, text, (event) => {
        if (event.type === "delta") {
          accumulated += event.text;
          setIsStreamingReply(true);
          upsertStreamingBubble(accumulated);
        } else if (event.type === "done") {
          setMessages((prev) => {
            const last = prev[prev.length - 1];
            if (last?.role === "assistant" && last.streaming) {
              const next = [...prev];
              next[next.length - 1] = { role: "assistant", content: event.reply };
              return next;
            }
            return [...prev, { role: "assistant", content: event.reply }];
          });
          if (event.bound_customer_number) {
            setBoundCustomerNumber(event.bound_customer_number);
            localStorage.setItem(CUSTOMER_STORAGE_KEY, event.bound_customer_number);
          }
        } else if (event.type === "error") {
          setError(event.message);
        }
      });
    } catch {
      setError("The assistant didn't respond — please try again.");
    } finally {
      setIsSending(false);
      setIsStreamingReply(false);
    }
  }

  return (
    <div className="flex h-screen flex-col bg-slate-100">
      <header className="flex items-center justify-between border-b border-slate-200 bg-white px-4 py-3 shadow-sm">
        <div>
          <h1 className="text-base font-semibold text-slate-900">Credit Management Assistant</h1>
          <p className="text-xs text-slate-500">Personal · Home · Vehicle · Education loans</p>
        </div>
        <button
          type="button"
          onClick={handleNewConversation}
          className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:bg-slate-50"
        >
          New conversation
        </button>
      </header>

      <main className="flex-1 space-y-3 overflow-y-auto px-4 py-4">
        {messages.map((message, index) => (
          <MessageBubble key={index} message={message} />
        ))}
        {isSending && !isStreamingReply && <TypingIndicator />}
        {error && (
          <div className="mx-auto max-w-[75%] rounded-xl bg-red-50 px-4 py-2 text-center text-sm text-red-700 ring-1 ring-red-200">
            {error}
          </div>
        )}
        <div ref={scrollAnchorRef} />
      </main>

      <ChatInput disabled={isSending || !sessionId} onSend={handleSend} />
    </div>
  );
}

export default App;
