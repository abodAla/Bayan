"use client";

/** سجل المحادثات السابقة — حقيقي من الخادم لا بيانات مختلقة.

تستهلك /api/v1/conversations (هوية مطلوبة): كل محادثة محفوظة باسم صاحبها
(المستأجر + المستخدم) في bay_conversations/bay_messages — توصية الفصل
الثامن: سجل خادمي بمعرف مستخدم منذ اليوم الأول. بلا توكن = دعوة للدخول.
 */

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Clock3, MessageSquare, RefreshCw, Trash2, ChevronRight, LogIn } from "lucide-react";

import { getApiBaseUrl } from "@/lib/chat/sse-client";
import { getStoredToken } from "@/lib/auth-token";

interface ConversationItem {
  conversation_id: string;
  title: string;
  created_at: string | null;
  updated_at: string | null;
  last_message_at: string | null;
  message_count: number;
  first_question: string;
}

interface HistoryMessage {
  message_id: string;
  role: "user" | "assistant";
  content: string;
  agent_route: string;
  sql_query: string;
  created_at: string | null;
}

function formatDate(value: string | null): string {
  if (!value) return "—";
  try {
    return new Intl.DateTimeFormat("ar", {
      dateStyle: "medium",
      timeStyle: "short",
    }).format(new Date(value));
  } catch {
    return "—";
  }
}

export default function ConversationsPage() {
  const [items, setItems] = useState<ConversationItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [needsLogin, setNeedsLogin] = useState(false);
  const [busy, setBusy] = useState(false);
  const [openId, setOpenId] = useState<string | null>(null);
  const [messages, setMessages] = useState<HistoryMessage[]>([]);

  const load = useCallback(async () => {
    setBusy(true);
    setError(null);
    try {
      const token = getStoredToken();
      if (!token) {
        setNeedsLogin(true);
        setItems([]);
        return;
      }
      const response = await fetch(`${getApiBaseUrl()}/api/v1/conversations`, {
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
      });
      if (response.status === 401) {
        setNeedsLogin(true);
        setItems([]);
        return;
      }
      if (!response.ok) throw new Error(`فشل تحميل السجل (${response.status})`);
      const body = (await response.json()) as { conversations: ConversationItem[] };
      setItems(body.conversations ?? []);
      setNeedsLogin(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "تعذر تحميل السجل.");
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const openConversation = useCallback(async (conversationId: string) => {
    if (openId === conversationId) {
      setOpenId(null);
      setMessages([]);
      return;
    }
    setOpenId(conversationId);
    setMessages([]);
    try {
      const token = getStoredToken();
      const response = await fetch(
        `${getApiBaseUrl()}/api/v1/conversations/${conversationId}`,
        { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" }
      );
      if (!response.ok) throw new Error("تعذر فتح المحادثة.");
      const detail = (await response.json()) as { messages: HistoryMessage[] };
      setMessages(detail.messages ?? []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "تعذر فتح المحادثة.");
    }
  }, [openId]);

  const removeConversation = useCallback(async (conversationId: string) => {
    setError(null);
    try {
      const token = getStoredToken();
      const response = await fetch(
        `${getApiBaseUrl()}/api/v1/conversations/${conversationId}`,
        { method: "DELETE", headers: { Authorization: `Bearer ${token}` } }
      );
      if (!response.ok) throw new Error("تعذر حذف المحادثة.");
      if (openId === conversationId) {
        setOpenId(null);
        setMessages([]);
      }
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "تعذر حذف المحادثة.");
    }
  }, [load, openId]);

  if (needsLogin) {
    return (
      <main dir="rtl" className="mx-auto flex min-h-[60vh] max-w-xl flex-col items-center justify-center gap-4 p-8 text-center">
        <LogIn className="h-10 w-10 text-[#007681]" aria-hidden />
        <h1 className="text-xl font-semibold text-[#0F172A]">
          سجل المحادثات يتطلب تسجيل الدخول
        </h1>
        <p className="text-sm text-slate-600">
          محادثاتك محفوظة باسم حسابك — سجّل الدخول لرؤيتها.
        </p>
        <Link
          href="/login?next=/conversations"
          className="rounded-lg bg-[#007681] px-5 py-2.5 text-sm font-medium text-white hover:bg-[#005f68]"
        >
          تسجيل الدخول
        </Link>
      </main>
    );
  }

  return (
    <main dir="rtl" className="mx-auto max-w-3xl p-6">
      <header className="mb-6 flex items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <Clock3 className="h-7 w-7 text-[#007681]" aria-hidden />
          <div>
            <h1 className="text-lg font-semibold text-[#0F172A]">المحادثات السابقة</h1>
            <p className="text-xs text-slate-500">
              {items.length > 0
                ? `${items.length} محادثة محفوظة باسمك في الخادم`
                : "سجلك الخادمي يبدأ من أول سؤال تسأله"}
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={() => void load()}
          disabled={busy}
          className="flex items-center gap-2 rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-600 hover:bg-slate-50 disabled:opacity-50"
        >
          <RefreshCw className={`h-4 w-4 ${busy ? "animate-spin" : ""}`} aria-hidden />
          تحديث
        </button>
      </header>

      {error && (
        <p role="alert" className="mb-4 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
          {error}
        </p>
      )}

      {items.length === 0 && !busy && !error && (
        <div className="rounded-2xl border border-dashed border-slate-300 bg-white p-10 text-center">
          <MessageSquare className="mx-auto mb-3 h-10 w-10 text-slate-300" aria-hidden />
          <p className="text-sm text-slate-600">لا توجد محادثات بعد.</p>
          <Link
            href="/chat"
            className="mt-4 inline-block rounded-lg bg-[#007681] px-4 py-2 text-xs font-medium text-white hover:bg-[#005f68]"
          >
            ابدأ أول محادثة
          </Link>
        </div>
      )}

      <ul className="space-y-3">
        {items.map((item) => (
          <li
            key={item.conversation_id}
            className="rounded-2xl border border-[#E2E8F0] bg-white p-4 shadow-sm"
          >
            <div className="flex items-start justify-between gap-3">
              <button
                type="button"
                onClick={() => void openConversation(item.conversation_id)}
                className="flex-1 text-right"
                aria-expanded={openId === item.conversation_id}
              >
                <span className="block text-sm font-medium text-[#0F172A]">
                  {item.title || item.first_question || "محادثة بلا عنوان"}
                </span>
                <span className="mt-1 block text-xs text-slate-500">
                  {formatDate(item.last_message_at ?? item.updated_at)} · {item.message_count} رسالة
                </span>
              </button>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => void removeConversation(item.conversation_id)}
                  className="rounded-lg p-2 text-slate-400 hover:bg-red-50 hover:text-red-600"
                  aria-label="حذف المحادثة"
                  title="حذف المحادثة"
                >
                  <Trash2 className="h-4 w-4" aria-hidden />
                </button>
                <ChevronRight
                  className={`h-4 w-4 text-slate-400 transition-transform ${
                    openId === item.conversation_id ? "-rotate-90" : ""
                  }`}
                  aria-hidden
                />
              </div>
            </div>

            {openId === item.conversation_id && (
              <div className="mt-4 space-y-3 border-t border-slate-100 pt-3">
                {messages.length === 0 && (
                  <p className="text-xs text-slate-400">جارٍ تحميل الرسائل…</p>
                )}
                {messages.map((message) => (
                  <div
                    key={message.message_id}
                    className={`rounded-xl px-3 py-2 text-sm leading-6 ${
                      message.role === "user"
                        ? "bg-[#007681]/5 text-[#0F172A]"
                        : "bg-slate-50 text-slate-700"
                    }`}
                  >
                    <span className="mb-1 block text-[10px] font-medium text-slate-400">
                      {message.role === "user" ? "أنت" : "بيان"}
                    </span>
                    {message.content}
                  </div>
                ))}
              </div>
            )}
          </li>
        ))}
      </ul>
    </main>
  );
}
