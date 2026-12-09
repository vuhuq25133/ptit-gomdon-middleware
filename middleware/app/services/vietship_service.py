"""
VietShip Partner Sync Service
=============================
Đồng bộ đơn hàng đủ điều kiện ('processing') từ Tầng Silver sang hệ thống
kho vận đối tác VietShip (Mock Server tại port 8001):
1. Đọc chi tiết đơn hàng + danh sách `order_items` từ PostgreSQL.
2. Gửi HTTP POST tới `VIETSHIP_API_URL` kèm header `X-Idempotency-Key`.
3. Lưu kết quả (cả thành công lẫn lỗi) vào bảng `sync_audit_logs` và cập nhật
   `vietship_order_id`, `tracking_code`, trạng thái `pushed_to_vietship` vào bảng `orders`.
4. Nếu VietShip chưa bật / quá thời gian chờ, không ném ngoại lệ làm mất đơn ở Tầng Silver;
   đơn vẫn giữ nguyên trạng thái `processing` để Worker/Admin đối soát & đẩy lại.
"""
import json
import urllib.request
import urllib.error
from typing import Dict, Any
from app.core.config import settings
from app.core.database import get_db


def push_order_to_vietship(order_code: str) -> Dict[str, Any]:
    """
    Đẩy đơn hàng đã chuẩn hóa (theo `order_code`) sang VietShip API
    và ghi nhận lịch sử vào bảng `sync_audit_logs`.
    """
    with get_db() as cur:
        cur.execute(
            """
            SELECT id, order_code, source_channel, source_order_id,
                   shipping_name, shipping_phone, shipping_address, shipping_city,
                   total_amount, status, note, vietship_order_id, tracking_code
            FROM orders
            WHERE order_code = %s
            LIMIT 1;
            """,
            (order_code,)
        )
        order = cur.fetchone()
        if not order:
            return {"success": False, "error": f"Không tìm thấy đơn hàng {order_code}"}

        # Nếu đơn đã đẩy thành công trước đó -> Trả về kết quả cũ ngay (Idempotent)
        if order["status"] == "pushed_to_vietship" and order.get("vietship_order_id"):
            return {
                "success": True,
                "already_pushed": True,
                "vietship_order_id": order["vietship_order_id"],
                "tracking_code": order["tracking_code"],
            }

        # Chặn đẩy nhầm đơn 'draft' hoặc 'cancelled' sang đối tác kho vận VietShip
        if order["status"] != "processing":
            return {
                "success": False,
                "error": f"Chỉ cho phép đẩy đơn ở trạng thái 'processing' sang VietShip (hiện tại: '{order['status']}')"
            }

        cur.execute(
            """
            SELECT sku, product_name, quantity, price
            FROM order_items
            WHERE order_id = %s
            ORDER BY id ASC;
            """,
            (order["id"],)
        )
        items_rows = cur.fetchall()

    payload = {
        "source_channel": order["source_channel"],
        "source_order_id": order["source_order_id"] or order["order_code"],
        "customer_name": order["shipping_name"],
        "customer_phone": order["shipping_phone"],
        "shipping_address": order["shipping_address"],
        "shipping_city": order["shipping_city"],
        "note": order.get("note"),
        "items": [
            {
                "sku": r["sku"],
                "quantity": int(r["quantity"]),
                "price": float(r["price"])
            }
            for r in items_rows
        ],
        "total_amount": float(order["total_amount"])
    }

    idempotency_key = f"{order['source_channel']}_{order['source_order_id'] or order['order_code']}"
    req_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        settings.VIETSHIP_API_URL,
        data=req_bytes,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "X-Idempotency-Key": idempotency_key,
        },
        method="POST",
    )

    http_status = 0
    resp_data: Dict[str, Any] = {}
    sync_status = "failed"

    try:
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            http_status = resp.getcode()
            raw_body = resp.read().decode("utf-8")
            resp_data = json.loads(raw_body) if raw_body else {}
            if 200 <= http_status < 300:
                sync_status = "success"
    except urllib.error.HTTPError as http_err:
        http_status = http_err.code
        try:
            err_body = http_err.read().decode("utf-8")
            resp_data = json.loads(err_body) if err_body else {"error": str(http_err)}
        except Exception:
            resp_data = {"error": str(http_err)}
    except Exception as exc:
        http_status = 503
        resp_data = {"error": f"VietShip server chưa kết nối ({exc})"}

    # Ghi nhật ký đồng bộ vào sync_audit_logs & cập nhật trạng thái đơn hàng
    with get_db() as cur:
        cur.execute(
            """
            INSERT INTO sync_audit_logs (
                order_id, action, request_payload, response_payload, http_status, status
            ) VALUES (
                %s, 'push_to_vietship', %s::jsonb, %s::jsonb, %s, %s
            );
            """,
            (
                order["id"],
                json.dumps(payload, ensure_ascii=False),
                json.dumps(resp_data, ensure_ascii=False),
                http_status,
                sync_status,
            )
        )

        if sync_status == "success":
            vs_order_id = resp_data.get("order_id") or f"VS_{order['id']:05d}"
            tracking_code = resp_data.get("tracking_code") or f"VNPOST_{vs_order_id}"
            cur.execute(
                """
                UPDATE orders
                SET status = 'pushed_to_vietship',
                    vietship_order_id = %s,
                    tracking_code = %s,
                    updated_at = NOW()
                WHERE id = %s;
                """,
                (vs_order_id, tracking_code, order["id"])
            )
            print(
                f"   🚚 [VIETSHIP SYNC OK] Đơn {order_code} -> VietShip ID: {vs_order_id} | Vận đơn: {tracking_code}"
            )
            return {
                "success": True,
                "vietship_order_id": vs_order_id,
                "tracking_code": tracking_code,
            }
        else:
            print(
                f"   ⚠️  [VIETSHIP SYNC PENDING] Đã ghi nhận vào sync_audit_logs (HTTP {http_status}): {resp_data.get('error', resp_data)}"
            )
            return {
                "success": False,
                "http_status": http_status,
                "error": resp_data.get("error", "Đồng bộ VietShip thất bại"),
            }
