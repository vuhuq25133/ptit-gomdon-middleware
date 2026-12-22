import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.core.catalog import get_product_by_sku
from app.services.silver_service.phone_sku import _get_db, resolve_standard_sku
from app.services.warehouse_service import (
    ensure_fulfillment_in_cur,
    record_stock_movements_in_cur,
)


def _prepare_order_item(item: dict, source_channel: str, source_order_id: str, status: str, cur) -> tuple:
    """Chuẩn hóa SKU, tên sản phẩm, số lượng và đơn giá trước khi ghi order_items."""
    raw_sku = (item.get("sku") or item.get("model_sku") or item.get("seller_sku") or "").strip()
    if not raw_sku and status == "processing":
        raise ValueError(f"MISSING_SKU: Dòng sản phẩm trong đơn {source_order_id} bị thiếu mã SKU")

    std_sku = resolve_standard_sku(source_channel, raw_sku or "AW-HOOD-WWLH-L", cur=cur)
    catalog_meta = get_product_by_sku(std_sku)

    if status == "processing" and not catalog_meta:
        raise ValueError(
            f"UNMAPPED_SKU: Mã SKU '{raw_sku}' (quy đổi: '{std_sku}') từ kênh '{source_channel}' "
            f"chưa có trong Danh mục chuẩn / bảng sku_mappings"
        )

    raw_name = item.get("product_name") or item.get("name") or item.get("item_name")
    final_name = catalog_meta["name"] if (catalog_meta and (not raw_name or "Gợi ý mặc định" not in raw_name)) else (raw_name or f"Sản phẩm {std_sku}")

    raw_qty = item.get("quantity")
    if raw_qty is None:
        raw_qty = item.get("model_quantity_purchased", 1)
    qty = int(raw_qty)
    if qty <= 0:
        raise ValueError(f"INVALID_QUANTITY: Số lượng sản phẩm '{std_sku}' phải lớn hơn 0 (nhận: {qty})")

    raw_price = float(item.get("price") or item.get("unit_price") or 0.0)
    db_unit_price: Optional[float] = None
    if catalog_meta:
        try:
            cur.execute("SELECT unit_price FROM inventory_items WHERE sku = %s LIMIT 1;", (std_sku,))
            inv_row = cur.fetchone()
            if inv_row and inv_row.get("unit_price") is not None:
                db_unit_price = float(inv_row["unit_price"])
        except Exception:
            db_unit_price = None

    own_channels = ("landing_page", "facebook", "zalo")
    if catalog_meta and (raw_price <= 0 or source_channel in own_channels):
        final_price = db_unit_price if db_unit_price is not None else float(catalog_meta["price"])
    else:
        final_price = raw_price if raw_price > 0 else (db_unit_price if db_unit_price is not None else (float(catalog_meta["price"]) if catalog_meta else 0.0))

    return std_sku, final_name, qty, final_price


def _recalculate_order_total(cur, order_id: int, fallback_total: float = 0.0) -> float:
    """Tính lại tổng tiền đơn hàng trực tiếp từ bảng order_items trong cùng transaction."""
    cur.execute("SELECT COALESCE(SUM(quantity * price), 0) AS real_total FROM order_items WHERE order_id = %s;", (order_id,))
    sum_row = cur.fetchone()
    return float(sum_row["real_total"]) if sum_row else fallback_total


def create_silver_order(
    raw_order_id: int,
    source_channel: str,
    source_order_id: str,
    customer_id: int,
    shipping_name: str,
    shipping_phone: str,
    shipping_address: str,
    shipping_city: str,
    items: list,
    total_amount: float,
    status: str = "processing",
    note: Optional[str] = None,
    subtotal_amount: Optional[float] = None,
    discount_amount: float = 0.0,
    promotion_code: Optional[str] = None,
) -> str:
    """Chuẩn hóa và lưu trữ vào Tầng Silver (orders + order_items + phiếu kho 5 kênh, idempotent theo kênh + mã nguồn)."""
    if status == "processing" and (not items or len(items) == 0):
        raise ValueError(f"EMPTY_ORDER_ITEMS: Đơn hàng {source_channel}:{source_order_id} không có sản phẩm nào")

    order_code = f"ORD_{datetime.now().strftime('%Y%m%d')}_{uuid.uuid4().hex[:6].upper()}"
    safe_discount = max(0.0, float(discount_amount or 0.0))
    safe_promo_code = (promotion_code or "").strip().upper()[:50] or None

    with _get_db() as cur:
        cur.execute(
            """
            INSERT INTO orders (
                order_code, source_channel, source_order_id, customer_id,
                shipping_name, shipping_phone, shipping_address, shipping_city,
                subtotal_amount, discount_amount, promotion_code,
                total_amount, status, raw_order_id, note
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (source_channel, source_order_id) DO NOTHING
            RETURNING id, order_code;
            """,
            (
                order_code, source_channel, source_order_id, customer_id,
                shipping_name, shipping_phone, shipping_address, shipping_city,
                subtotal_amount, safe_discount, safe_promo_code,
                total_amount, status, raw_order_id, note,
            ),
        )
        order_row = cur.fetchone()
        if not order_row:
            cur.execute("SELECT order_code FROM orders WHERE source_channel = %s AND source_order_id = %s;", (source_channel, source_order_id))
            existing_order = cur.fetchone()
            return existing_order["order_code"] if existing_order else order_code

        order_id = order_row["id"]
        inserted_items: List[Dict[str, Any]] = []
        for item in items:
            std_sku, final_name, qty, final_price = _prepare_order_item(item, source_channel, source_order_id, status, cur)
            cur.execute(
                "INSERT INTO order_items (order_id, sku, product_name, quantity, price) VALUES (%s, %s, %s, %s, %s);",
                (order_id, std_sku, final_name, qty, final_price),
            )
            inserted_items.append({"sku": std_sku, "quantity": qty})

        computed_subtotal = _recalculate_order_total(cur, order_id, fallback_total=float(subtotal_amount or total_amount or 0.0))
        clamped_discount = min(safe_discount, computed_subtotal)
        computed_total = max(0.0, computed_subtotal - clamped_discount)
        cur.execute(
            """
            UPDATE orders
            SET subtotal_amount = %s,
                discount_amount = %s,
                promotion_code = %s,
                total_amount = %s
            WHERE id = %s;
            """,
            (computed_subtotal, clamped_discount, safe_promo_code, computed_total, order_id),
        )

        # Mọi đơn đủ điều kiện xuất bán (processing) trên cả 5 kênh đều sinh phiếu kho & ghi sổ cái giữ tồn
        if status == "processing":
            ensure_fulfillment_in_cur(cur, order_id, status="pending_pick")
            record_stock_movements_in_cur(
                cur,
                inserted_items,
                movement_type="sale",
                order_code=order_code,
                actor=source_channel,
                note=f"Giữ tồn kho cho đơn {order_code} ({source_channel})",
            )

    return order_code


def get_existing_draft_order(customer_id: int, channel: str = "facebook") -> Optional[Dict[str, Any]]:
    """Tra cứu đơn nháp ('draft') gần nhất của khách trên kênh tương ứng."""
    with _get_db() as cur:
        cur.execute(
            """
            SELECT id, order_code, shipping_name, shipping_phone, shipping_address, shipping_city, total_amount, note
            FROM orders
            WHERE customer_id = %s AND status = 'draft' AND source_channel = %s
            ORDER BY created_at DESC LIMIT 1;
            """,
            (customer_id, channel),
        )
        row = cur.fetchone()
        return dict(row) if row else None


def get_order_items(order_id: int) -> List[Dict[str, Any]]:
    """Lấy danh sách sản phẩm thuộc 1 đơn Silver."""
    with _get_db() as cur:
        cur.execute(
            "SELECT id, sku, product_name AS name, quantity, price FROM order_items WHERE order_id = %s ORDER BY id ASC;",
            (order_id,),
        )
        return [dict(r) for r in cur.fetchall()]


def update_silver_draft_order(
    order_id: int,
    raw_order_id: int,
    shipping_name: Optional[str] = None,
    shipping_phone: Optional[str] = None,
    shipping_address: Optional[str] = None,
    shipping_city: Optional[str] = None,
    items: Optional[list] = None,
    total_amount: Optional[float] = None,
    note: Optional[str] = None,
) -> str:
    """Làm giàu thông tin vào đơn nháp hiện có khi khách chat bổ sung."""
    with _get_db() as cur:
        cur.execute(
            "SELECT order_code, source_channel, shipping_name, shipping_phone, shipping_address, shipping_city, total_amount FROM orders WHERE id = %s;",
            (order_id,),
        )
        cur_order = cur.fetchone()
        if not cur_order:
            return ""

        new_name = shipping_name if (shipping_name and "Khách Facebook" not in shipping_name and "Khách Zalo" not in shipping_name) else cur_order["shipping_name"]
        new_phone = shipping_phone or cur_order["shipping_phone"]
        new_address = shipping_address if (shipping_address and "Chưa rõ" not in shipping_address) else cur_order["shipping_address"]
        new_city = shipping_city if (shipping_city and "Chưa rõ" not in shipping_city) else cur_order["shipping_city"]

        if items and len(items) > 0 and not any("Gợi ý mặc định" in it.get("name", "") for it in items):
            cur.execute("DELETE FROM order_items WHERE order_id = %s;", (order_id,))
            order_channel = cur_order.get("source_channel") or "facebook"
            for item in items:
                std_sku, final_name, qty, final_price = _prepare_order_item(item, order_channel, f"DRAFT_{order_id}", "draft", cur)
                cur.execute(
                    "INSERT INTO order_items (order_id, sku, product_name, quantity, price) VALUES (%s, %s, %s, %s, %s);",
                    (order_id, std_sku, final_name, qty, final_price),
                )

        new_total = _recalculate_order_total(cur, order_id, fallback_total=float(cur_order["total_amount"]))
        cur.execute(
            """
            UPDATE orders
            SET shipping_name = %s, shipping_phone = %s, shipping_address = %s, shipping_city = %s,
                total_amount = %s, raw_order_id = %s, note = COALESCE(%s, note), updated_at = NOW()
            WHERE id = %s;
            """,
            (new_name, new_phone, new_address, new_city, new_total, raw_order_id, note, order_id),
        )
        return cur_order["order_code"]
