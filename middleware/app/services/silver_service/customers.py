from datetime import datetime
from typing import Any, Dict, Optional

from app.services.silver_service.phone_sku import _get_db, normalize_or_isolate_phone


def get_or_create_customer(
    phone: str,
    full_name: str,
    address: str,
    city: str,
    external_ref: Optional[str] = None,
) -> int:
    """Quy tắc #1: 'Một khách hàng - Một hồ sơ duy nhất' (Dedup theo SĐT)."""
    safe_phone = normalize_or_isolate_phone(phone, external_ref=external_ref, full_name=full_name)

    with _get_db() as cur:
        cur.execute("SELECT id, full_name FROM customers WHERE phone = %s;", (safe_phone,))
        existing = cur.fetchone()
        if existing:
            valid_name = full_name if (full_name and "Khách " not in full_name) else None
            valid_addr = address if (address and "Chưa rõ" not in address) else None
            valid_city = city if (city and "Chưa rõ" not in city) else None
            cur.execute(
                """
                UPDATE customers
                SET full_name = COALESCE(%s, full_name),
                    shipping_address = COALESCE(%s, shipping_address),
                    shipping_city = COALESCE(%s, shipping_city),
                    updated_at = NOW()
                WHERE id = %s RETURNING id;
                """,
                (valid_name, valid_addr, valid_city, existing["id"]),
            )
            return existing["id"]

        cur.execute(
            "INSERT INTO customers (phone, full_name, shipping_address, shipping_city) VALUES (%s, %s, %s, %s) RETURNING id;",
            (safe_phone, full_name, address, city),
        )
        created = cur.fetchone()
        if not created:
            raise RuntimeError(f"Không tạo được hồ sơ khách hàng cho {safe_phone}")
        return int(created["id"])


def link_customer_identity(customer_id: int, channel: str, identity_value: str) -> None:
    """Ánh xạ tài khoản mạng xã hội / sàn (PSID, Zalo UID, buyer_user_id) với customer_id."""
    with _get_db() as cur:
        cur.execute(
            """
            INSERT INTO customer_identities (customer_id, channel, identity_value)
            VALUES (%s, %s, %s)
            ON CONFLICT (channel, identity_value)
            DO UPDATE SET customer_id = EXCLUDED.customer_id;
            """,
            (customer_id, channel, identity_value),
        )


def get_customer_id_by_identity(channel: str, identity_value: str) -> Optional[int]:
    """Tra cứu customer_id đang gắn với khung hội thoại (channel, identity_value)."""
    with _get_db() as cur:
        cur.execute(
            """
            SELECT COALESCE(
                (SELECT customer_id FROM conversations WHERE channel = %s AND channel_conversation_id = %s AND customer_id IS NOT NULL ORDER BY id ASC LIMIT 1),
                (SELECT customer_id FROM customer_identities WHERE channel = %s AND identity_value = %s LIMIT 1)
            ) AS customer_id;
            """,
            (channel, identity_value, channel, identity_value),
        )
        row = cur.fetchone()
        return row["customer_id"] if row else None


def get_customer_by_id(customer_id: int) -> Optional[Dict[str, Any]]:
    """Tra cứu hồ sơ khách hàng theo customer_id."""
    with _get_db() as cur:
        cur.execute(
            "SELECT id, phone, full_name, shipping_address, shipping_city FROM customers WHERE id = %s;",
            (customer_id,),
        )
        row = cur.fetchone()
        return dict(row) if row else None


def get_last_closed_order_time(customer_id: int, channel: str) -> Optional[datetime]:
    """Lấy mốc thời gian chốt/đóng đơn gần nhất (status != 'draft') trên kênh tương ứng."""
    with _get_db() as cur:
        cur.execute(
            """
            SELECT COALESCE(updated_at, created_at) AS closed_at
            FROM orders
            WHERE customer_id = %s AND source_channel = %s AND status != 'draft'
            ORDER BY COALESCE(updated_at, created_at) DESC
            LIMIT 1;
            """,
            (customer_id, channel),
        )
        row = cur.fetchone()
        return row["closed_at"] if row else None
