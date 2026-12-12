import json
from typing import Optional
from app.core.database import get_db


def save_to_bronze(source_channel: str, source_order_id: str, raw_payload: dict) -> Optional[int]:
    """Lưu nguyên vẹn JSON thô vào Tầng Bronze (bảng raw_orders) trong PostgreSQL."""
    with get_db() as cur:
        cur.execute(
            """
            INSERT INTO raw_orders (source_channel, source_order_id, raw_payload, process_status)
            VALUES (%s, %s, %s, 'pending')
            ON CONFLICT (source_channel, source_order_id) DO NOTHING
            RETURNING id;
            """,
            (source_channel, source_order_id, json.dumps(raw_payload, ensure_ascii=False))
        )
        row = cur.fetchone()
        if row:
            return row["id"]

        # Nếu đã tồn tại: kiểm tra đã processed hay bị kẹt pending/failed để retry
        cur.execute(
            """
            SELECT id, process_status
            FROM raw_orders
            WHERE source_channel = %s AND source_order_id = %s;
            """,
            (source_channel, source_order_id)
        )
        existing = cur.fetchone()
        if existing and existing["process_status"] != "processed":
            # Cho phép đẩy lại vào RabbitMQ nếu lần trước chưa xử lý thành công
            return existing["id"]
        return None


def update_bronze_status(raw_order_id: int, status: str, error_message: Optional[str] = None):
    """Cập nhật trạng thái xử lý của bản ghi Bronze sau khi Worker tiếp nhận"""
    with get_db() as cur:
        cur.execute(
            """
            UPDATE raw_orders
            SET process_status = %s, error_message = %s
            WHERE id = %s;
            """,
            (status, error_message, raw_order_id)
        )
