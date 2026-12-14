import { afterEach, describe, expect, it, vi } from "vitest";
import type { ChatMessage, FinalPayload } from "@/types";
import { applyFinalResult, forLocalHistory } from "../structured-result";
import { saveSession, loadSession } from "../chat-session";
import { saveConversation, loadConversation } from "../chat-history";
import fixture from "../../../../../evaluation/fixtures/sprint3_final.json";

const initial: ChatMessage = {
  id: "m", role: "assistant", content: "", timestamp: 1, isStreaming: true,
};
const final = fixture as FinalPayload;
afterEach(() => vi.unstubAllGlobals());

describe("structured results in live chat", () => {
  it("maps the actual SSE fields without rounding or discarding them", () => {
    const message = applyFinalResult(initial, final, 123);
    expect(message.analysis).toEqual(final.analysis);
    expect(message.result_status).toBe("success");
    expect(message.isStreaming).toBe(false);
    expect(message.durationMs).toBe(123);
  });
  it.each(["refused", "failed", "empty", "clarification"] as const)(
    "suppresses stale evidence for %s", (status) => {
      const message = applyFinalResult(initial, { ...final, result_status: status }, 1);
      expect(message.analysis).toBeNull();
      expect(message.report).toBeNull();
      expect(message.table).toBeNull();
      expect(message.citations).toEqual([]);
      expect(message.agentTrace).toEqual([]);
    },
  );
  it("does not retain stale evidence on a legacy final", () => {
    const previous = applyFinalResult(initial, final, 1);
    const message = applyFinalResult(previous, {
      answer: "OK", route: "supervisor", agents: [], conversation_id: "c",
    }, 2);
    expect(message.analysis).toBeNull();
    expect(message.table).toBeNull();
  });
  it("does not write structured evidence to either browser store", () => {
    const store = new Map<string, string>();
    vi.stubGlobal("window", { localStorage: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => store.set(k, v),
      removeItem: (k: string) => store.delete(k),
    }});
    const live = applyFinalResult(initial, final, 1);
    const session = { conversationId: "c", meta: null, messages: [live] };
    saveSession(session);
    saveConversation("c", session);
    expect(loadSession()?.messages[0].structuredResultExpired).toBe(true);
    expect(loadConversation("c")?.messages[0].analysis).toBeUndefined();
    const stored = [...store.values()].join(" ");
    expect(stored).not.toContain("100000");
    expect(stored).not.toContain("chart-revenue");
    expect(stored).not.toContain(final.answer);
    expect(live.analysis).toEqual(final.analysis);
    expect(forLocalHistory(initial)).toEqual(initial);
  });
});
