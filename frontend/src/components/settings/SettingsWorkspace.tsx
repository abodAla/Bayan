"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  ArrowRight,
  Bot,
  CheckCircle2,
  Cpu,
  History,
  Home,
  Languages,
  RefreshCw,
  ServerCog,
  Sparkles,
  FileText,
} from "lucide-react";

import { AppShell } from "@/components/layout";
import { getApiBaseUrl } from "@/lib/chat/sse-client";
import { onboardingApi } from "@/lib/onboarding-api";
import { SMART_ONBOARDING_SETTINGS_ENTRY } from "@/lib/settings-navigation";
import type { SystemReadinessResponse } from "@/types/onboarding";
import { AiProviderTab } from "./AiProviderTab";
import { AgentInstructionsTab } from "./AgentInstructionsTab";
import { DocumentsSettingsTab } from "./DocumentsSettingsTab";

const FRONTEND_VERSION = "2.1.0";

/** ملامح مسار التهيئة الذكية المعروضة في بطاقة الدخول */
const ONBOARDING_FEATURES = [
  "مسار موجّه من 9 مراحل (0–8): من الاستلام حتى المزامنة والمراقبة",
  "استبطان PostgreSQL للقراءة فقط واكتشاف حتمي بالعربية",
  "فهرسة دلالية في pgvector وكتالوج رسمي إصدار v2",
  "بوابة رفض صريحة لطلبات الكتابة أو التدمير في قناة الوكيل",
] as const;

type SettingsVariant = "organization" | "platform";
type SettingsSection = "general" | "documents" | "ai-provider" | "agent-instructions";

/**
 * شاشة الإعدادات الموحدة: بوابة الدخول الرسمية لشاشات التهيئة الذكية.
 * variant="organization" تعمل بنمط المحادثة، وvariant="platform" بنمط إدارة المنصة.
 */
export function SettingsWorkspace({ variant }: { variant: SettingsVariant }) {
  const isPlatform = variant === "platform";
  const [readiness, setReadiness] = useState<SystemReadinessResponse | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [section, setSection] = useState<SettingsSection>("general");
  const chooseSection = (next: SettingsSection) => setSection(next);

  const loadReadiness = useCallback(async () => {
    setBusy(true);
    setLoadError(null);
    try {
      setReadiness(await onboardingApi.getSystemReadiness());
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "تعذر تحميل حالة النظام.");
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void loadReadiness();
  }, [loadReadiness]);

  return (
    <AppShell
      mode={isPlatform ? "admin" : "chat"}
      layoutClassName="feature-layout"
      workspaceClassName="feature-workspace"
    >
      <div className="space-y-6 p-6 text-[#0F172A]" dir="rtl">
        <header className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
          <div>
            <h1 className="text-xl font-bold text-[#0A2342]">
              {isPlatform ? "إعدادات المنصة" : "الإعدادات"}
            </h1>
            <p className="mt-1 text-sm text-slate-600">
              {isPlatform
                ? "نطاق المنصة: بوابة التهيئة الذكية، حالة النظام الحية، ومعلومات التشغيل."
                : "إعدادات بيان: بوابة التهيئة الذكية للمؤسسات، حالة النظام الحية، ومعلومات الواجهة."}
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <Link
              href="/"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-[#0A2342] shadow-sm hover:bg-slate-50"
            >
              <Home className="h-3.5 w-3.5" />
              <span>الرئيسية</span>
            </Link>
            <button
              type="button"
              onClick={() => void loadReadiness()}
              disabled={busy}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[#007681]/35 bg-[#EFFBFC] px-3 py-1.5 text-xs font-semibold text-[#004D54] hover:bg-[#CBF4F7] disabled:opacity-60"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${busy ? "animate-spin" : ""}`} />
              <span>تحديث الحالة</span>
            </button>
          </div>
        </header>

        <div
          className="flex flex-wrap gap-2 rounded-xl border border-[#E2E8F0] bg-white p-2 shadow-sm"
          role="tablist"
          aria-label="أقسام الإعدادات"
          aria-orientation="horizontal"
        >
          <button
            type="button"
            id="settings-tab-general"
            role="tab"
            aria-selected={section === "general"}
            aria-controls="settings-panel-general"
            tabIndex={section === "general" ? 0 : -1}
            onClick={() => chooseSection("general")}
            className={`inline-flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-semibold transition-colors ${
              section === "general"
                ? "bg-[#EFFBFC] text-[#00636D]"
                : "text-slate-600 hover:bg-slate-50 hover:text-[#0A2342]"
            }`}
          >
            <ServerCog className="h-4 w-4" aria-hidden="true" />
            <span>الإعدادات العامة</span>
          </button>
          <button
            type="button"
            id="settings-tab-documents"
            role="tab"
            aria-selected={section === "documents"}
            aria-controls="settings-panel-documents"
            tabIndex={section === "documents" ? 0 : -1}
            onClick={() => chooseSection("documents")}
            className={`inline-flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-semibold transition-colors ${
              section === "documents"
                ? "bg-[#EFFBFC] text-[#00636D]"
                : "text-slate-600 hover:bg-slate-50 hover:text-[#0A2342]"
            }`}
          >
            <FileText className="h-4 w-4" aria-hidden="true" />
            <span>المستندات واللوائح</span>
          </button>
          <button
            type="button"
            id="settings-tab-ai-provider"
            role="tab"
            aria-selected={section === "ai-provider"}
            aria-controls="settings-panel-ai-provider"
            tabIndex={section === "ai-provider" ? 0 : -1}
            onClick={() => chooseSection("ai-provider")}
            className={`inline-flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-semibold transition-colors ${
              section === "ai-provider"
                ? "bg-[#EFFBFC] text-[#00636D]"
                : "text-slate-600 hover:bg-slate-50 hover:text-[#0A2342]"
            }`}
          >
            <Cpu className="h-4 w-4" aria-hidden="true" />
            <span>مزوّد النموذج</span>
          </button>
          <button
            type="button"
            id="settings-tab-agent-instructions"
            role="tab"
            aria-selected={section === "agent-instructions"}
            aria-controls="settings-panel-agent-instructions"
            tabIndex={section === "agent-instructions" ? 0 : -1}
            onClick={() => chooseSection("agent-instructions")}
            className={`inline-flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-semibold transition-colors ${
              section === "agent-instructions"
                ? "bg-[#EFFBFC] text-[#00636D]"
                : "text-slate-600 hover:bg-slate-50 hover:text-[#0A2342]"
            }`}
          >
            <Bot className="h-4 w-4" aria-hidden="true" />
            <span>هندسة أوامر الوكلاء</span>
          </button>
        </div>

        <section
          id="settings-panel-general"
          role="tabpanel"
          aria-labelledby="settings-tab-general"
          hidden={section !== "general"}
          className="space-y-6"
        >
        {!isPlatform && <nav aria-label="أدوات إدارة المؤسسة" className="flex flex-wrap items-center gap-4 rounded-xl border border-slate-200 bg-white p-4">
          <h2 className="font-bold text-[#0A2342]">إدارة المؤسسة</h2>
          <Link className="font-semibold text-[#00636D] underline" href="/settings/members">إدارة الموظفين</Link>
          <Link className="font-semibold text-[#00636D] underline" href="/settings/audit">سجل التدقيق</Link>
        </nav>}
        {/* شريط حالة النظام الحية من خدمة التهيئة */}
        <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
          <div className="rounded-xl border border-[#E2E8F0] bg-white p-3.5 shadow-sm">
            <div className="text-xs font-medium text-slate-600">مزود LLM الموحد</div>
            <div className="mt-1 text-sm font-semibold text-[#00636D]">
              {readiness?.ai_gateway.provider ?? "—"} ({readiness?.ai_gateway.model ?? "—"})
            </div>
          </div>
          <div className="rounded-xl border border-[#E2E8F0] bg-white p-3.5 shadow-sm">
            <div className="text-xs font-medium text-slate-600">مزود التضمين (pgvector)</div>
            <div className="mt-1 text-sm font-semibold text-emerald-700">
              {readiness?.embedding_provider ?? "—"} / {readiness?.embedding_model ?? "—"}
            </div>
          </div>
          <div className="rounded-xl border border-[#E2E8F0] bg-white p-3.5 shadow-sm">
            <div className="text-xs font-medium text-slate-600">عقد الكتالوج النشط</div>
            <div className="mt-1 text-sm font-semibold text-amber-700">
              {readiness?.catalog_provider_active ?? "legacy"}
            </div>
          </div>
          <div className="rounded-xl border border-[#E2E8F0] bg-white p-3.5 shadow-sm">
            <div className="text-xs font-medium text-slate-600">بيئة التشغيل</div>
            <div className="mt-1 text-sm font-semibold text-[#00636D]">
              {readiness ? `${readiness.env} — ${readiness.status}` : "—"}
            </div>
          </div>
        </div>

        {loadError && (
          <div className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm font-medium text-amber-900">
            تعذر الوصول إلى خدمة حالة النظام الآن: {loadError} — يمكنك المتابعة إلى التهيئة الذكية
            وستُعاد المحاولة هناك.
          </div>
        )}

        <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
          {/* بطاقة التهيئة الذكية: بوابة الدخول الرسمية من الإعدادات */}
          <section className="rounded-2xl border border-[#007681]/25 bg-white p-5 shadow-sm lg:col-span-7">
            <div className="flex items-start gap-3">
              <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-[#EFFBFC] text-[#007681]">
                <Sparkles className="h-5 w-5" />
              </div>
              <div>
                <h2 className="text-base font-bold text-[#0A2342]">التهيئة الذكية</h2>
                <p className="text-xs font-medium text-[#00636D]">
                  بوابة الدخول الرسمية لمسار تهيئة المؤسسات والمعرفة الدلالية
                </p>
              </div>
            </div>
            <p className="mt-3 text-sm leading-6 text-slate-700">
              يفتح مركز التهيئة الذكية مساراً مؤسسياً موجّهاً يبدأ بملف استلام المؤسسة واتصال مصادر
              البيانات للقراءة فقط، ثم الاكتشاف الحتمي للنطاقات والمفاهيم والعلاقات، وينتهي بتفعيل
              الكتالوج الرسمي ومتابعة انحرافات المخطط.
            </p>
            <ul className="mt-3 space-y-2">
              {ONBOARDING_FEATURES.map((feature) => (
                <li key={feature} className="flex items-start gap-2 text-sm text-slate-700">
                  <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-[#007681]" />
                  <span>{feature}</span>
                </li>
              ))}
            </ul>
            <div className="mt-5 flex flex-col gap-2.5 sm:flex-row">
              <Link
                href={SMART_ONBOARDING_SETTINGS_ENTRY.smartOnboarding}
                className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-[#007681] px-5 py-3 text-sm font-bold text-white shadow-sm hover:bg-[#00636D] sm:w-auto"
              >
                <Sparkles className="h-4 w-4" />
                <span>فتح مركز التهيئة الذكية</span>
              </Link>
              <Link
                href={SMART_ONBOARDING_SETTINGS_ENTRY.onboardingHistory}
                className="inline-flex w-full items-center justify-center gap-2 rounded-xl border border-slate-300 bg-white px-5 py-3 text-sm font-semibold text-[#0A2342] shadow-sm hover:bg-slate-50 sm:w-auto"
              >
                <History className="h-4 w-4" />
                <span>سجل التهيئة والأرشيف</span>
              </Link>
            </div>
            <p className="mt-3 flex items-center gap-1.5 text-xs text-slate-500">
              <ArrowRight className="h-3.5 w-3.5" />
              <span>تُفتح الشاشات ضمن نطاق المنصة مع أزرار رجوع إلى الإعدادات في كل خطوة.</span>
            </p>
          </section>

          {/* بطاقة المعلومات العامة والتشغيل */}
          <section className="rounded-2xl border border-[#E2E8F0] bg-white p-5 shadow-sm lg:col-span-5">
            <div className="flex items-center gap-2">
              <ServerCog className="h-4 w-4 text-[#007681]" />
              <h2 className="text-sm font-bold text-[#0A2342]">معلومات عامة</h2>
            </div>
            <dl className="mt-3 divide-y divide-slate-100">
              <div className="flex items-center justify-between gap-3 py-2.5">
                <dt className="flex items-center gap-1.5 text-xs font-medium text-slate-600">
                  <Languages className="h-3.5 w-3.5" />
                  <span>لغة الواجهة</span>
                </dt>
                <dd className="text-sm font-semibold text-[#0F172A]">العربية</dd>
              </div>
              <div className="flex items-center justify-between gap-3 py-2.5">
                <dt className="text-xs font-medium text-slate-600">اتجاه الواجهة</dt>
                <dd className="text-sm font-semibold text-[#0F172A]">من اليمين إلى اليسار (RTL)</dd>
              </div>
              <div className="flex items-center justify-between gap-3 py-2.5">
                <dt className="text-xs font-medium text-slate-600">خدمة البيانات (API)</dt>
                <dd className="max-w-[55%] truncate text-sm font-semibold text-[#00636D]" dir="ltr" title={getApiBaseUrl()}>
                  {getApiBaseUrl()}
                </dd>
              </div>
              <div className="flex items-center justify-between gap-3 py-2.5">
                <dt className="text-xs font-medium text-slate-600">إصدار الواجهة</dt>
                <dd className="text-sm font-semibold text-[#0F172A]" dir="ltr">{FRONTEND_VERSION}</dd>
              </div>
            </dl>
            <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-slate-100 pt-4">
              <Link
                href="/chat"
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-[#0A2342] shadow-sm hover:bg-slate-50"
              >
                <span>العودة إلى المحادثة</span>
              </Link>
              <Link
                href="/"
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-[#0A2342] shadow-sm hover:bg-slate-50"
              >
                <span>الصفحة الرئيسية</span>
              </Link>
            </div>
          </section>
        </div>

        </section>

        <section
          id="settings-panel-documents"
          role="tabpanel"
          aria-labelledby="settings-tab-documents"
          hidden={section !== "documents"}
        >
          {section === "documents" && <DocumentsSettingsTab />}
        </section>

        <section
          id="settings-panel-ai-provider"
          role="tabpanel"
          aria-labelledby="settings-tab-ai-provider"
          hidden={section !== "ai-provider"}
        >
          {section === "ai-provider" && <AiProviderTab />}
        </section>

        <section
          id="settings-panel-agent-instructions"
          role="tabpanel"
          aria-labelledby="settings-tab-agent-instructions"
          hidden={section !== "agent-instructions"}
        >
          {section === "agent-instructions" && <AgentInstructionsTab />}
        </section>
      </div>
    </AppShell>
  );
}
