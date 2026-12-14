import { describe, expect, it } from "vitest";
import type { ChatMessage, ChatResponse, FinalPayload, ResultFields } from "@/types";
import fixture from "../../../../../evaluation/fixtures/sprint3_final.json";
import { parseSseFrame } from "../sse-client";

describe("Sprint 3 additive contracts", () => {
  it("keeps the shared structured result in a final SSE frame", () => {
    const raw = parseSseFrame("event: final\ndata: " + JSON.stringify(fixture) + "\n\n");
    expect(raw?.event).toBe("final");
    const final = raw?.data as FinalPayload;
    expect(final.analysis?.metrics?.[0].value).toBe("20");
    expect(final.analysis?.charts?.[0].series[0].values).toEqual([100000, 120000]);
    expect(final.result_status).toBe("success");
  });

  it("accepts the legacy response and the same new fields on both transports", () => {
    const fields = {
      result_status: "partial",
      warnings: [{ code: "truncated_data", message: "Incomplete data" }],
      analysis: {
        summary: "Revenue", coverage: "truncated",
        metrics: [{
          id: "growth", label: "Growth", value: "20.1234567890123456789",
          operation: "percent_change", scope: "Period", status: "computed",
        }],
        charts: [{
          id: "chart", type: "scatter", title: "Plot", categories: [],
          series: [{ name: "Revenue", points: [{ x: 1, y: 2 }] }],
        }],
      },
    } satisfies ResultFields;
    const legacy: FinalPayload = {
      conversation_id: "c", answer: "OK", route: "supervisor", agents: [],
    };
    const final: FinalPayload = { ...legacy, ...fields };
    const rest: ChatResponse = {
      conversation_id: "c", answer: "OK", question: "Question", route: "supervisor",
      agent_trace: [], ...fields,
    };
    const message: ChatMessage = {
      id: "m", role: "assistant", content: final.answer, timestamp: 0, ...fields,
    };
    expect(final.analysis).toEqual(rest.analysis);
    expect(message.analysis?.metrics?.[0].value).toBe("20.1234567890123456789");
    expect(legacy.analysis).toBeUndefined();
  });
});
