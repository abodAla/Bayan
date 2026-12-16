/** مصادقة منصة بيان — تخزين الجلسة ونداءات /api/v1/auth حصراً.

الجلسة حقيقية: توكن من الخادم يُبطَل عند الخروج — لا هويات وهمية.
يُخزَّن التوكن محلياً لدى المتصفح فقط ويرفق في ترويسة Authorization
لكل نداءات التهيئة المحمية (عقد governance في الباك اند).
 */

import { getApiBaseUrl } from "@/lib/chat/sse-client";
import { getStoredToken, TOKEN_KEY } from "@/lib/auth-token";

export { getStoredToken };

const USER_KEY = "bayan.auth.user";

export interface AuthPrincipal {
  user_id: string;
  tenant_id: string;
  display_name: string;
  roles: string[];
  permissions: string[];
}

export interface LoginResponse {
  token: string;
  token_type: string;
  expires_at: string;
  user: {
    user_id: string;
    email: string;
    display_name: string;
    tenant_id: string;
    roles: string[];
  };
  principal: AuthPrincipal;
}

export function getStoredUser(): LoginResponse["user"] | null {
  if (typeof window === "undefined") return null;
  const raw = window.localStorage.getItem(USER_KEY);
  if (!raw) return null;
  try {
    return JSON.parse(raw) as LoginResponse["user"];
  } catch {
    return null;
  }
}

export function clearSession(): void {
  if (typeof window === "undefined") return;
  window.localStorage.removeItem(TOKEN_KEY);
  window.localStorage.removeItem(USER_KEY);
}

async function authRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${getApiBaseUrl()}/api/v1/auth${path}`, init);
  if (!res.ok) {
    const raw = (await res.json().catch(() => ({}))) as {
      detail?: { message?: string; code?: string };
    };
    throw new Error(raw?.detail?.message ?? `فشل طلب المصادقة (${res.status})`);
  }
  return res.json() as Promise<T>;
}

export async function login(
  email: string,
  password: string
): Promise<LoginResponse> {
  const result = await authRequest<LoginResponse>("/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
    cache: "no-store",
  });
  window.localStorage.setItem(TOKEN_KEY, result.token);
  window.localStorage.setItem(USER_KEY, JSON.stringify(result.user));
  return result;
}

export async function logout(): Promise<void> {
  const token = getStoredToken();
  if (token) {
    try {
      await authRequest("/logout", {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
      });
    } catch {
      // الجلسة منتهية أو الخادم غير متاح — التنظيف المحلي واجب على كل حال
    }
  }
  clearSession();
}

export async function fetchCurrentUser(): Promise<AuthPrincipal | null> {
  const token = getStoredToken();
  if (!token) return null;
  try {
    const result = await authRequest<{ principal: AuthPrincipal }>("/me", {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    });
    return result.principal;
  } catch {
    clearSession();
    return null;
  }
}

export async function changePassword(
  currentPassword: string,
  newPassword: string
): Promise<void> {
  const token = getStoredToken();
  if (!token) throw new Error("لا توجد جلسة نشطة.");
  await authRequest("/change-password", {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify({
      current_password: currentPassword,
      new_password: newPassword,
    }),
    cache: "no-store",
  });
}

/** تسجيل الخروج مع العودة لصفحة الدخول (يُستدعى من أزرار الواجهة). */
export async function signOutAndRedirect(): Promise<void> {
  await logout();
  window.location.href = "/login";
}
