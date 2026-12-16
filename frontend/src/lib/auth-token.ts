/** تخزين توكن الجلسة — وحدة ورقية بلا أي اعتماد (يستهلكها عملاء الشبكة).
 *
 * مفتاح واحد فقط: توكن الدخول الحقيقي الذي أصدره /api/v1/auth/login.
 */

const TOKEN_KEY = "bayan.auth.token";

export { TOKEN_KEY };

export function getStoredToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.localStorage.getItem(TOKEN_KEY);
}
