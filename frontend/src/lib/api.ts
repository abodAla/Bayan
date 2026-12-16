/** عميل واجهة بيان البرمجية — كل نداءات الشبكة في مكان واحد. */

import type { ChatResponse, HealthResponse } from "@/types";
import { getStoredToken } from "@/lib/auth-token";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export async function getHealth(signal?: AbortSignal): Promise<HealthResponse> {
  const res = await fetch(`${API_URL}/api/v1/health`, { cache: "no-store", signal });
  if (!res.ok) throw new Error(`فشل فحص الصحة: ${res.status}`);
  return res.json();
}

export async function sendChat(question: string): Promise<ChatResponse> {
  // المحادثة محمية (ADR-009): التوكن إلزامي في ترويسة الطلب
  const token = getStoredToken();
  if (!token) throw new Error("انتهت الجلسة أو لم تسجل الدخول — سجّل الدخول لبدء المحادثة.");
  const res = await fetch(`${API_URL}/api/v1/chat`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ question }),
  });
  if (res.status === 401) throw new Error("انتهت الجلسة — سجّل الدخول من جديد.");
  if (res.status === 429) throw new Error("كثيرة جداً — أمهِل لحظة ثم أعد المحاولة.");
  if (!res.ok) throw new Error(`فشل إرسال السؤال: ${res.status}`);
  return res.json();
}
