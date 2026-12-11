import re
from typing import Any, Dict, List, Optional, Tuple

from app.core.catalog import PRODUCT_CATALOG
from app.services.draft_context_service.storage import FALLBACK_SKU, attach_meta


def _apply_size_to_item(item: Dict[str, Any], size: str) -> Dict[str, Any]:
    sku = f"{item['base_code']}-{size}"
    meta = PRODUCT_CATALOG.get(sku)
    item["size"] = size
    item["sku"] = sku if meta else item.get("sku")
    if meta:
        item["name"] = meta["name"]
        item["price"] = meta["price"]
        item["unit_price"] = meta["price"]
    return item


def _upsert_conflict(ctx: Dict[str, Any], conflict: Dict[str, Any]) -> None:
    conflicts = [c for c in ctx.get("conflicts", []) if c.get("field") != conflict["field"]]
    conflicts.append(conflict)
    ctx["conflicts"] = conflicts


def _norm_addr(addr: Optional[str]) -> str:
    return re.sub(r"[\s,.;-]+", " ", (addr or "").strip().lower()).strip()


def merge_delta_into_context(
    ctx: Dict[str, Any],
    delta: Dict[str, Any],
    raw_text: str,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Gộp mảnh Delta mới vào phiên nháp theo 4 luật chuẩn (không đè xung đột, không nhét câu hỏi)."""
    new_conflicts: List[Dict[str, Any]] = []
    intent = delta.get("intent", "chat")

    if intent in ("empty", "cancel"):
        return attach_meta(ctx), new_conflicts

    # Luật 1: Câu hỏi tư vấn chỉ lưu gợi ý mờ, không thêm vào danh sách mua
    if intent == "inquiry":
        inquired = list(ctx.get("inquired_items") or [])
        for it in delta.get("items") or []:
            label = it["name"].replace(" (Chưa chọn size)", "")
            if label not in inquired:
                inquired.append(label)
        ctx["inquired_items"] = inquired[-3:]
        return attach_meta(ctx), new_conflicts

    # Luật 4: SĐT & Địa chỉ — rỗng thì điền, đã có mà khác thì đẩy vào conflicts
    inc_phone = delta.get("phone")
    if inc_phone:
        if not ctx.get("phone"):
            ctx["phone"] = inc_phone
        elif ctx["phone"] != inc_phone:
            c = {"field": "phone", "current": ctx["phone"], "incoming": inc_phone, "message": raw_text}
            _upsert_conflict(ctx, c)
            new_conflicts.append(c)

    inc_addr = delta.get("shipping_address")
    inc_city = delta.get("shipping_city")
    if inc_addr:
        cur_addr = ctx.get("shipping_address") or ""
        if not cur_addr or "chưa rõ" in cur_addr.lower():
            ctx["shipping_address"] = inc_addr
            ctx["shipping_city"] = inc_city or ctx.get("shipping_city")
        elif _norm_addr(cur_addr) != _norm_addr(inc_addr):
            c = {"field": "address", "current": cur_addr, "incoming": inc_addr, "incoming_city": inc_city, "message": raw_text}
            _upsert_conflict(ctx, c)
            new_conflicts.append(c)
    elif inc_city and not ctx.get("shipping_city"):
        ctx["shipping_city"] = inc_city

    # Luật 2 & 3: Gộp sản phẩm, size rời, SL rời theo intent (add_item / modify_item / order)
    items = list(ctx.get("items") or [])
    inc_items = list(delta.get("items") or [])

    if len(inc_items) == 1 and inc_items[0].get("is_generic") and items:
        g = inc_items[0]
        if g.get("size"):
            _apply_size_to_item(items[-1], g["size"])
        if g.get("qty_explicit"):
            items[-1]["quantity"] = g["quantity"]
        inc_items = []

    if inc_items:
        for it in inc_items:
            if not it.get("size") and ctx.get("pending_size"):
                _apply_size_to_item(it, ctx["pending_size"])
                ctx["pending_size"] = None
            if not it.get("qty_explicit") and ctx.get("pending_qty"):
                it["quantity"] = ctx["pending_qty"]
                it["qty_explicit"] = True
                ctx["pending_qty"] = None

        if intent == "modify_item" and items:
            items[-1:] = inc_items
        elif intent == "add_item":
            for it in inc_items:
                dup = next((x for x in items if x["base_code"] == it["base_code"] and x.get("size") == it.get("size")), None)
                if dup:
                    dup["quantity"] += it["quantity"]
                else:
                    items.append(it)
        else:
            for it in inc_items:
                same_base = next((x for x in items if x["base_code"] == it["base_code"]), None)
                if same_base and (same_base.get("size") is None or same_base.get("size") == it.get("size")):
                    if it.get("size"):
                        _apply_size_to_item(same_base, it["size"])
                    if it.get("qty_explicit"):
                        same_base["quantity"] = it["quantity"]
                elif same_base and it.get("size"):
                    _apply_size_to_item(same_base, it["size"])
                    if it.get("qty_explicit"):
                        same_base["quantity"] = it["quantity"]
                else:
                    items.append(it)
    else:
        st_size, st_qty = delta.get("standalone_size"), delta.get("standalone_qty")
        if st_size:
            if items:
                _apply_size_to_item(items[-1], st_size)
            else:
                ctx["pending_size"] = st_size
        if st_qty:
            if items:
                items[-1]["quantity"] = st_qty
                items[-1]["qty_explicit"] = True
            else:
                ctx["pending_qty"] = st_qty

    ctx["items"] = items
    return attach_meta(ctx), new_conflicts


def materialize_items_for_silver(ctx: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], bool]:
    """Chuyển items từ Redis sang format bảng Silver order_items (tạm điền size L nếu chưa chọn)."""
    items = ctx.get("items") or []
    if not items:
        meta = PRODUCT_CATALOG[FALLBACK_SKU]
        return [{
            "sku": FALLBACK_SKU,
            "name": f"{meta['name']} (⚠ Gợi ý mặc định - Cần nhân viên xác nhận)",
            "quantity": 1,
            "price": meta["price"],
            "unit_price": meta["price"],
        }], True

    ready: List[Dict[str, Any]] = []
    for it in items:
        size = it.get("size") or "L"
        sku = it.get("sku") or f"{it['base_code']}-{size}"
        meta = PRODUCT_CATALOG.get(sku) or PRODUCT_CATALOG[FALLBACK_SKU]
        name = meta["name"] if it.get("size") else f"{meta['name']} (Chưa chọn size - tạm L)"
        ready.append({
            "sku": sku if sku in PRODUCT_CATALOG else FALLBACK_SKU,
            "name": name,
            "quantity": max(1, int(it.get("quantity", 1))),
            "price": float(meta["price"]),
            "unit_price": float(meta["price"]),
        })
    return ready, False
