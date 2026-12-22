import json
import sys
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.core.config import settings
from app.core.database import get_db as _default_get_db
from app.services.batch_dispatcher.grouping import (
    build_consolidation_parcels,
    get_batch_tz as _get_tz,
    get_next_cutoff_info,
)
from app.services.notification_service import enqueue_tracking_notification as _default_enqueue
from app.services.warehouse_service import mark_fulfillments_handed_over_in_cur


def _pkg_attr(name: str, default: Any) -> Any:
    pkg = sys.modules.get("app.services.batch_dispatcher")
    return getattr(pkg, name, default)


def _http_post_json(url: str, payload: Dict[str, Any], headers: Dict[str, str], timeout: float = 5.0):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = resp.getcode()
            raw = resp.read().decode("utf-8")
            return code, (json.loads(raw) if raw else {}), (200 <= code < 300)
    except urllib.error.HTTPError as err:
        try:
            body = json.loads(err.read().decode("utf-8") or "{}")
        except Exception:
            body = {"error": str(err)}
        return err.code, body, False
    except Exception as exc:
        return 503, {"error": f"VietShip server chưa kết nối ({exc})"}, False


def _insert_audit_log(cur, order_id: int, req_payload: Dict[str, Any], resp_payload: Dict[str, Any], http_status: int, status: str):
    cur.execute(
        """
        INSERT INTO sync_audit_logs (order_id, action, request_payload, response_payload, http_status, status)
        VALUES (%s, 'push_to_vietship', %s::jsonb, %s::jsonb, %s, %s);
        """,
        (order_id, json.dumps(req_payload, ensure_ascii=False), json.dumps(resp_payload, ensure_ascii=False), http_status, status),
    )


def get_pending_batch_summary() -> Dict[str, Any]:
    """Thống kê đơn chờ gom đợt, nhóm dự kiến gộp cùng khách và đếm ngược Cut-off."""
    get_db_fn = _pkg_attr("get_db", _default_get_db)
    with get_db_fn() as cur:
        cur.execute(
            """
            SELECT id, order_code, source_channel, source_order_id, customer_id,
                   shipping_name, shipping_phone, shipping_address, shipping_city,
                   total_amount, status, note, created_at
            FROM orders
            WHERE status = 'processing' AND source_channel = ANY(%s)
            ORDER BY created_at ASC, id ASC;
            """,
            (list(settings.BATCH_CHANNELS),),
        )
        orders = [dict(r) for r in cur.fetchall()]

    parcels = build_consolidation_parcels(orders, {})
    mergeable = [
        {
            "customer_id": p["customer_id"], "customer_name": p["customer_name"],
            "order_codes": p["order_codes"], "channels": p["channels"],
            "shipping_address": p["shipping_address"], "shipping_city": p["shipping_city"],
            "total_amount": p["total_amount"],
        }
        for p in parcels if len(p["order_codes"]) > 1
    ]
    by_cust: Dict[int, List[Dict[str, Any]]] = {}
    for p in parcels:
        if p.get("customer_id"):
            by_cust.setdefault(int(p["customer_id"]), []).append(p)
    diff_warnings = [
        {
            "customer_id": cid, "customer_name": grp[0]["customer_name"],
            "parcel_count": len(grp), "order_codes": [c for p in grp for c in p["order_codes"]],
        }
        for cid, grp in by_cust.items() if len(grp) > 1
    ]
    return {
        "success": True,
        "pending_orders": len(orders),
        "estimated_parcels": len(parcels),
        "saved_parcels": max(0, len(orders) - len(parcels)),
        "mergeable_groups": mergeable,
        "different_address_warnings": diff_warnings,
        "schedule": get_next_cutoff_info(),
    }


def dispatch_pending_batch(trigger: str = "manual", batch_id: Optional[str] = None) -> Dict[str, Any]:
    """Khóa đơn processing -> dispatching, gom kiện xuyên kênh và đẩy lô sang VietShip."""
    get_db_fn = _pkg_attr("get_db", _default_get_db)
    post_fn = _pkg_attr("_http_post_json", _http_post_json)
    enqueue_fn = _pkg_attr("enqueue_tracking_notification", _default_enqueue)
    effective_batch_id = batch_id or f"BATCH_{datetime.now(_get_tz()).strftime('%Y%m%d_%H%M%S')}"

    with get_db_fn() as cur:
        cur.execute(
            """
            SELECT id, order_code, source_channel, source_order_id, customer_id,
                   shipping_name, shipping_phone, shipping_address, shipping_city,
                   total_amount, status, note, created_at
            FROM orders
            WHERE status = 'processing' AND source_channel = ANY(%s)
            ORDER BY created_at ASC, id ASC
            FOR UPDATE SKIP LOCKED;
            """,
            (list(settings.BATCH_CHANNELS),),
        )
        claimed = [dict(r) for r in cur.fetchall()]
        if not claimed:
            return {
                "success": True, "batch_id": effective_batch_id, "trigger": trigger,
                "dispatched_orders": 0, "dispatched_parcels": 0, "merged_savings": 0,
                "parcels": [], "message": "Hiện không có đơn chờ gom đợt.",
            }
        claimed_ids = [int(o["id"]) for o in claimed]
        cur.execute("UPDATE orders SET status = 'dispatching', updated_at = NOW() WHERE id = ANY(%s);", (claimed_ids,))
        cur.execute("SELECT order_id, sku, product_name, quantity, price FROM order_items WHERE order_id = ANY(%s) ORDER BY id ASC;", (claimed_ids,))
        items_map: Dict[int, List[Dict[str, Any]]] = {}
        for row in cur.fetchall():
            items_map.setdefault(int(row["order_id"]), []).append(dict(row))

    parcels = build_consolidation_parcels(claimed, items_map)
    parcel_fields = ("parcel_key", "order_codes", "source_channel", "source_order_id", "customer_name", "customer_phone", "shipping_address", "shipping_city", "note", "items", "total_amount")
    batch_payload = {"batch_id": effective_batch_id, "trigger": trigger, "parcels": [{k: p[k] for k in parcel_fields} for p in parcels]}

    http_status, resp_data, ok = post_fn(settings.VIETSHIP_BATCH_API_URL, batch_payload, {"X-Idempotency-Key": effective_batch_id}, timeout=6.0)
    if not ok:
        with get_db_fn() as cur:
            cur.execute("UPDATE orders SET status = 'processing', updated_at = NOW() WHERE id = ANY(%s) AND status = 'dispatching';", (claimed_ids,))
            for p in parcels:
                for oid in p["order_ids"]:
                    _insert_audit_log(cur, oid, {"batch_id": effective_batch_id, "trigger": trigger, "order_codes": p["order_codes"]}, resp_data, http_status, "failed")
        return {"success": False, "batch_id": effective_batch_id, "trigger": trigger, "http_status": http_status, "error": resp_data.get("error", "Đẩy đợt VietShip thất bại")}

    results_list = resp_data.get("results") or []
    res_by_key = {r.get("parcel_key"): r for r in results_list if isinstance(r, dict)}
    parcel_summaries, notify_jobs = [], []

    with get_db_fn() as cur:
        for idx, p in enumerate(parcels):
            res_item = res_by_key.get(p["parcel_key"]) or (results_list[idx] if idx < len(results_list) else {})
            vs_id = res_item.get("order_id") or f"VS_{p['order_ids'][0]:05d}"
            tracking = res_item.get("tracking_code") or f"VNPOST_{vs_id}"
            cur.execute(
                "UPDATE orders SET status = 'pushed_to_vietship', vietship_order_id = %s, tracking_code = %s, updated_at = NOW() WHERE id = ANY(%s);",
                (vs_id, tracking, p["order_ids"]),
            )
            mark_fulfillments_handed_over_in_cur(cur, p["order_ids"])
            audit_req = {"batch_id": effective_batch_id, "trigger": trigger, "parcel_key": p["parcel_key"], "consolidated_order_codes": p["order_codes"], "total_amount": p["total_amount"]}
            for oid in p["order_ids"]:
                _insert_audit_log(cur, oid, audit_req, res_item, http_status, "success")
            parcel_summaries.append({"parcel_key": p["parcel_key"], "order_codes": p["order_codes"], "vietship_order_id": vs_id, "tracking_code": tracking, "consolidated": len(p["order_codes"]) > 1, "total_amount": p["total_amount"]})
            notify_jobs.append({
                "batch_id": effective_batch_id, "customer_id": p["customer_id"], "channels": p["channels"],
                "order_codes": p["order_codes"], "total_amount": p["total_amount"], "tracking_code": tracking,
                "shipping_address": p["shipping_address"], "shipping_city": p["shipping_city"], "dedup_key": f"NOTIFY_TRACK_{tracking}",
            })

    queued = sum(1 for job in notify_jobs if (r := enqueue_fn(job)).get("queued") or r.get("notified"))
    savings = max(0, len(claimed) - len(parcels))
    print(f"[BATCH DISPATCH OK] {effective_batch_id} ({trigger}) | {len(claimed)} don -> {len(parcels)} kien (tiet kiem {savings} kien) | FIFO notify={queued}")
    return {
        "success": True, "batch_id": effective_batch_id, "trigger": trigger,
        "dispatched_orders": len(claimed), "dispatched_parcels": len(parcels),
        "merged_savings": savings, "notifications_queued": queued, "parcels": parcel_summaries,
    }


def express_push_order(order_code: str) -> Dict[str, Any]:
    """Đẩy Hỏa tốc 1 đơn ngoài khung giờ Cut-off (khóa SKIP LOCKED -> dispatching)."""
    get_db_fn = _pkg_attr("get_db", _default_get_db)
    post_fn = _pkg_attr("_http_post_json", _http_post_json)
    enqueue_fn = _pkg_attr("enqueue_tracking_notification", _default_enqueue)

    with get_db_fn() as cur:
        cur.execute(
            """
            SELECT id, order_code, source_channel, source_order_id, customer_id,
                   shipping_name, shipping_phone, shipping_address, shipping_city,
                   total_amount, status, note, vietship_order_id, tracking_code
            FROM orders WHERE order_code = %s FOR UPDATE SKIP LOCKED;
            """,
            (order_code,),
        )
        order = cur.fetchone()
        if not order:
            cur.execute("SELECT id FROM orders WHERE order_code = %s LIMIT 1;", (order_code,))
            if not cur.fetchone():
                return {"success": False, "error": f"Không tìm thấy đơn hàng {order_code}"}
            return {"success": False, "conflict": True, "error": f"Đơn {order_code} đang được gom đợt vận chuyển, vui lòng thử lại sau ít giây."}

        order = dict(order)
        if order["status"] == "pushed_to_vietship" and order.get("vietship_order_id"):
            return {"success": True, "already_pushed": True, "vietship_order_id": order["vietship_order_id"], "tracking_code": order["tracking_code"]}
        if order["status"] == "dispatching":
            return {"success": False, "conflict": True, "error": f"Đơn {order_code} đang được gom đợt vận chuyển, không thể đẩy trùng."}
        if order["status"] != "processing":
            return {"success": False, "error": f"Chỉ cho phép đẩy Hỏa tốc đơn đang ở 'processing' (hiện tại: '{order['status']}')."}

        cur.execute("UPDATE orders SET status = 'dispatching', updated_at = NOW() WHERE id = %s;", (order["id"],))
        cur.execute("SELECT sku, product_name, quantity, price FROM order_items WHERE order_id = %s ORDER BY id ASC;", (order["id"],))
        items_rows = [dict(r) for r in cur.fetchall()]

    payload = {
        "source_channel": order["source_channel"], "source_order_id": order["source_order_id"] or order["order_code"],
        "customer_name": order["shipping_name"], "customer_phone": order["shipping_phone"],
        "shipping_address": order["shipping_address"], "shipping_city": order["shipping_city"],
        "note": order.get("note"),
        "items": [{"sku": r["sku"], "quantity": int(r["quantity"]), "price": float(r["price"])} for r in items_rows],
        "total_amount": float(order["total_amount"]),
    }
    idem_key = f"{order['source_channel']}_{order['source_order_id'] or order['order_code']}"
    http_status, resp_data, ok = post_fn(settings.VIETSHIP_API_URL, payload, {"X-Idempotency-Key": idem_key}, timeout=4.0)

    with get_db_fn() as cur:
        _insert_audit_log(cur, order["id"], {**payload, "trigger": "express"}, resp_data, http_status, "success" if ok else "failed")
        if not ok:
            cur.execute("UPDATE orders SET status = 'processing', updated_at = NOW() WHERE id = %s AND status = 'dispatching';", (order["id"],))
            return {"success": False, "http_status": http_status, "error": resp_data.get("error", "Đẩy Hỏa tốc sang VietShip thất bại")}
        vs_id = resp_data.get("order_id") or f"VS_{order['id']:05d}"
        tracking = resp_data.get("tracking_code") or f"VNPOST_{vs_id}"
        cur.execute("UPDATE orders SET status = 'pushed_to_vietship', vietship_order_id = %s, tracking_code = %s, updated_at = NOW() WHERE id = %s;", (vs_id, tracking, order["id"]))
        mark_fulfillments_handed_over_in_cur(cur, [order["id"]])

    notify_queued = False
    if order["source_channel"] in ("facebook", "zalo") and order.get("customer_id"):
        q_res = enqueue_fn({
            "customer_id": order["customer_id"], "channels": [order["source_channel"]], "order_codes": [order["order_code"]],
            "total_amount": float(order["total_amount"]), "tracking_code": tracking,
            "shipping_address": order["shipping_address"], "shipping_city": order["shipping_city"], "dedup_key": f"NOTIFY_TRACK_{tracking}",
        })
        notify_queued = bool(q_res.get("queued") or q_res.get("notified"))

    print(f"[EXPRESS PUSH OK] {order_code} -> {vs_id} ({tracking}) | notify={notify_queued}")
    return {"success": True, "vietship_order_id": vs_id, "tracking_code": tracking, "notification_queued": notify_queued, "customer_notified": notify_queued}
