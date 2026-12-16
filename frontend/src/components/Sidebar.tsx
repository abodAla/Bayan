"use client";

/** الشريط الجانبي لبيان — سجل محادثات حقيقي من الخادم لا بيانات مختلقة.

توصية الفصل الثامن (صحة الواجهة): حُذف السجل الوهمي الثابت وحُذفت الروابط
إلى صفحات غير موجودة؛ «المحادثات السابقة» تُقرأ الآن من السجل الخادمي
باسم المستخدم المصادق (ADR-009) — وبلا جلسة تظهر دعوة الدخول فقط.
 */

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Home, BookOpen, Settings, Clock3, MessageSquare, PlusCircle, GraduationCap, BookOpenCheck, X,
  Sparkles,
} from "lucide-react";
import { useCallback, useEffect, useState, type ReactNode, type Ref } from "react";
import { isSettingsTrailRoute } from "@/lib/settings-navigation";
import { getApiBaseUrl } from "@/lib/chat/sse-client";
import { getStoredToken } from "@/lib/auth-token";

export type Screen = "chat" | "admin";

type SidebarProps = {
  mode: Screen; onNewChat?: () => void; activeChat?: string;
  compact?: boolean; menuOpen?: boolean; onClose?: () => void; onNavigate?: () => void;
  asideRef?: Ref<HTMLElement>;
};

interface ServerConversation {
  conversation_id: string;
  title: string;
  last_message_at: string | null;
  updated_at: string | null;
}

function formatWhen(value: string | null): string {
  if (!value) return "";
  try {
    return new Intl.DateTimeFormat("ar", { dateStyle: "short", timeStyle: "short" })
      .format(new Date(value));
  } catch {
    return "";
  }
}

function NavigationLink({ href, icon, children, selected = false, onNavigate }:{href:string; icon:ReactNode; children:ReactNode;selected?:boolean;onNavigate?:()=>void}) {
  return <Link className={`side-nav-item ${selected ? "active" : ""}`} href={href} onClick={onNavigate} aria-current={selected ? "page" : undefined}>{icon}<span>{children}</span></Link>;
}

/** آخر محادثات المستخدم من السجل الخادم — بلا هوية تعرض دعوة الدخول فقط. */
function ServerHistoryList({ activeChat, onNavigate }: { activeChat?: string; onNavigate?: () => void }) {
  const router = useRouter();
  const [items, setItems] = useState<ServerConversation[]>([]);
  const [hasSession, setHasSession] = useState(true);

  const load = useCallback(async () => {
    try {
      const token = getStoredToken();
      if (!token) {
        setHasSession(false);
        setItems([]);
        return;
      }
      const response = await fetch(`${getApiBaseUrl()}/api/v1/conversations`, {
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
      });
      if (response.status === 401) {
        setHasSession(false);
        setItems([]);
        return;
      }
      if (!response.ok) return;
      const body = (await response.json()) as { conversations: ServerConversation[] };
      setItems((body.conversations ?? []).slice(0, 4));
      setHasSession(true);
    } catch {
      // تعذر الشبكة: القائمة تبقى كما هي — لا بيانات مختلقة إطلاقاً
    }
  }, []);

  useEffect(() => {
    void load();
    return () => undefined;
  }, [load, activeChat]);

  if (!hasSession) {
    return (
      <div className="history-list">
        <Link href="/login?next=/conversations" className="history-entry" onClick={onNavigate}>
          <MessageSquare size={21}/><span><strong>سجّل الدخول لمحادثاتك</strong><small>محادثاتك محفوظة باسم حسابك</small></span>
        </Link>
      </div>
    );
  }

  return (
    <div className="history-list">
      {items.length === 0 && (
        <Link href="/conversations" className="history-entry" onClick={onNavigate}>
          <MessageSquare size={21}/><span><strong>لا محادثات بعد</strong><small>ابدأ أول محادثة</small></span>
        </Link>
      )}
      {items.map((item) => (
        <button
          type="button"
          key={item.conversation_id}
          className={`history-entry ${activeChat && item.conversation_id === activeChat ? "active" : ""}`}
          onClick={() => {
            onNavigate?.();
            router.push("/conversations");
          }}
        >
          <MessageSquare size={21}/>
          <span>
            <strong>{item.title || "محادثة"}</strong>
            <small>{formatWhen(item.last_message_at ?? item.updated_at)}</small>
          </span>
        </button>
      ))}
    </div>
  );
}

export default function Sidebar({ mode, onNewChat, activeChat, compact=false, menuOpen=false, onClose, onNavigate, asideRef }: SidebarProps) {
  const path = usePathname();
  return (
    <aside ref={asideRef} id="bayan-primary-sidebar" tabIndex={-1} className="app-sidebar"
      data-open={menuOpen ? "true" : "false"} role={compact && menuOpen ? "dialog" : undefined}
      aria-modal={compact && menuOpen ? true : undefined} aria-label="القائمة الرئيسية">
      <button type="button" className="bayan-mobile-close" onClick={onClose} aria-label="إغلاق القائمة"><X size={23}/></button>
      <Link href="/" className="brand-wrap" onClick={onNavigate}>
        <div className="brand-line"><div className="brand-symbol"><GraduationCap size={57} strokeWidth={1.75}/><BookOpenCheck size={41} strokeWidth={1.7}/></div><div className="brand-word">بيان</div></div>
        <div className="brand-description">مساعد مؤسسي عربي ذكي</div>
      </Link>
      <div className="sidebar-rule" />
      {mode === "chat" ? (
        <>
          <button type="button" className="new-chat-button" onClick={onNewChat}><PlusCircle size={25}/> المحادثة الجديدة</button>
          <nav className="side-navigation">
            <NavigationLink onNavigate={onNavigate} href="/" icon={<Home/>} selected={path === "/"}>الرئيسية</NavigationLink>
            <NavigationLink onNavigate={onNavigate} href="/sources" icon={<BookOpen/>} selected={path.startsWith("/sources")}>المصادر والمراجع</NavigationLink>
            <NavigationLink onNavigate={onNavigate} href="/settings" icon={<Settings/>} selected={path === "/settings"}>الإعدادات</NavigationLink>
          </nav>
          <div className="sidebar-rule history-rule" />
          <Link href="/conversations" className="history-title" onClick={onNavigate} aria-label="فتح سجل المحادثات السابقة"><Clock3 size={24}/> المحادثات السابقة</Link>
          <ServerHistoryList activeChat={activeChat} onNavigate={onNavigate} />
        </>
      ) : (
        <nav className="side-navigation admin-navigation">
          <NavigationLink onNavigate={onNavigate} href="/" icon={<Home/>}>الرئيسية</NavigationLink>
          <NavigationLink onNavigate={onNavigate} href="/platform/onboarding" icon={<Sparkles/>} selected={path.startsWith("/platform/onboarding")}>مركز التهيئة الذكية</NavigationLink>
          <NavigationLink onNavigate={onNavigate} href="/platform/settings" icon={<Settings/>} selected={isSettingsTrailRoute(path)}>الإعدادات</NavigationLink>
        </nav>
      )}
      {mode === "admin" && <div className="sidebar-rule admin-bottom-rule" />}
      <div className="sidebar-campus" aria-hidden="true" />
    </aside>
  );
}
