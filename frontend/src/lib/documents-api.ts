import { getStoredToken } from "@/lib/auth";
import { getApiBaseUrl } from "@/lib/chat/sse-client";

export interface DocumentSummary {
  document_id: string;
  tenant_id: string;
  title: string;
  document_type: string;
  security_level: string;
  status: string;
  version_no: string;
  indexed_at: string | null;
  chunk_count: number;
}

export const MAX_DOCUMENT_BYTES = 2 * 1024 * 1024;
export const DOCX_CONTENT_TYPE =
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
export const PDF_CONTENT_TYPE = "application/pdf";

/** التصنيف الأمني للرفع — عام متاح في المحادثة، وداخلي للإدارة فقط. */
export type DocumentSecurityLevel = "عام" | "داخلي";

const DOCUMENT_ID_PATTERN = /^[a-f0-9]{64}$/;

const STATUS_MESSAGES: Record<number, string> = {
  400: "تعذر تنفيذ طلب المستندات بسبب بيانات غير صالحة.",
  401: "يلزم تسجيل الدخول للوصول إلى المستندات.",
  403: "لا تملك صلاحية تنفيذ هذه العملية على المستندات.",
  404: "المستند المطلوب غير موجود أو لم يعد متاحًا.",
  409: "إعداد خدمة الفهرسة لا يتوافق مع المستند الحالي.",
  413: "حجم الملف يتجاوز الحد المسموح وهو 2 ميجابايت.",
  415: "صيغة المستند غير مدعومة. استخدم TXT أو DOCX أو PDF فقط.",
  422: "الملف أو بيانات الطلب غير صالحة للفهرسة.",
  500: "تعذرت عملية المستندات بسبب خطأ في الخادم.",
  503: "خدمة فهرسة المستندات غير متاحة مؤقتًا.",
};

export class DocumentsApiError extends Error {
  readonly status: number | null;

  constructor(message: string, status: number | null = null) {
    super(message);
    this.name = "DocumentsApiError";
    this.status = status;
  }
}

function requireToken(): string {
  const token = getStoredToken();
  if (!token) throw new DocumentsApiError(STATUS_MESSAGES[401], 401);
  return token;
}

function documentsUrl(path = ""): string {
  return `${getApiBaseUrl()}/api/v1/documents${path}`;
}

function requestHeaders(token: string, contentType?: string): HeadersInit {
  return {
    Authorization: `Bearer ${token}`,
    ...(contentType ? { "Content-Type": contentType } : {}),
  };
}

function errorForStatus(status: number): DocumentsApiError {
  return new DocumentsApiError(
    STATUS_MESSAGES[status] ?? "تعذر إكمال عملية المستندات. حاول مرة أخرى.",
    status
  );
}

async function fetchDocuments(input: RequestInfo | URL, init: RequestInit): Promise<Response> {
  try {
    return await fetch(input, init);
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new DocumentsApiError("تعذر الاتصال بخدمة المستندات. تحقق من الشبكة ثم أعد المحاولة.");
  }
}

function isDocumentSummary(value: unknown): value is DocumentSummary {
  if (!value || typeof value !== "object") return false;
  const item = value as Partial<DocumentSummary>;
  return (
    typeof item.document_id === "string" &&
    DOCUMENT_ID_PATTERN.test(item.document_id) &&
    typeof item.tenant_id === "string" &&
    typeof item.title === "string" &&
    typeof item.document_type === "string" &&
    typeof item.security_level === "string" &&
    typeof item.status === "string" &&
    typeof item.version_no === "string" &&
    (item.indexed_at === null || typeof item.indexed_at === "string") &&
    typeof item.chunk_count === "number" &&
    Number.isInteger(item.chunk_count) &&
    item.chunk_count >= 0
  );
}

function parseDocument(value: unknown): DocumentSummary {
  if (!isDocumentSummary(value)) {
    throw new DocumentsApiError("أعادت خدمة المستندات بيانات غير صالحة.");
  }
  return value;
}

export function validateDocumentId(documentId: string): void {
  if (!DOCUMENT_ID_PATTERN.test(documentId)) {
    throw new DocumentsApiError("معرّف المستند غير صالح.");
  }
}

export function validateUploadFile(file: File): {
  filename: string;
  contentType: string;
} {
  const filename = file.name.normalize("NFC").trim();
  if (
    !filename ||
    filename.length > 250 ||
    [...filename].some((character) => "/\\:".includes(character) || !/\P{C}/u.test(character))
  ) {
    throw new DocumentsApiError("اسم الملف غير صالح.");
  }
  if (file.size > MAX_DOCUMENT_BYTES) {
    throw new DocumentsApiError(STATUS_MESSAGES[413], 413);
  }
  if (file.size === 0) {
    throw new DocumentsApiError("الملف فارغ ولا يمكن فهرسته.", 422);
  }

  const extension = filename.slice(filename.lastIndexOf(".")).toLowerCase();
  if (extension === ".txt") return { filename, contentType: "text/plain" };
  if (extension === ".docx") return { filename, contentType: DOCX_CONTENT_TYPE };
  if (extension === ".pdf") return { filename, contentType: PDF_CONTENT_TYPE };
  throw new DocumentsApiError(STATUS_MESSAGES[415], 415);
}

export async function listDocuments(signal?: AbortSignal): Promise<DocumentSummary[]> {
  const token = requireToken();
  const response = await fetchDocuments(documentsUrl(), {
    method: "GET",
    headers: requestHeaders(token),
    cache: "no-store",
    signal,
  });
  if (!response.ok) throw errorForStatus(response.status);

  const payload = (await response.json().catch(() => null)) as unknown;
  if (!Array.isArray(payload)) {
    throw new DocumentsApiError("أعادت خدمة المستندات قائمة غير صالحة.");
  }
  return payload.map(parseDocument);
}

export async function uploadDocument(
  file: File,
  securityLevel: DocumentSecurityLevel = "عام"
): Promise<DocumentSummary> {
  const token = requireToken();
  const { filename, contentType } = validateUploadFile(file);
  const query = new URLSearchParams({ filename, security_level: securityLevel });
  const body = await file.arrayBuffer();
  const response = await fetchDocuments(documentsUrl(`/upload?${query.toString()}`), {
    method: "POST",
    headers: requestHeaders(token, contentType),
    body,
    cache: "no-store",
  });
  if (response.status !== 201) throw errorForStatus(response.status);
  return parseDocument(await response.json().catch(() => null));
}

export async function deleteDocument(documentId: string): Promise<void> {
  validateDocumentId(documentId);
  const token = requireToken();
  const response = await fetchDocuments(documentsUrl(`/${documentId}`), {
    method: "DELETE",
    headers: requestHeaders(token),
    cache: "no-store",
  });
  if (response.status !== 204) throw errorForStatus(response.status);
}