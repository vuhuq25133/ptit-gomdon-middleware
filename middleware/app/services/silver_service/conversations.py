from datetime import datetime
from typing import Any, Optional

from app.services.silver_service.phone_sku import _get_db


def get_or_create_conversation(
    channel: str,
    channel_conversation_id: str,
    customer_id: Optional[int] = None,
    sender_name: Optional[str] = None,
    sender_avatar: Optional[str] = None,
) -> int:
    """Quản lý cuộc hội thoại trong bảng conversations (Cột 1 Web Hub)."""
    with _get_db() as cur:
        cur.execute(
            "SELECT id, customer_id, sender_name, sender_avatar FROM conversations WHERE channel = %s AND channel_conversation_id = %s;",
            (channel, channel_conversation_id),
        )
        existing = cur.fetchone()
        if existing:
            updates: list[str] = []
            params: list[Any] = []
            if customer_id and not existing["customer_id"]:
                updates.append("customer_id = %s")
                params.append(customer_id)
            if sender_name:
                cur_name = existing.get("sender_name") or ""
                is_placeholder = (not cur_name) or cur_name.startswith("Khách Facebook") or cur_name.startswith("Khách Zalo")
                is_real_incoming = not (sender_name.startswith("Khách Facebook") or sender_name.startswith("Khách Zalo"))
                if not cur_name or (is_placeholder and is_real_incoming):
                    updates.append("sender_name = %s")
                    params.append(sender_name)
            if sender_avatar and not existing.get("sender_avatar"):
                updates.append("sender_avatar = %s")
                params.append(sender_avatar)
            if updates:
                params.append(existing["id"])
                cur.execute(f"UPDATE conversations SET {', '.join(updates)} WHERE id = %s;", tuple(params))
            return existing["id"]

        cur.execute(
            """
            INSERT INTO conversations (channel, channel_conversation_id, customer_id, sender_name, sender_avatar)
            VALUES (%s, %s, %s, %s, %s) RETURNING id;
            """,
            (channel, channel_conversation_id, customer_id, sender_name, sender_avatar),
        )
        created = cur.fetchone()
        if not created:
            raise RuntimeError(f"Không tạo được cuộc hội thoại {channel}:{channel_conversation_id}")
        return int(created["id"])


def save_chat_message(
    conversation_id: int,
    sender_type: str,
    content: str,
    has_extracted_order: bool = False,
    external_message_id: Optional[str] = None,
) -> int:
    """Lưu nội dung tin nhắn chống trùng theo external_message_id vào bảng messages."""
    with _get_db() as cur:
        cur.execute(
            """
            INSERT INTO messages (conversation_id, sender_type, content, has_extracted_order, external_message_id)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (conversation_id, external_message_id) DO NOTHING
            RETURNING id;
            """,
            (conversation_id, sender_type, content, has_extracted_order, external_message_id),
        )
        row = cur.fetchone()
        if row:
            return row["id"]
        cur.execute(
            "SELECT id FROM messages WHERE conversation_id = %s AND external_message_id = %s LIMIT 1;",
            (conversation_id, external_message_id),
        )
        existing = cur.fetchone()
        return existing["id"] if existing else 0


def get_recent_customer_messages(
    conversation_id: int,
    limit: int = 6,
    since: Optional[datetime] = None,
) -> list:
    """Lấy danh sách tin nhắn gần nhất của khách trong cùng hội thoại (theo thứ tự cũ -> mới)."""
    with _get_db() as cur:
        if since is not None:
            cur.execute(
                """
                SELECT content FROM messages
                WHERE conversation_id = %s AND sender_type = 'customer' AND content IS NOT NULL AND created_at > %s
                ORDER BY created_at DESC, id DESC LIMIT %s;
                """,
                (conversation_id, since, limit),
            )
        else:
            cur.execute(
                """
                SELECT content FROM messages
                WHERE conversation_id = %s AND sender_type = 'customer' AND content IS NOT NULL
                ORDER BY created_at DESC, id DESC LIMIT %s;
                """,
                (conversation_id, limit),
            )
        return [r["content"] for r in reversed(cur.fetchall())]
