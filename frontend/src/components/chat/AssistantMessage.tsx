"use client";

import { useState } from "react";
import type { ChatMessage } from "@/types";
import { ResultsTable } from "./ResultsTable";
import { StructuredResult } from "./StructuredResult";
import { hasStructuredResult, hidesEvidence, RESULT_LABELS } from "@/lib/chat/structured-result";
import { CitationsList } from "./CitationsList";
import { StreamingIndicator } from "./StreamingIndicator";
import { ErrorMessage } from "./ErrorMessage";
import { SQLCodeBlock } from "./SQLCodeBlock";
import { AGENT_LABELS, phaseLabelFor } from "./answer-path";
import { copyText } from "@/lib/chat/clipboard";
import { formatDuration, formatMessageTime } from "@/lib/chat/format";
import {
  Check,
  ChevronDown,
  ChevronUp,
  Clock,
  Copy,
  RefreshCw,
  Route,
  Terminal,
} from "lucide-react";

interface AssistantMessageProps {
  message: ChatMessage;
  onRetry?: () => void;
  onRegenerate?: () => void;
  isLatest?: boolean;
  canRetry?: boolean;
  canRegenerate?: boolean;
  className?: string;
}

type AnswerState = "running" | "done" | "failed" | "stopped";

const STATE_LABELS: Record<AnswerState, string> = {
  running: "جارٍ المعالجة",
  done: "مكتمل",
  failed: "فشل",
  stopped: "متوقف",
};

export function AssistantMessage({
  message,
  onRetry,
  onRegenerate,
  isLatest = false,
  canRetry = false,
  canRegenerate = false,
  className = "",
}: AssistantMessageProps) {
  const [sqlOpen, setSqlOpen] = useState(false);
  const [copied, setCopied] = useState(false);

  const hasContent = Boolean(message.content && message.content.trim());
  const denied = hidesEvidence(message.result_status);
  const structured = !denied && Boolean(message.analysis || message.report);
  const hasStructuredEvidence = hasStructuredResult(message);
  const hasTable = !denied && Boolean(message.table);
  const citations = denied ? [] : message.citations || [];
  const hasCitations = citations.length > 0;
  const traces = denied ? [] : message.agentTrace || [];

  // استعلام SQL الحقيقي المنفَّذ — شفافية تقنية يتحكم بها المستخدم بنفسه
  const sqlEntry = [...traces].reverse().find((trace) => typeof trace.sql === "string" && trace.sql.trim());
  const sql = sqlEntry?.sql?.trim() || "";

  const state: AnswerState = message.error
    ? "failed"
    : message.isStreaming
      ? "running"
      : message.stopped
        ? "stopped"
        : "done";

  const duration = formatDuration(message.durationMs);
  const showActions = state === "done" && !denied && !message.structuredResultExpired
    && (hasContent || hasTable || hasCitations || structured);
  const statusLabel = state === "done" && message.result_status
    ? RESULT_LABELS[message.result_status] ?? STATE_LABELS[state] : STATE_LABELS[state];
  const lastAgent = message.isStreaming ? traces[traces.length - 1]?.agent : undefined;

  const handleCopyAnswer = async () => {
    const ok = await copyText(message.content || "");
    setCopied(ok);
    if (ok) setTimeout(() => setCopied(false), 2000);
  };

  return (
    <section
      className={`cx-answer ${isLatest ? "is-latest" : ""} ${className}`}
      aria-label="إجابة بيان"
      aria-busy={message.isStreaming || undefined}
    >
      <header className="cx-answer-head">
        <span className="cx-author">إجابة بيان</span>
        <span className={`cx-state is-${state}`} data-result-status={message.result_status || undefined}>
          {message.structuredResultExpired ? "نتيجة سابقة" : statusLabel}
        </span>
      </header>

      {message.isStreaming && !hasContent && (
        <StreamingIndicator
          startTime={message.timestamp}
          message={phaseLabelFor(lastAgent)}
        />
      )}

      {state === "stopped" && !hasContent && (
        <div className="cx-stopped">تم إيقاف الطلب قبل اكتمال الإجابة.</div>
      )}

      {structured && !message.isStreaming ? <>
        <StructuredResult key={message.report ? "report" : "analysis"} message={message}/>
        {hasContent && <details className="ba-answer-transcript">
          <summary>نص الإجابة الكامل</summary>
          <p className="cx-answer-text">{message.content}</p>
        </details>}
      </> : <>
        {hasContent && <p className="cx-answer-text">{message.content}</p>}
        <StructuredResult message={message}/>
        {hasTable && <ResultsTable table={message.table} allowExport={!hasStructuredEvidence} />}
        {hasCitations && <CitationsList citations={citations} />}
      </>}

      {message.error && (
        <ErrorMessage error={message.error} onRetry={canRetry ? onRetry : undefined} />
      )}

      {showActions && (
        <div className="cx-answer-actions">
          {hasContent && (
            <button
              type="button"
              className="cx-act"
              onClick={handleCopyAnswer}
              data-done={copied ? "true" : undefined}
              aria-label={copied ? "تم نسخ الإجابة" : "نسخ نص الإجابة"}
            >
              {copied ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
              <span>{copied ? "تم النسخ" : "نسخ الإجابة"}</span>
            </button>
          )}

          {canRegenerate && onRegenerate && (
            <button type="button" className="cx-act" onClick={onRegenerate}>
              <RefreshCw size={13} aria-hidden="true" />
              <span>إعادة التوليد</span>
            </button>
          )}
        </div>
      )}

      {sql && (
        <div className="cx-disclosures">
          <div>
            <button
              type="button"
              className="cx-toggle"
              onClick={() => setSqlOpen((value) => !value)}
              aria-expanded={sqlOpen}
              aria-controls={`cx-sql-${message.id}`}
            >
              <Terminal size={15} aria-hidden="true" />
              <span>استعلام SQL</span>
              {sqlOpen ? (
                <ChevronUp size={16} className="cx-chevron" aria-hidden="true" />
              ) : (
                <ChevronDown size={16} className="cx-chevron" aria-hidden="true" />
              )}
            </button>
            {sqlOpen && (
              <div id={`cx-sql-${message.id}`} style={{ marginTop: 8 }}>
                <SQLCodeBlock sql={sql} />
              </div>
            )}
          </div>
        </div>
      )}

      {!message.isStreaming && !message.error && (
        <footer className="cx-foot">
          {!denied && message.agents && message.agents.length > 0 && (
            <span>
              <Route size={12} aria-hidden="true" />
              اكتمل عبر: {message.agents.map((agent) => AGENT_LABELS[agent] ?? agent).join(" ← ")}
            </span>
          )}
          {duration && (
            <span>
              <Clock size={12} aria-hidden="true" />
              {duration}
            </span>
          )}
          <time dateTime={new Date(message.timestamp).toISOString()}>
            {formatMessageTime(message.timestamp)}
          </time>
        </footer>
      )}
    </section>
  );
}
