import type { ChatMessage, FinalPayload, ResultFields, ResultStatus } from "@/types";

const blocked = new Set<ResultStatus>(["refused", "failed", "clarification", "empty"]);

export const RESULT_LABELS: Record<ResultStatus, string> = {
  success: "مكتمل",
  partial: "نتيجة جزئية",
  empty: "لا نتائج مطابقة",
  clarification: "يحتاج إلى توضيح",
  refused: "غير مسموح",
  failed: "تعذر التنفيذ",
};

export function hidesEvidence(status?: ResultStatus | null): boolean {
  return status != null && blocked.has(status);
}

export function hasStructuredResult(message: ResultFields): boolean {
  return Boolean(message.analysis || message.report || message.result_id);
}

/** Final-event mapping shared by the UI and transport tests. */
export function applyFinalResult(
  message: ChatMessage, final: FinalPayload, durationMs: number,
): ChatMessage {
  const deny = hidesEvidence(final.result_status);
  return {
    ...message,
    content: final.answer || "",
    result_status: final.result_status ?? null,
    analysis: deny ? null : final.analysis ?? null,
    report: deny ? null : final.report ?? null,
    warnings: Array.isArray(final.warnings) ? final.warnings : [],
    result_id: deny ? null : final.result_id ?? null,
    table: deny ? null : final.table ?? null,
    citations: deny ? [] : final.citations ?? [],
    agentTrace: deny ? [] : message.agentTrace,
    route: final.route,
    agents: final.agents,
    durationMs,
    isStreaming: false,
    stopped: false,
    error: null,
    structuredResultExpired: false,
  };
}

/** Preserve the conversation position, not structured evidence or its IDs. */
export function forLocalHistory(message: ChatMessage): ChatMessage {
  if (hasStructuredResult(message) || message.structuredResultExpired) {
    return {
      id: message.id,
      role: message.role,
      timestamp: message.timestamp,
      content: "النتيجة المنظمة متاحة في الجلسة الحية فقط. أعد الطلب لعرضها مجددًا.",
      structuredResultExpired: true,
    };
  }
  if (hidesEvidence(message.result_status)) {
    return { ...message, table: null, citations: [], agentTrace: [], result_id: null };
  }
  return message;
}
