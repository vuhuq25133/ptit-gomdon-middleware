import json
from collections import defaultdict
from typing import Any, Dict, List

from app.core.database import get_db
from app.services.notification_service import (
    build_status_update_message,
    enqueue_tracking_notification,
)
from app.services.warehouse_service import record_stock_movements_in_cur

# Máy trạng thái chỉ chuyển tiến (R3): pushed_to_vietship -> packed -> shipping -> delivered | returned
VIETSHIP_STATUS_RANK: Dict[str, int] = {
    "pushed_to_vietship": 1,
    "packed": 2,
    "shipping": 3,
    "delivered": 4,
    "returned": 4,
}


def can_transition_status(current_status: str | None, target_status: str | None) -> bool:
    """Chỉ cho phép chuyển tiến hợp lệ trên các đơn đã bàn giao VietShip; chặn ngược/trùng/terminal."""
    curr_key = (current_status or "").strip().lower()
    next_key = (target_status or "").strip().lower()
    curr_rank = VIETSHIP_STATUS_RANK.get(curr_key)
    next_rank = VIETSHIP_STATUS_RANK.get(next_key)
    if curr_rank is None or next_rank is None:
        return False
    return next_rank > curr_rank


def apply_vietship_status_callback(data: Dict[str, Any]) -> Dict[str, Any]:
    """Áp dụng callback trạng thái ngược từ VietShip cho mọi đơn dùng chung tracking_code (R1, R3)."""
    tracking_code = str(data.get("tracking_code") or "").strip()
    vietship_order_id = str(data.get("vietship_order_id") or "").strip() or None
    target_status = str(data.get("status") or "").strip().lower()
    raw_order_id = data.get("raw_order_id")
    note = (data.get("note") or "").strip() or None

    if not tracking_code or target_status not in VIETSHIP_STATUS_RANK or target_status == "pushed_to_vietship":
        raise ValueError(f"Callback VietShip không hợp lệ: tracking_code={tracking_code!r}, status={target_status!r}")

    updated_orders: List[Dict[str, Any]] = []
    skipped_orders: List[Dict[str, Any]] = []

    with get_db() as cur:
        # Khóa theo mã vận đơn trong transaction để chống tranh chấp khi 2 callback tới sát nhau
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s));", (f"vs_track:{tracking_code}",))

        if vietship_order_id:
            cur.execute(
                """
                SELECT id, order_code, source_channel, customer_id, status,
                       vietship_order_id, tracking_code
                FROM orders
                WHERE tracking_code = %s OR vietship_order_id = %s
                ORDER BY created_at ASC, id ASC
                FOR UPDATE;
                """,
                (tracking_code, vietship_order_id),
            )
        else:
            cur.execute(
                """
                SELECT id, order_code, source_channel, customer_id, status,
                       vietship_order_id, tracking_code
                FROM orders
                WHERE tracking_code = %s
                ORDER BY created_at ASC, id ASC
                FOR UPDATE;
                """,
                (tracking_code,),
            )
        matched_rows = [dict(r) for r in cur.fetchall()]

        if not matched_rows:
            if raw_order_id is not None:
                cur.execute(
                    """
                    UPDATE raw_orders
                    SET process_status = 'processed', error_message = %s
                    WHERE id = %s;
                    """,
                    (f"Không tìm thấy đơn hàng khớp mã vận đơn {tracking_code}", raw_order_id),
                )
            return {
                "applied": False,
                "reason": "tracking_code_not_found",
                "tracking_code": tracking_code,
                "target_status": target_status,
                "updated_count": 0,
                "updated_order_codes": [],
                "skipped_order_codes": [],
                "notifications_queued": 0,
            }

        for ord_row in matched_rows:
            old_status = str(ord_row["status"] or "").strip().lower()
            if not can_transition_status(old_status, target_status):
                skipped_orders.append({
                    "order_id": ord_row["id"],
                    "order_code": ord_row["order_code"],
                    "current_status": old_status,
                    "target_status": target_status,
                })
                continue

            cur.execute(
                """
                UPDATE orders
                SET status = %s, updated_at = NOW()
                WHERE id = %s;
                """,
                (target_status, ord_row["id"]),
            )
            cur.execute(
                """
                INSERT INTO sync_audit_logs (
                    order_id, action, request_payload, response_payload, http_status, status
                ) VALUES (
                    %s, 'vietship_status_callback', %s::jsonb, %s::jsonb, 200, 'success'
                );
                """,
                (
                    ord_row["id"],
                    json.dumps(
                        {
                            "tracking_code": tracking_code,
                            "vietship_order_id": vietship_order_id or ord_row.get("vietship_order_id"),
                            "status": target_status,
                            "note": note,
                            "event_time": data.get("event_time"),
                        },
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {
                            "order_code": ord_row["order_code"],
                            "previous_status": old_status,
                            "current_status": target_status,
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
            if target_status == "returned":
                try:
                    cur.execute(
                        "SELECT sku, quantity FROM order_items WHERE order_id = %s;",
                        (ord_row["id"],),
                    )
                    ret_items = [dict(r) for r in cur.fetchall()]
                    if ret_items:
                        record_stock_movements_in_cur(
                            cur,
                            ret_items,
                            movement_type="return_restore",
                            order_code=str(ord_row["order_code"]),
                            actor="vietship_callback",
                            note=note or f"Hoàn tồn kho do VietShip hoàn hàng ({tracking_code})",
                        )
                except Exception:
                    pass
            updated_orders.append({**ord_row, "previous_status": old_status, "status": target_status})

        bronze_note = None
        if not updated_orders and skipped_orders:
            bronze_note = (
                f"Bỏ qua chuyển trạng thái không hợp lệ tới '{target_status}' cho "
                f"{', '.join(s['order_code'] + '(' + s['current_status'] + ')' for s in skipped_orders)}"
            )
        if raw_order_id is not None:
            cur.execute(
                """
                UPDATE raw_orders
                SET process_status = 'processed', error_message = %s
                WHERE id = %s;
                """,
                (bronze_note, raw_order_id),
            )

    # Nhắn khách 1 tin duy nhất cho mỗi khách hàng trên kênh chat FB/Zalo (kể cả kiện gộp nhiều đơn)
    chat_groups: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    for ord_row in updated_orders:
        if ord_row.get("customer_id") and ord_row.get("source_channel") in ("facebook", "zalo"):
            chat_groups[int(ord_row["customer_id"])].append(ord_row)

    notifications_queued = 0
    for customer_id, group_orders in chat_groups.items():
        codes = [o["order_code"] for o in group_orders]
        channels = sorted({o["source_channel"] for o in group_orders})
        content = build_status_update_message(
            order_codes=codes,
            tracking_code=tracking_code,
            new_status=target_status,
            note=note,
        )
        enqueue_tracking_notification({
            "customer_id": customer_id,
            "tracking_code": tracking_code,
            "order_codes": codes,
            "channels": channels,
            "dedup_key": f"NOTIFY_STATUS_{tracking_code}_{target_status}",
            "content": content,
        })
        notifications_queued += 1

    print(
        f"[WORKER VIETSHIP STATUS] {tracking_code} -> {target_status} | "
        f"updated={len(updated_orders)} | skipped={len(skipped_orders)} | notify={notifications_queued}"
    )
    return {
        "applied": len(updated_orders) > 0,
        "tracking_code": tracking_code,
        "target_status": target_status,
        "updated_count": len(updated_orders),
        "updated_order_codes": [o["order_code"] for o in updated_orders],
        "skipped_order_codes": [s["order_code"] for s in skipped_orders],
        "notifications_queued": notifications_queued,
    }
