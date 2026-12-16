"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { AlertCircle, FileText, FolderOpen, Loader2, RefreshCw, ShieldCheck, Trash2, UploadCloud } from "lucide-react";
import { getStoredUser } from "@/lib/auth";
import {
  deleteDocument,
  listDocuments,
  uploadDocument,
  validateUploadFile,
  type DocumentSecurityLevel,
  type DocumentSummary,
} from "@/lib/documents-api";

export type DocumentsLoadState = "loading" | "success" | "error";
export type OperationNotice = { tone: "success" | "error"; message: string } | null;

export class DocumentsOperationLock {
  private active = false;
  tryStart(): boolean { if (this.active) return false; this.active = true; return true; }
  finish(): void { this.active = false; }
}

const STATUS_LABELS: Record<string, string> = { indexed: "مفهرس", indexing: "جارٍ الفهرسة", failed: "تعذرت الفهرسة" };

function typeLabel(document: DocumentSummary): string {
  return document.document_type === "policy" ? "لائحة" : document.document_type;
}

export interface DocumentsSettingsViewProps {
  documents: DocumentSummary[];
  loadState: DocumentsLoadState;
  loadError?: string | null;
  canManage: boolean;
  selectedFile?: File | null;
  securityLevel?: DocumentSecurityLevel;
  uploading?: boolean;
  deletingId?: string | null;
  notice?: OperationNotice;
  onRefresh?: () => void;
  onFileChange?: (file: File | null) => void;
  onSecurityLevelChange?: (level: DocumentSecurityLevel) => void;
  onUpload?: () => void;
  onDelete?: (document: DocumentSummary) => void;
  className?: string;
}

export function DocumentsSettingsView({
  documents, loadState, loadError, canManage, selectedFile, securityLevel = "عام", uploading = false, deletingId = null,
  notice = null, onRefresh, onFileChange, onSecurityLevelChange, onUpload, onDelete, className = "",
}: DocumentsSettingsViewProps) {
  const isLoading = loadState === "loading";
  const operationBusy = uploading || deletingId !== null;
  return (
    <div className={`space-y-6 ${className}`.trim()}>
      <section className="rounded-2xl border border-[#E2E8F0] bg-white p-5 shadow-sm">
        <div className="flex items-start gap-3"><div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-[#EFFBFC] text-[#007681]"><FolderOpen className="h-5 w-5" aria-hidden="true" /></div><div className="min-w-0"><h2 className="text-base font-bold text-[#0A2342]">المستندات واللوائح</h2><p className="mt-0.5 text-xs font-medium text-[#00636D]">إدارة المستندات المفهرسة ورفع ملفات TXT وDOCX وPDF داخل معرفة المؤسسة</p></div></div>
        <p className="mt-3 text-sm leading-6 text-slate-700">تُعرض المستندات المصرح بها من الخادم. الرفع والحذف متاحان لمسؤول المنصة فقط، ويظل الخادم المرجع النهائي للصلاحيات وعزل المؤسسة.</p>
      </section>
      <div role="status" aria-live="polite" aria-atomic="true" className={`flex items-start gap-2.5 rounded-xl border px-4 py-3 text-sm font-medium ${loadState === "error" ? "border-rose-300 bg-rose-50 text-rose-900" : "border-[#007681]/25 bg-[#EFFBFC] text-[#004D54]"}`}>
        {isLoading ? <Loader2 className="mt-0.5 h-4 w-4 shrink-0 animate-spin" aria-hidden="true" /> : loadState === "error" ? <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" /> : <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />}
        <div><p className="font-semibold">{isLoading ? "جارٍ تحميل المستندات…" : loadState === "error" ? "تعذر تحميل المستندات" : `تم تحميل ${documents.length} مستند`}</p><p className="mt-1 text-xs font-normal leading-6">{loadState === "error" ? loadError || "تعذر الوصول إلى خدمة المستندات." : isLoading ? "يتم الآن قراءة القائمة المصرح بها من الخادم." : documents.length === 0 ? "اكتمل الطلب بنجاح ولا توجد مستندات متاحة حاليًا." : "القائمة أدناه واردة من خدمة المستندات الرسمية."}</p></div>
      </div>
      {notice && <div role={notice.tone === "error" ? "alert" : "status"} aria-live="polite" className={`rounded-xl border px-4 py-3 text-sm font-medium ${notice.tone === "error" ? "border-rose-300 bg-rose-50 text-rose-900" : "border-emerald-300 bg-emerald-50 text-emerald-900"}`}>{notice.message}</div>}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <section aria-labelledby="documents-list-title" aria-busy={isLoading || undefined} className="rounded-2xl border border-[#E2E8F0] bg-white p-5 shadow-sm lg:col-span-8">
          <div className="flex flex-wrap items-start justify-between gap-3"><div><h3 id="documents-list-title" className="flex items-center gap-2 text-sm font-bold text-[#0A2342]"><FileText className="h-4 w-4 text-[#007681]" aria-hidden="true" />المستندات المفهرسة</h3><p className="mt-1 text-xs text-slate-600">لا تُعرض إلا المستندات التي أعادها الخادم.</p></div><button type="button" onClick={onRefresh} disabled={isLoading || operationBusy} className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-[#0A2342] shadow-sm disabled:cursor-not-allowed disabled:opacity-60"><RefreshCw className={`h-3.5 w-3.5 ${isLoading ? "animate-spin" : ""}`} aria-hidden="true" /><span>تحديث القائمة</span></button></div>
          {loadState === "success" && documents.length > 0 ? <ul className="mt-4 space-y-2" aria-label="قائمة المستندات">{documents.map((document) => { const deleting = deletingId === document.document_id; return <li key={document.document_id} className="grid grid-cols-1 gap-3 rounded-xl border border-slate-200 bg-slate-50/60 p-3 sm:grid-cols-[minmax(0,1fr)_90px_110px_auto] sm:items-center"><div className="min-w-0"><p className="truncate text-sm font-semibold text-[#0A2342]">{document.title}</p><p className="mt-1 text-[11px] text-slate-500">الإصدار {document.version_no} · {document.chunk_count} مقطع</p></div><span className="text-xs text-slate-600">{typeLabel(document)}</span><span className="text-xs font-semibold text-emerald-700">{STATUS_LABELS[document.status] ?? document.status}</span><button type="button" onClick={() => onDelete?.(document)} disabled={!canManage || operationBusy} title={canManage ? "حذف المستند" : "يتطلب دور مسؤول المنصة"} aria-label={`حذف المستند ${document.title}`} className="inline-flex items-center justify-center gap-1.5 rounded-lg border border-rose-300 bg-rose-50 px-3 py-1.5 text-xs font-semibold text-rose-800 disabled:cursor-not-allowed disabled:opacity-60">{deleting ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" /> : <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />}<span>{deleting ? "جارٍ الحذف…" : "حذف"}</span></button></li>; })}</ul> : loadState === "success" ? <div className="mt-4 rounded-xl border border-dashed border-slate-300 bg-slate-50/60 px-4 py-10 text-center"><FolderOpen className="mx-auto h-7 w-7 text-slate-400" aria-hidden="true" /><p className="mt-2 text-sm font-semibold text-[#0A2342]">لا توجد مستندات متاحة</p><p className="mt-1 text-xs text-slate-600">أعاد الخادم قائمة فارغة بنجاح.</p></div> : loadState === "error" ? <div className="mt-4 rounded-xl border border-dashed border-rose-200 bg-rose-50/50 px-4 py-8 text-center"><p className="text-sm font-semibold text-rose-900">لم تُحمّل أي قائمة مستندات.</p><button type="button" onClick={onRefresh} className="mt-3 text-xs font-semibold text-[#00636D] underline">إعادة المحاولة</button></div> : <div className="mt-4 rounded-xl border border-dashed border-slate-300 px-4 py-10 text-center"><p className="text-sm font-semibold text-[#0A2342]">جارٍ تحميل قائمة المستندات…</p></div>}
        </section>
        <section aria-labelledby="documents-upload-title" className="rounded-2xl border border-[#E2E8F0] bg-white p-5 shadow-sm lg:col-span-4"><h3 id="documents-upload-title" className="flex items-center gap-2 text-sm font-bold text-[#0A2342]"><UploadCloud className="h-4 w-4 text-[#007681]" aria-hidden="true" />رفع مستند</h3><p className="mt-1 text-xs text-slate-600">TXT وDOCX وPDF النصية، بحد أقصى 2 ميجابايت.</p><label htmlFor="documents-upload-input" className="mt-4 block text-xs font-semibold text-[#0A2342]">اختيار ملف</label><input id="documents-upload-input" type="file" accept=".txt,.docx,.pdf,text/plain,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document" disabled={!canManage || operationBusy} aria-describedby="documents-upload-hint" onChange={(event) => onFileChange?.(event.currentTarget.files?.[0] ?? null)} className="mt-2 block w-full rounded-lg border border-slate-300 bg-white p-2 text-xs disabled:cursor-not-allowed disabled:opacity-60" /><p id="documents-upload-hint" className="mt-2 text-[11px] leading-5 text-slate-600">يُرسل الملف مباشرة إلى الخادم دون FormData (يدعم TXT وDOCX وPDF النصية).</p>{selectedFile && <p className="mt-2 truncate text-xs font-medium text-[#00636D]">{selectedFile.name}</p>}<fieldset className="mt-4" aria-describedby="documents-upload-security-hint"><legend className="text-xs font-semibold text-[#0A2342]">التصنيف الأمني</legend><div className="mt-2 space-y-1.5"><label htmlFor="documents-upload-security-public" className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 bg-slate-50/60 px-3 py-2 text-xs font-medium text-[#0A2342]"><input id="documents-upload-security-public" type="radio" name="documents-upload-security" value="عام" checked={securityLevel === "عام"} onChange={() => onSecurityLevelChange?.("عام")} disabled={!canManage || operationBusy} className="h-3.5 w-3.5 accent-[#007681]" /><span>عام (متاح في المحادثة)</span></label><label htmlFor="documents-upload-security-internal" className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 bg-slate-50/60 px-3 py-2 text-xs font-medium text-[#0A2342]"><input id="documents-upload-security-internal" type="radio" name="documents-upload-security" value="داخلي" checked={securityLevel === "داخلي"} onChange={() => onSecurityLevelChange?.("داخلي")} disabled={!canManage || operationBusy} className="h-3.5 w-3.5 accent-[#007681]" /><span>داخلي (للإدارة فقط)</span></label></div><p id="documents-upload-security-hint" className="mt-2 text-[11px] leading-5 text-slate-600">عام يستجيب في المحادثة، وداخلي مرئي للإدارة فقط.</p></fieldset><button type="button" onClick={onUpload} disabled={!canManage || !selectedFile || operationBusy} title={canManage ? "رفع المستند المحدد" : "يتطلب صلاحية إدارة المستندات"} className="mt-4 inline-flex w-full items-center justify-center gap-2 rounded-xl bg-[#007681] px-4 py-2.5 text-sm font-bold text-white shadow-sm disabled:cursor-not-allowed disabled:opacity-60">{uploading ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : <UploadCloud className="h-4 w-4" aria-hidden="true" />}<span>{uploading ? "جارٍ الرفع والفهرسة…" : "رفع المستند"}</span></button>{!canManage && <p className="mt-3 text-[11px] leading-5 text-amber-800">الرفع والحذف يتطلبان صلاحية إدارة المستندات. يتحقق الخادم من الصلاحية عند كل طلب.</p>}</section>
      </div>
    </div>
  );
}

export function DocumentsSettingsTab({ className = "" }: { className?: string }) {
  const [documents, setDocuments] = useState<DocumentSummary[]>([]);
  const [loadState, setLoadState] = useState<DocumentsLoadState>("loading");
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [securityLevel, setSecurityLevel] = useState<DocumentSecurityLevel>("عام");
  const [uploading, setUploading] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [notice, setNotice] = useState<OperationNotice>(null);
  const requestVersion = useRef(0);
  const mounted = useRef(true);
  const activeLoad = useRef<AbortController | null>(null);
  const operationLock = useRef(new DocumentsOperationLock());
  const userRoles = getStoredUser()?.roles ?? [];
  const canManage = userRoles.some((role) =>
    ["platform_admin", "owner", "admin", "analyst"].includes(role)
  );

  const load = useCallback(async (operationSucceeded?: string): Promise<boolean> => {
    const version = ++requestVersion.current;
    activeLoad.current?.abort();
    const controller = new AbortController();
    activeLoad.current = controller;
    setLoadState("loading"); setLoadError(null); if (!operationSucceeded) setNotice(null);
    try { const result = await listDocuments(controller.signal); if (!mounted.current || version !== requestVersion.current) return false; setDocuments(result); setLoadState("success"); if (operationSucceeded) setNotice({ tone: "success", message: operationSucceeded }); return true; }
    catch (error) { if (!mounted.current || version !== requestVersion.current || (error instanceof DOMException && error.name === "AbortError")) return false; const message = error instanceof Error ? error.message : "تعذر تحميل المستندات."; setDocuments([]); setLoadState("error"); setLoadError(message); if (operationSucceeded) setNotice({ tone: "error", message: `${operationSucceeded} لكن تعذر تحديث القائمة: ${message}` }); return false; }
  }, []);

  useEffect(() => { mounted.current = true; void load(); return () => { mounted.current = false; requestVersion.current += 1; activeLoad.current?.abort(); setDocuments([]); }; }, [load]);

  const handleFileChange = (file: File | null) => { setNotice(null); if (!file) { setSelectedFile(null); return; } try { validateUploadFile(file); setSelectedFile(file); } catch (error) { setSelectedFile(null); setNotice({ tone: "error", message: error instanceof Error ? error.message : "الملف غير صالح." }); } };
  const handleUpload = async () => { if (!selectedFile || !canManage || !operationLock.current.tryStart()) return; setUploading(true); setNotice(null); try { const uploaded = await uploadDocument(selectedFile, securityLevel); if (!mounted.current) return; setSelectedFile(null); setDocuments((current) => [uploaded, ...current.filter((item) => item.document_id !== uploaded.document_id)]); await load("تم رفع المستند وفهرسته بنجاح."); } catch (error) { if (mounted.current) setNotice({ tone: "error", message: error instanceof Error ? error.message : "تعذر رفع المستند." }); } finally { operationLock.current.finish(); if (mounted.current) setUploading(false); } };
  const handleDelete = async (document: DocumentSummary) => { if (!canManage || !window.confirm(`هل تريد حذف المستند «${document.title}»؟ لا يمكن التراجع عن هذا الإجراء.`) || !operationLock.current.tryStart()) return; setDeletingId(document.document_id); setNotice(null); try { await deleteDocument(document.document_id); if (!mounted.current) return; setDocuments((current) => current.filter((item) => item.document_id !== document.document_id)); await load("تم حذف المستند بنجاح."); } catch (error) { if (mounted.current) setNotice({ tone: "error", message: error instanceof Error ? error.message : "تعذر حذف المستند." }); } finally { operationLock.current.finish(); if (mounted.current) setDeletingId(null); } };
  return <DocumentsSettingsView documents={documents} loadState={loadState} loadError={loadError} canManage={canManage} selectedFile={selectedFile} securityLevel={securityLevel} uploading={uploading} deletingId={deletingId} notice={notice} onRefresh={() => void load()} onFileChange={handleFileChange} onSecurityLevelChange={setSecurityLevel} onUpload={() => void handleUpload()} onDelete={(document) => void handleDelete(document)} className={className} />;
}