/**
 * سجل المحادثات المحلي — محادثات متعددة حقيقية في المتصفح (localStorage).
 *
 * كل محادثة كاملة تُخزَّن بمفتاحها الخاص، ويُحفظ فهرس موجز (معرّف، عنوان،
 * تاريخ آخر نشاط) لعرضه في الشريط الجانبي وصفحة «المحادثات السابقة».
 * لا بيانات وهمية: القائمة من عمل المستخدم الفعلي حصراً.
 */

import type { ChatMessage, MetaPayload } from "@/types";
import { forLocalHistory } from "./structured-result";
import { normalizeMessages } from "./chat-session";

const HISTORY_KEY = "bayan_chat_history_v1";
const SESSION_PREFIX = "bayan_chat_session_v1_";
export const SIDEBAR_PREVIEW_COUNT = 4;
/** سقف عدد المحادثات المحفوظة — الأقدم يُحذف تلقائياً */
const MAX_STORED_CONVERSATIONS = 50;

export interface ConversationSummary {
  id: string;
  title: string;
  updatedAt: number;
  messageCount: number;
}

export interface StoredConversation {
  id: string;
  conversationId: string | null;
  meta: MetaPayload | null;
  messages: ChatMessage[];
  updatedAt: number;
}

function storage(): Storage | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

/** عنوان المحادثة = أول سؤال للمستخدم (مقصوص لحدود العرض). */
export function conversationTitle(messages: ChatMessage[]): string {
  const first = messages.find((message) => message.role === "user");
  const text = (first?.content ?? "").trim();
  if (!text) return "محادثة بلا عنوان";
  return text.length > 48 ? `${text.slice(0, 48).trimEnd()}…` : text;
}

function sessionKey(id: string): string {
  return `${SESSION_PREFIX}${id}`;
}

function readIndex(): ConversationSummary[] {
  const store = storage();
  if (!store) return [];
  try {
    const raw = store.getItem(HISTORY_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (item): item is ConversationSummary =>
        Boolean(item) &&
        typeof item === "object" &&
        typeof (item as ConversationSummary).id === "string" &&
        typeof (item as ConversationSummary).title === "string" &&
        typeof (item as ConversationSummary).updatedAt === "number"
    );
  } catch {
    return [];
  }
}

function writeIndex(index: ConversationSummary[]): void {
  const store = storage();
  if (!store) return;
  try {
    store.setItem(HISTORY_KEY, JSON.stringify(index.slice(0, MAX_STORED_CONVERSATIONS)));
  } catch {
    // الوضع الخاص أو امتلاء المساحة — التطبيق يعمل في الذاكرة
  }
}

/** كل المحادثات مرتبة من الأحدث إلى الأقدم. */
export function listConversations(): ConversationSummary[] {
  return readIndex().sort((a, b) => b.updatedAt - a.updatedAt);
}

/** آخر محادثات للعرض المختصر في الشريط الجانبي. */
export function recentConversations(
  count: number = SIDEBAR_PREVIEW_COUNT
): ConversationSummary[] {
  return listConversations().slice(0, count);
}

/** قراءة محادثة كاملة بمعرّفها (أو null إن لم توجد/تالفة). */
export function loadConversation(id: string): StoredConversation | null {
  const store = storage();
  if (!store) return null;
  try {
    const raw = store.getItem(sessionKey(id));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<StoredConversation>;
    if (!Array.isArray(parsed.messages) || typeof parsed.id !== "string") return null;
    return {
      id: parsed.id,
      conversationId: typeof parsed.conversationId === "string" ? parsed.conversationId : null,
      meta: parsed.meta && typeof parsed.meta === "object" ? (parsed.meta as MetaPayload) : null,
      messages: normalizeMessages(parsed.messages),
      updatedAt: Number(parsed.updatedAt) || 0,
    };
  } catch {
    return null;
  }
}

/** حفظ/تحديث محادثة في الفهرس والمحتوى — upsert كامل. */
export function saveConversation(
  id: string,
  session: { conversationId: string | null; meta: MetaPayload | null; messages: ChatMessage[] }
): void {
  const store = storage();
  if (!store) return;
  const summary: ConversationSummary = {
    id,
    title: conversationTitle(session.messages),
    updatedAt: Date.now(),
    messageCount: session.messages.length,
  };
  try {
    store.setItem(
      sessionKey(id),
      JSON.stringify({
        ...session, messages: session.messages.map(forLocalHistory), id, updatedAt: summary.updatedAt,
      })
    );
  } catch {
    return; // لا تُفسد الفهرس إذا فشل المحتوى
  }

  const index = readIndex().filter((item) => item.id !== id);
  index.unshift(summary);
  writeIndex(index);
}

/** حذف محادثة بمعرّفها (الفهرس والمحتوى). */
export function deleteConversation(id: string): void {
  const store = storage();
  if (!store) return;
  try {
    store.removeItem(sessionKey(id));
  } catch {
    // تجاهل
  }
  writeIndex(readIndex().filter((item) => item.id !== id));
}

/** توليد معرّف محادثة جديد. */
export function newConversationId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `c-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

/** تنسيق «منذ كم» مختصر للعرض في القوائم. */
export function formatRelativeTime(timestamp: number): string {
  const diffMs = Date.now() - timestamp;
  if (Number.isNaN(diffMs)) return "—";
  const minutes = Math.floor(diffMs / 60000);
  if (minutes < 1) return "الآن";
  if (minutes < 60) return `قبل ${minutes} دقيقة`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `قبل ${hours} ساعة`;
  const days = Math.floor(hours / 24);
  if (days < 7) return `قبل ${days} يوم`;
  const date = new Date(timestamp);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}/${pad(date.getMonth() + 1)}/${pad(date.getDate())}`;
}
