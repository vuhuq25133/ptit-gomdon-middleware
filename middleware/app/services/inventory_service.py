import json
from typing import Any, Dict, List, Optional
from app.core.catalog import get_product_by_sku
from app.core.database import get_db
from app.services.promotion_service import consume_promotion_usage_in_cur

STOCK_EXCLUDED_STATUSES = ("draft", "cancelled", "returned")


class InsufficientStockError(Exception):
    """Ném ra khi tồn kho khả dụng nhỏ hơn số lượng đặt."""

    def __init__(self, shortages: List[Dict[str, Any]]):
        self.shortages = shortages
        parts = [f"{s['sku']} (đặt {s['requested']}, còn {s['available']})" for s in shortages]
        super().__init__("Không đủ tồn kho: " + ", ".join(parts))


def _aggregate_requested(items: List[Dict[str, Any]]) -> Dict[str, int]:
    requested: Dict[str, int] = {}
    for it in items or []:
        sku = str(it.get("sku") or "").strip().upper()
        qty = max(1, int(it.get("quantity") or 1))
        if sku:
            requested[sku] = requested.get(sku, 0) + qty
    return requested


def get_db_inventory_map() -> Dict[str, Dict[str, Any]]:
    """Đọc bảng inventory_items (tổng nhập & đơn giá thực 290 SKU) từ PostgreSQL (fallback rỗng nếu DB chưa sẵn sàng)."""
    inv_map: Dict[str, Dict[str, Any]] = {}
    try:
        with get_db() as cur:
            cur.execute(
                """
                SELECT sku, base_stock, unit_price, low_stock_threshold, image_url, description
                FROM inventory_items;
                """
            )
            for row in cur.fetchall():
                sku = str(row.get("sku") or "").strip().upper()
                if sku:
                    inv_map[sku] = {
                        "base_stock": int(row["base_stock"]),
                        "unit_price": float(row["unit_price"]),
                        "low_stock_threshold": int(row.get("low_stock_threshold") or 5),
                        "image_url": row.get("image_url") or "",
                        "description": row.get("description") or "",
                    }
    except Exception:
        return {}
    return inv_map


def get_authoritative_product(sku: str, cur=None) -> Optional[Dict[str, Any]]:
    """Lấy thông tin sản phẩm chuẩn ưu tiên đơn giá và tồn kho thực từ bảng inventory_items (fallback catalog.py)."""
    base_meta = get_product_by_sku(sku)
    if not base_meta:
        return None
    norm_sku = base_meta["sku"]
    result = dict(base_meta)
    try:
        if cur is not None:
            cur.execute(
                "SELECT base_stock, unit_price, image_url, description FROM inventory_items WHERE sku = %s LIMIT 1;",
                (norm_sku,),
            )
            row = cur.fetchone()
        else:
            with get_db() as db_cur:
                db_cur.execute(
                    "SELECT base_stock, unit_price, image_url, description FROM inventory_items WHERE sku = %s LIMIT 1;",
                    (norm_sku,),
                )
                row = db_cur.fetchone()
        if row and row.get("base_stock") is not None:
            result["stock"] = int(row["base_stock"])
        if row and row.get("unit_price") is not None:
            result["price"] = float(row["unit_price"])
        if row and row.get("image_url"):
            result["image_url"] = row["image_url"]
        if row and row.get("description"):
            result["description"] = row["description"]
    except Exception:
        pass
    return result


def check_stock_with_lock_in_cur(cur, items: List[Dict[str, Any]], include_pending_bronze: bool = True) -> None:
    """Khóa advisory theo SKU tăng dần (chống deadlock) và kiểm tra tồn kho khả dụng từ bảng inventory_items."""
    requested = _aggregate_requested(items)
    if not requested:
        return

    sorted_skus = sorted(requested.keys())
    for sku in sorted_skus:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s));", (sku,))

    # Ưu tiên tồn kho gốc từ bảng inventory_items trong PostgreSQL (fallback catalog.py cho mock unit test)
    db_stock_map: Dict[str, int] = {}
    try:
        cur.execute(
            "SELECT sku, base_stock FROM inventory_items WHERE sku = ANY(%s);",
            (sorted_skus,),
        )
        for row in cur.fetchall():
            if row and row.get("sku") and row.get("base_stock") is not None:
                db_stock_map[str(row["sku"]).strip().upper()] = int(row["base_stock"])
    except Exception:
        db_stock_map = {}

    cur.execute(
        """
        SELECT oi.sku, COALESCE(SUM(oi.quantity), 0)::int AS sold_qty
        FROM order_items oi
        JOIN orders o ON o.id = oi.order_id
        WHERE oi.sku = ANY(%s)
          AND o.status NOT IN ('draft', 'cancelled', 'returned')
        GROUP BY oi.sku;
        """,
        (sorted_skus,),
    )
    sold_map = {r["sku"]: int(r["sold_qty"] or 0) for r in cur.fetchall()}

    pending_map: Dict[str, int] = {}
    if include_pending_bronze:
        cur.execute(
            """
            SELECT raw_payload->'validated_items' AS items
            FROM raw_orders
            WHERE source_channel = 'landing_page'
              AND process_status = 'pending';
            """
        )
        for row in cur.fetchall():
            for p_item in (row.get("items") or []):
                p_sku = str(p_item.get("sku") or "").strip().upper()
                if p_sku in requested:
                    pending_map[p_sku] = pending_map.get(p_sku, 0) + int(p_item.get("quantity") or 0)

    shortages: List[Dict[str, Any]] = []
    for sku in sorted_skus:
        meta = get_product_by_sku(sku)
        if sku in db_stock_map:
            initial_stock = db_stock_map[sku]
        else:
            initial_stock = int(meta.get("stock", 20)) if meta else 20
        available = max(0, initial_stock - sold_map.get(sku, 0) - pending_map.get(sku, 0))
        if requested[sku] > available:
            shortages.append({
                "sku": sku,
                "name": meta["name"] if meta else sku,
                "requested": requested[sku],
                "available": available,
            })

    if shortages:
        raise InsufficientStockError(shortages)


def get_live_sold_map(include_pending_bronze: bool = True) -> tuple[Dict[str, int], bool]:
    """Truy vấn tổng số lượng đã bán/giữ tồn thực tế theo từng SKU (status NOT IN draft/cancelled/returned) cho K6."""
    sold_map: Dict[str, int] = {}
    try:
        with get_db() as cur:
            cur.execute(
                """
                SELECT oi.sku, COALESCE(SUM(oi.quantity), 0)::int AS sold_qty
                FROM order_items oi
                JOIN orders o ON o.id = oi.order_id
                WHERE o.status NOT IN ('draft', 'cancelled', 'returned')
                GROUP BY oi.sku;
                """
            )
            for row in cur.fetchall():
                sku = str(row["sku"] or "").strip().upper()
                if sku:
                    sold_map[sku] = int(row["sold_qty"] or 0)

            if include_pending_bronze:
                cur.execute(
                    """
                    SELECT raw_payload->'validated_items' AS items
                    FROM raw_orders
                    WHERE source_channel = 'landing_page'
                      AND process_status = 'pending';
                    """
                )
                for row in cur.fetchall():
                    for p_item in (row.get("items") or []):
                        p_sku = str(p_item.get("sku") or "").strip().upper()
                        if p_sku:
                            sold_map[p_sku] = sold_map.get(p_sku, 0) + int(p_item.get("quantity") or 0)
        return sold_map, True
    except Exception as exc:
        print(f"[!] [INVENTORY LIVE] Không thể truy vấn tồn kho live ({exc}), dùng tồn khởi tạo mặc định.")
        return {}, False


def save_landing_order_with_stock_guard(
    source_order_id: str,
    raw_payload: Dict[str, Any],
    validated_items: List[Dict[str, Any]],
    voucher_code: Optional[str] = None,
) -> int:
    """Kiểm tra tồn kho có khóa SKU, tăng nguyên tử lượt dùng voucher (nếu có) và ghi Bronze trong 1 transaction."""
    with get_db() as cur:
        check_stock_with_lock_in_cur(cur, validated_items, include_pending_bronze=True)
        if voucher_code:
            consume_promotion_usage_in_cur(cur, voucher_code)
        cur.execute(
            """
            INSERT INTO raw_orders (source_channel, source_order_id, raw_payload, process_status)
            VALUES ('landing_page', %s, %s::jsonb, 'pending')
            ON CONFLICT (source_channel, source_order_id) DO NOTHING
            RETURNING id;
            """,
            (source_order_id, json.dumps(raw_payload, ensure_ascii=False)),
        )
        row = cur.fetchone()
        if row:
            return int(row["id"])
        cur.execute(
            "SELECT id FROM raw_orders WHERE source_channel = 'landing_page' AND source_order_id = %s;",
            (source_order_id,),
        )
        existing = cur.fetchone()
        if not existing:
            raise RuntimeError(f"Không tìm thấy bản ghi Bronze vừa lưu cho {source_order_id}")
        return int(existing["id"])
