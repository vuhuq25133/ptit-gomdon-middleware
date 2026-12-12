import json
from typing import Any, Dict, List
from app.core.catalog import get_product_by_sku
from app.core.database import get_db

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


def check_stock_with_lock_in_cur(cur, items: List[Dict[str, Any]], include_pending_bronze: bool = True) -> None:
    """Khóa advisory theo SKU tăng dần (chống deadlock) và kiểm tra tồn kho khả dụng."""
    requested = _aggregate_requested(items)
    if not requested:
        return

    sorted_skus = sorted(requested.keys())
    for sku in sorted_skus:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s));", (sku,))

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
) -> int:
    """Kiểm tra tồn kho có khóa SKU và ghi Bronze nguyên tử trong 1 transaction."""
    with get_db() as cur:
        check_stock_with_lock_in_cur(cur, validated_items, include_pending_bronze=True)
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
