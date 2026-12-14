/**
 * أنواع مشتركة لواجهة بيان البرمجية وعقود المحادثة الدستورية (SSE).
 */

export interface ComponentStatus {
  [name: string]: "up" | "down";
}

export interface HealthResponse {
  status: "ok" | "degraded";
  version: string;
  components: ComponentStatus;
}

/** حالة تنفيذ الوكيل */
export type AgentStatus = "done" | "failed" | "skipped" | string;

/**
 * عقد أثر تنفيذ الوكيل (AgentTraceEntry)
 * متطابق حرفياً مع backend/app/schemas/chat.py و backend/app/core/events.py
 */
export interface AgentTraceEntry {
  agent: string;
  note: string;
  status?: AgentStatus;
  sql?: string | null;
  rows_count?: number | null;
  duration_ms?: number | null;
}

/**
 * عقد المصدر المرجعي المسترجع في مسار RAG (CitationItem — Sprint 2)
 * متطابق حرفياً مع backend/app/schemas/chat.py: CitationItem
 */
export interface CitationItem {
  doc_id: string;
  doc_title: string;
  section?: string | null;
  page?: number | null;
  excerpt: string;
  score?: number | null;
}

/**
 * جدول نتائج الاستعلام (TablePayload)
 * متطابق حرفياً مع backend/app/schemas/chat.py
 */
export interface TablePayload {
  columns: string[];
  rows: unknown[][];
  truncated: boolean;
}

/**
 * دور واحد من سياق المحادثة السابق — يُرسل ليفهم المشرف الإحالات والضمائر
 * متطابق مع backend/app/schemas/chat.py: ChatTurn
 */
export interface ChatTurn {
  role: "user" | "assistant";
  content: string;
}

/**
 * طلب المحادثة الموجه إلى /api/v1/chat/stream
 * متطابق مع backend/app/schemas/chat.py: ChatRequest
 */
export interface ChatRequest {
  question: string;
  conversation_id?: string | null;
  /** آخر أدوار المحادثة السابقة (بحد 10) — لفهم الإحالات والضمائر */
  history?: ChatTurn[];
}

/**
 * حمولة حدث meta في تدفق SSE
 * متطابق مع backend/app/core/events.py: MetaPayload
 */
export interface MetaPayload {
  conversation_id: string;
  provider: string;
  model: string;
  mode: string;
}

/**
 * حمولة حدث agent_end في تدفق SSE
 * متطابق مع backend/app/core/events.py: AgentEndPayload
 */
export interface AgentEndPayload {
  agent: string;
  status: AgentStatus;
  note: string;
  sql?: string | null;
  rows_count?: number | null;
  duration_ms?: number | null;
}

/** Sprint 3 result contracts — additive; ADR-009 review required. */
export type ResultStatus = "success" | "empty" | "partial" | "clarification" | "refused" | "failed";
export type Coverage = "complete_for_query" | "truncated" | "unknown";
export type MetricOperation =
  | "count" | "sum" | "mean" | "median" | "min" | "max" | "stddev"
  | "difference" | "percent_change" | "share" | "other";
export type MetricStatus = "computed" | "undefined" | "insufficient_data";
export type ChartType = "line" | "bar" | "pie" | "scatter" | "histogram";

export interface WarningItem {
  code: string;
  message: string;
}

export interface MetricComparison {
  previous_value?: string | null;
  current_value?: string | null;
  previous_label: string;
  current_label: string;
}

export interface MetricItem {
  id: string;
  label: string;
  value: string | null; // decimal string, never round through Number
  unit?: string | null;
  operation: MetricOperation;
  scope: string;
  status: MetricStatus;
  comparison?: MetricComparison | null;
}

export interface ChartPoint {
  x: number;
  y: number;
}

export type ChartSeries =
  | { name: string; values: (number | null)[]; points?: null }
  | { name: string; points: ChartPoint[]; values?: null };

export interface ChartPayload {
  id: string;
  type: ChartType;
  title: string;
  x_label?: string | null;
  y_label?: string | null;
  unit?: string | null;
  categories?: string[];
  series: ChartSeries[];
}

export interface OutlierItem {
  metric_label: string;
  observation_label: string;
  value: string;
  method: string;
  lower: string;
  upper: string;
  interpretation: string;
}

export interface AnalysisPayload {
  summary: string;
  metrics?: MetricItem[];
  charts?: ChartPayload[];
  outliers?: OutlierItem[];
  coverage: Coverage;
}

export interface ReportSection {
  title: string;
  text: string;
}

export interface ReportPayload {
  report_id?: string | null;
  title: string;
  summary: string;
  period?: string | null;
  sections?: ReportSection[];
  metrics?: MetricItem[];
  tables?: TablePayload[];
  charts?: ChartPayload[];
  citations?: CitationItem[];
  warnings?: WarningItem[];
}

/** Same wire names in REST, SSE, and the optional message fields. */
export interface ResultFields {
  result_status?: ResultStatus | null;
  analysis?: AnalysisPayload | null;
  report?: ReportPayload | null;
  warnings?: WarningItem[];
  result_id?: string | null;
}

/**
 * حمولة حدث final في تدفق SSE
 * متطابق مع backend/app/core/events.py: FinalPayload
 */
export interface FinalPayload extends ResultFields {
  conversation_id: string;
  answer: string;
  route: string;
  agents: string[];
  table?: TablePayload | null;
  citations?: CitationItem[];
}

/**
 * حمولة حدث error في تدفق SSE
 * متطابق مع backend/app/core/events.py: ErrorPayload
 */
export interface ErrorPayload {
  code: string;
  message: string;
}

/**
 * استجابة المحادثة العادية غير المتدفقة
 */
export interface ChatResponse extends ResultFields {
  conversation_id: string;
  question: string;
  answer: string;
  route: string;
  agent_trace: AgentTraceEntry[];
  table?: TablePayload | null;
  citations?: CitationItem[];
}

/**
 * دوال الاستدعاء الرجعي لأحداث SSE
 */
export interface SSEEventCallbacks {
  onMeta?: (data: MetaPayload) => void;
  onAgentEnd?: (data: AgentEndPayload) => void;
  onFinal?: (data: FinalPayload) => void;
  onError?: (data: ErrorPayload) => void;
  onDisconnect?: (reason: string) => void;
}

/**
 * نموذج رسالة المحادثة في واجهة المستخدم
 */
export interface ChatMessage extends ResultFields {
  id: string;
  role: "user" | "assistant";
  content: string;
  timestamp: number;
  table?: TablePayload | null;
  citations?: CitationItem[];
  agentTrace?: AgentTraceEntry[];
  route?: string;
  agents?: string[];
  durationMs?: number | null;
  /** Structured evidence is not persisted in browser history. */
  structuredResultExpired?: boolean;
  isStreaming?: boolean;
  /** Set when the reader stopped the stream before the answer completed. */
  stopped?: boolean;
  error?: ErrorPayload | null;
}
