"""سجل المحادثات الخادمي — جداول bay_conversations وbay_messages.

عقد التخزين (توصية التقرير — الفصل الثامن): يولد الجدولان من اليوم الأول
بعمود ``user_id`` وعمود ``tenant_id`` — تفادي دين داخلي صعب السداد لاحقاً.
كل عملية قراءة مقيدة بنطاق (المستأجر + المستخدم) معاً — لا قراءة عابرة أبداً.
"""

from __future__ import annotations

import threading
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Optional, Protocol

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS bay_conversations (
    conversation_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_message_at TIMESTAMPTZ,
    is_archived BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS ix_bay_conv_tenant_user
    ON bay_conversations (tenant_id, user_id, updated_at DESC);
CREATE TABLE IF NOT EXISTS bay_messages (
    message_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL
        REFERENCES bay_conversations (conversation_id) ON DELETE CASCADE,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    agent_route TEXT,
    sql_query TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS ix_bay_msg_conv
    ON bay_messages (conversation_id, created_at);
"""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_conversation_id() -> str:
    return f"conv_{uuid.uuid4().hex}"


def new_message_id() -> str:
    return f"msg_{uuid.uuid4().hex}"


class ChatHistoryRepository(Protocol):
    """منفذ تخزين سجل المحادثات — Postgres في الإنتاج وذاكرة في الاختبارات."""

    def ensure_schema(self) -> None: ...

    def create_conversation(
        self, *, tenant_id: str, user_id: str, title: str, conversation_id: str = ""
    ) -> dict[str, Any]: ...

    def append_message(
        self,
        *,
        conversation_id: str,
        tenant_id: str,
        user_id: str,
        role: str,
        content: str,
        agent_route: str = "",
        sql_query: str = "",
    ) -> dict[str, Any]: ...

    def list_conversations(
        self, *, tenant_id: str, user_id: str, limit: int = 50
    ) -> list[dict[str, Any]]: ...

    def get_conversation(
        self, *, tenant_id: str, user_id: str, conversation_id: str
    ) -> Optional[dict[str, Any]]: ...

    def delete_conversation(
        self, *, tenant_id: str, user_id: str, conversation_id: str
    ) -> bool: ...


class PostgresChatHistoryRepository:
    """مستودع PostgreSQL الرسمي لسجل المحادثات — نفس نمط مصادقة بيان."""

    def __init__(self, *, database_url: str):
        if not str(database_url or "").strip():
            raise ValueError("database_url مطلوب لمستودع سجل المحادثات.")
        self._database_url = database_url
        self._schema_ready = False
        self._lock = threading.RLock()

    def _connect(self):
        import psycopg

        return psycopg.connect(self._database_url, connect_timeout=5)

    def ensure_schema(self) -> None:
        with self._lock:
            if self._schema_ready:
                return
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(_CREATE_SQL)
                conn.commit()
            self._schema_ready = True

    def create_conversation(
        self, *, tenant_id: str, user_id: str, title: str, conversation_id: str = ""
    ) -> dict[str, Any]:
        self.ensure_schema()
        conv_id = conversation_id or new_conversation_id()
        now = _utcnow()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO bay_conversations
                        (conversation_id, tenant_id, user_id, title, created_at,
                         updated_at, last_message_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (conversation_id) DO NOTHING
                    """,
                    (conv_id, tenant_id, user_id, title.strip()[:200], now, now, now),
                )
                created = cur.rowcount > 0
            conn.commit()
        if not created:
            existing = self.get_conversation(
                tenant_id=tenant_id, user_id=user_id, conversation_id=conv_id
            )
            return existing or {
                "conversation_id": conv_id,
                "tenant_id": tenant_id,
                "user_id": user_id,
                "title": title,
                "messages": [],
            }
        return {
            "conversation_id": conv_id,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "title": title.strip()[:200],
            "created_at": now,
            "updated_at": now,
            "last_message_at": now,
            "message_count": 0,
            "first_question": "",
        }

    def append_message(
        self,
        *,
        conversation_id: str,
        tenant_id: str,
        user_id: str,
        role: str,
        content: str,
        agent_route: str = "",
        sql_query: str = "",
    ) -> dict[str, Any]:
        self.ensure_schema()
        message_id = new_message_id()
        now = _utcnow()
        with self._connect() as conn:
            with conn.cursor() as cur:
                # المحادثة تخص المستخدم نفسه في المستأجر نفسه فقط —
                # بلا ذلك يُنشأ سجل يتيم بلا مالك فيُرفض (عزل مزدوج)
                cur.execute(
                    """
                    UPDATE bay_conversations
                    SET updated_at = %s, last_message_at = %s,
                        title = CASE
                            WHEN title = '' AND %s = 'user'
                            THEN LEFT(%s, 120) ELSE title END
                    WHERE conversation_id = %s AND tenant_id = %s AND user_id = %s
                    """,
                    (now, now, role, content.strip(), conversation_id,
                     tenant_id, user_id),
                )
                if cur.rowcount == 0:
                    raise LookupError("محادثة غير موجودة أو لا تخص هذا المستخدم.")
                cur.execute(
                    """
                    INSERT INTO bay_messages
                        (message_id, conversation_id, tenant_id, user_id,
                         role, content, agent_route, sql_query, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (message_id, conversation_id, tenant_id, user_id,
                     role, content, agent_route or None, sql_query or None, now),
                )
            conn.commit()
        return {
            "message_id": message_id,
            "conversation_id": conversation_id,
            "role": role,
            "content": content,
            "agent_route": agent_route,
            "sql_query": sql_query,
            "created_at": now,
        }

    def list_conversations(
        self, *, tenant_id: str, user_id: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        self.ensure_schema()
        bounded = max(1, min(int(limit), 200))
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT conversation_id, title, created_at, updated_at,
                           last_message_at,
                           (SELECT COUNT(*) FROM bay_messages m
                             WHERE m.conversation_id = c.conversation_id)
                               AS message_count,
                           (SELECT content FROM bay_messages m
                             WHERE m.conversation_id = c.conversation_id
                               AND m.role = 'user'
                             ORDER BY m.created_at ASC LIMIT 1)
                               AS first_question
                    FROM bay_conversations c
                    WHERE tenant_id = %s AND user_id = %s AND NOT is_archived
                    ORDER BY COALESCE(last_message_at, updated_at) DESC
                    LIMIT %s
                    """,
                    (tenant_id, user_id, bounded),
                )
                rows = cur.fetchall()
        return [
            {
                "conversation_id": r[0],
                "title": r[1] or "",
                "created_at": r[2],
                "updated_at": r[3],
                "last_message_at": r[4],
                "message_count": int(r[5]),
                "first_question": r[6] or "",
            }
            for r in rows
        ]

    def get_conversation(
        self, *, tenant_id: str, user_id: str, conversation_id: str
    ) -> Optional[dict[str, Any]]:
        self.ensure_schema()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT conversation_id, title, created_at, updated_at
                    FROM bay_conversations
                    WHERE conversation_id = %s AND tenant_id = %s AND user_id = %s
                    """,
                    (conversation_id, tenant_id, user_id),
                )
                head = cur.fetchone()
                if head is None:
                    return None
                cur.execute(
                    """
                    SELECT message_id, role, content, agent_route, sql_query,
                           created_at
                    FROM bay_messages
                    WHERE conversation_id = %s
                    ORDER BY created_at ASC
                    """,
                    (conversation_id,),
                )
                messages = [
                    {
                        "message_id": m[0],
                        "role": m[1],
                        "content": m[2],
                        "agent_route": m[3] or "",
                        "sql_query": m[4] or "",
                        "created_at": m[5],
                    }
                    for m in cur.fetchall()
                ]
        return {
            "conversation_id": head[0],
            "title": head[1] or "",
            "created_at": head[2],
            "updated_at": head[3],
            "messages": messages,
        }

    def delete_conversation(
        self, *, tenant_id: str, user_id: str, conversation_id: str
    ) -> bool:
        self.ensure_schema()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    DELETE FROM bay_conversations
                    WHERE conversation_id = %s AND tenant_id = %s AND user_id = %s
                    """,
                    (conversation_id, tenant_id, user_id),
                )
                deleted = cur.rowcount > 0
            conn.commit()
        return deleted


class InMemoryChatHistoryRepository:
    """مستودع ذاكرة للاختبارات — نفس عقد Postgres تماماً."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._conversations: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._messages: dict[str, list[dict[str, Any]]] = defaultdict(list)

    def ensure_schema(self) -> None:
        return None

    def create_conversation(
        self, *, tenant_id: str, user_id: str, title: str, conversation_id: str = ""
    ) -> dict[str, Any]:
        with self._lock:
            conv_id = conversation_id or new_conversation_id()
            key = (tenant_id, user_id, conv_id)
            if key in self._conversations:
                return dict(self._conversations[key])
            now = _utcnow()
            record = {
                "conversation_id": conv_id,
                "tenant_id": tenant_id,
                "user_id": user_id,
                "title": title.strip()[:200],
                "created_at": now,
                "updated_at": now,
                "last_message_at": now,
                "message_count": 0,
                "first_question": "",
            }
            self._conversations[key] = record
            return dict(record)

    def append_message(
        self,
        *,
        conversation_id: str,
        tenant_id: str,
        user_id: str,
        role: str,
        content: str,
        agent_route: str = "",
        sql_query: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            key = (tenant_id, user_id, conversation_id)
            if key not in self._conversations:
                raise LookupError("محادثة غير موجودة أو لا تخص هذا المستخدم.")
            now = _utcnow()
            message_id = new_message_id()
            record = {
                "message_id": message_id,
                "role": role,
                "content": content,
                "agent_route": agent_route,
                "sql_query": sql_query,
                "created_at": now,
            }
            self._messages[conversation_id].append(record)
            conv = self._conversations[key]
            conv["message_count"] = int(conv.get("message_count", 0)) + 1
            conv["last_message_at"] = now
            conv["updated_at"] = now
            if role == "user":
                conv["first_question"] = content.strip()
                if not conv.get("title"):
                    conv["title"] = content.strip()[:120]
            return dict(record, conversation_id=conversation_id)

    def list_conversations(
        self, *, tenant_id: str, user_id: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        with self._lock:
            items = [
                dict(v) for (t, u, _), v in self._conversations.items()
                if t == tenant_id and u == user_id
            ]
        items.sort(key=lambda c: c.get("last_message_at") or c["updated_at"],
                   reverse=True)
        return items[: max(1, min(int(limit), 200))]

    def get_conversation(
        self, *, tenant_id: str, user_id: str, conversation_id: str
    ) -> Optional[dict[str, Any]]:
        with self._lock:
            record = self._conversations.get((tenant_id, user_id, conversation_id))
            if record is None:
                return None
            return {
                "conversation_id": record["conversation_id"],
                "title": record.get("title", ""),
                "created_at": record["created_at"],
                "updated_at": record["updated_at"],
                "messages": [dict(m) for m in self._messages[conversation_id]],
            }

    def delete_conversation(
        self, *, tenant_id: str, user_id: str, conversation_id: str
    ) -> bool:
        with self._lock:
            key = (tenant_id, user_id, conversation_id)
            if key not in self._conversations:
                return False
            del self._conversations[key]
            self._messages.pop(conversation_id, None)
            return True
