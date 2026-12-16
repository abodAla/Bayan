import React from "react";
import { renderToString } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DocumentsOperationLock, DocumentsSettingsView } from "../DocumentsSettingsTab";
import {
  DOCX_CONTENT_TYPE, MAX_DOCUMENT_BYTES, PDF_CONTENT_TYPE, deleteDocument, listDocuments, uploadDocument,
  validateDocumentId, validateUploadFile,
} from "@/lib/documents-api";

const documentId = "a".repeat(64);
const summary = { document_id: documentId, tenant_id: "tenant-a", title: "لائحة القبول", document_type: "policy", security_level: "داخلي", status: "indexed", version_no: "1.0", indexed_at: "2026-12-09T00:00:00Z", chunk_count: 3 };

function installSession(roles = ["platform_admin"]): void {
  const values = new Map([["bayan.auth.token", "test-token"], ["bayan.auth.user", JSON.stringify({ roles })]]);
  vi.stubGlobal("window", { localStorage: { getItem: (key: string) => values.get(key) ?? null, setItem: (key: string, value: string) => values.set(key, value), removeItem: (key: string) => values.delete(key) } });
}
function response(status: number, body?: unknown): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("documents-api — القائمة والمصادقة", () => {
  it("يرسل Bearer ويقرأ قائمة فعلية", async () => {
    installSession(); const fetchMock = vi.fn().mockResolvedValue(response(200, [summary])); vi.stubGlobal("fetch", fetchMock);
    await expect(listDocuments()).resolves.toEqual([summary]);
    expect(fetchMock).toHaveBeenCalledWith("http://localhost:8000/api/v1/documents", expect.objectContaining({ method: "GET", headers: { Authorization: "Bearer test-token" } }));
  });
  it("يقبل الاستجابة الفارغة ولا يختلق بيانات", async () => {
    installSession(); vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(200, []))); await expect(listDocuments()).resolves.toEqual([]);
  });
  it("يعالج غياب المصادقة ورفض التفويض بالعربية", async () => {
    await expect(listDocuments()).rejects.toMatchObject({ status: 401 });
    installSession(); vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(403))); await expect(listDocuments()).rejects.toThrow("لا تملك صلاحية");
  });
  it("يرفض حمولة لا تطابق DocumentSummary", async () => {
    installSession(); vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(200, [{ title: "وهمي" }]))); await expect(listDocuments()).rejects.toThrow("بيانات غير صالحة");
  });
});

describe("documents-api — الرفع الحقيقي", () => {
  it("يرسل TXT خامًا مع اسم مشفر ونوع صحيح", async () => {
    installSession(); const fetchMock = vi.fn().mockResolvedValue(response(201, summary)); vi.stubGlobal("fetch", fetchMock);
    await uploadDocument(new File(["المادة الأولى"], "لائحة القبول.txt", { type: "text/plain" }));
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain(`/upload?${new URLSearchParams({ filename: "لائحة القبول.txt" }).toString()}`);
    expect(init.headers).toEqual({ Authorization: "Bearer test-token", "Content-Type": "text/plain" });
    expect(init.body).toBeInstanceOf(ArrayBuffer); expect(init.body).not.toBeInstanceOf(FormData);
  });
  it("يرسل DOCX الخام بنوع المحتوى الرسمي", async () => {
    installSession(); const fetchMock = vi.fn().mockResolvedValue(response(201, summary)); vi.stubGlobal("fetch", fetchMock);
    await uploadDocument(new File([new Uint8Array([80, 75])], "لائحة.docx", { type: DOCX_CONTENT_TYPE }));
    expect((fetchMock.mock.calls[0][1] as RequestInit).headers).toEqual({ Authorization: "Bearer test-token", "Content-Type": DOCX_CONTENT_TYPE });
  });
  it("يدعم PDF النصي ويرفض الامتدادات غير المدعومة والملف الكبير والاسم غير الصالح قبل الشبكة", async () => {
    installSession();
    const fetchMock = vi.fn().mockResolvedValue(response(201, summary));
    vi.stubGlobal("fetch", fetchMock);
    await uploadDocument(new File(["%PDF-1.4"], "لائحة.pdf", { type: PDF_CONTENT_TYPE }));
    expect((fetchMock.mock.calls[0][1] as RequestInit).headers).toEqual({
      Authorization: "Bearer test-token",
      "Content-Type": PDF_CONTENT_TYPE,
    });
    expect(() => validateUploadFile(new File(["x"], "ملف.exe"))).toThrow("TXT أو DOCX أو PDF");
    expect(() => validateUploadFile(new File([new Uint8Array(MAX_DOCUMENT_BYTES + 1)], "كبير.txt"))).toThrow("2 ميجابايت");
    expect(() => validateUploadFile(new File(["x"], "../secret.txt"))).toThrow("اسم الملف");
  });
  it("لا يعتبر غير 201 نجاحًا", async () => {
    installSession(); vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(200, summary)));
    await expect(uploadDocument(new File(["x"], "valid.txt"))).rejects.toMatchObject({ status: 200 });
  });
});

describe("documents-api — الحذف", () => {
  it("ينجح مع 204 دون JSON", async () => {
    installSession(); const fetchMock = vi.fn().mockResolvedValue(response(204)); vi.stubGlobal("fetch", fetchMock);
    await expect(deleteDocument(documentId)).resolves.toBeUndefined();
    expect(fetchMock).toHaveBeenCalledWith(`http://localhost:8000/api/v1/documents/${documentId}`, expect.objectContaining({ method: "DELETE" }));
  });
  it("يرفض المعرف التالف ويحافظ على فشل الخادم", async () => {
    expect(() => validateDocumentId("bad")).toThrow("معرّف المستند"); installSession(); vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(404))); await expect(deleteDocument(documentId)).rejects.toThrow("غير موجود");
  });
  it("يمنع تكرار العملية المتزامنة", () => {
    const lock = new DocumentsOperationLock(); expect(lock.tryStart()).toBe(true); expect(lock.tryStart()).toBe(false); lock.finish(); expect(lock.tryStart()).toBe(true);
  });
});

describe("documents-api — التصنيف الأمني للرفع", () => {
  it("يرفق security_level=داخلي في رابط الرفع عند اختيار التصنيف الداخلي", async () => {
    installSession();
    const fetchMock = vi.fn().mockResolvedValue(response(201, { ...summary, security_level: "داخلي" }));
    vi.stubGlobal("fetch", fetchMock);
    await uploadDocument(new File(["x"], "valid.txt"), "داخلي");
    const [url] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain(
      `/upload?${new URLSearchParams({ filename: "valid.txt", security_level: "داخلي" }).toString()}`
    );
  });
  it("يعتمد التصنيف عام افتراضيًا عند عدم تحديد تصنيف", async () => {
    installSession();
    const fetchMock = vi.fn().mockResolvedValue(response(201, summary));
    vi.stubGlobal("fetch", fetchMock);
    await uploadDocument(new File(["x"], "valid.txt"));
    const [url] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain(new URLSearchParams({ security_level: "عام" }).toString());
  });
});

describe("DocumentsSettingsView — محدد التصنيف الأمني", () => {
  it("يعرض خياري التصنيف مع «عام» محددًا افتراضيًا", () => {
    const html = renderToString(<DocumentsSettingsView documents={[summary]} loadState="success" canManage />);
    expect(html).toContain("التصنيف الأمني");
    expect(html).toContain("عام (متاح في المحادثة)");
    expect(html).toContain("داخلي (للإدارة فقط)");
    expect(html).toMatch(/id="documents-upload-security-public"[^>]*checked=""/);
    expect(html).not.toMatch(/id="documents-upload-security-internal"[^>]*checked=""/);
  });
  it("ينقل التحديد إلى «داخلي» عند اختياره", () => {
    const html = renderToString(
      <DocumentsSettingsView documents={[summary]} loadState="success" canManage securityLevel="داخلي" />
    );
    expect(html).toMatch(/id="documents-upload-security-internal"[^>]*checked=""/);
    expect(html).not.toMatch(/id="documents-upload-security-public"[^>]*checked=""/);
  });
  it("يعطّل خيارا التصنيف عن غير المصرح لهم", () => {
    const html = renderToString(<DocumentsSettingsView documents={[summary]} loadState="success" canManage={false} />);
    expect(html).toMatch(/id="documents-upload-security-public"[^>]*disabled=""/);
    expect(html).toMatch(/id="documents-upload-security-internal"[^>]*disabled=""/);
  });
});

describe("DocumentsSettingsView — العرض والوصول", () => {
  it("يميّز التحميل والخطأ والفراغ الناجح دون مستندات خيالية", () => {
    const loading = renderToString(<DocumentsSettingsView documents={[]} loadState="loading" canManage={false} />);
    const error = renderToString(<DocumentsSettingsView documents={[]} loadState="error" loadError="يلزم تسجيل الدخول" canManage={false} />);
    const empty = renderToString(<DocumentsSettingsView documents={[]} loadState="success" canManage={false} />);
    expect(loading).toContain("جارٍ تحميل المستندات"); expect(error).toContain("يلزم تسجيل الدخول"); expect(empty).toContain("أعاد الخادم قائمة فارغة بنجاح"); expect(empty).not.toContain("مستند تدريبي");
  });
  it("يعرض بيانات الخادم وخصائص الوصول ويعطل الإدارة دون دور", () => {
    const html = renderToString(<DocumentsSettingsView documents={[summary]} loadState="success" canManage={false} />);
    expect(html).toContain("لائحة القبول"); expect(html).toContain("مفهرس"); expect(html).toContain('aria-label="قائمة المستندات"'); expect(html).toContain('aria-describedby="documents-upload-hint"'); expect(html).toContain('disabled=""');
  });
  it("يحافظ على المستند ظاهرًا عند عرض خطأ حذف", () => {
    const html = renderToString(<DocumentsSettingsView documents={[summary]} loadState="success" canManage notice={{ tone: "error", message: "تعذر حذف المستند" }} />);
    expect(html).toContain("لائحة القبول"); expect(html).toContain("تعذر حذف المستند"); expect(html).toContain('role="alert"');
  });
});