import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.core.catalog import PRODUCT_CATALOG
from app.core.redis_client import get_redis_client

DRAFT_CTX_TTL = 86400  # 24 giờ
FALLBACK_SKU = "AW-HOOD-WWLH-L"


def draft_ctx_key(channel: str, sender_id: str) -> str:
    return f"draft_ctx:{channel.strip().lower()}:{str(sender_id).strip()}"


def empty_context(channel: str, sender_id: str, sender_name: Optional[str] = None) -> Dict[str, Any]:
    return {
        "channel": channel.strip().lower(),
        "sender_id": str(sender_id).strip(),
        "sender_name": sender_name,
        "phone": None,
        "shipping_address": None,
        "shipping_city": None,
        "items": [],
        "pending_size": None,
        "pending_qty": None,
        "inquired_items": [],
        "conflicts": [],
        "order_id": None,
        "order_code": None,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def compute_slot_status(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Tính trạng thái 4 ô tiến độ (SĐT · Địa chỉ · Sản phẩm · Size) cho Cột 3."""
    items = ctx.get("items") or []
    addr = (ctx.get("shipping_address") or "").strip()
    has_phone = bool(ctx.get("phone"))
    has_addr = bool(addr) and "chưa rõ" not in addr.lower()
    has_product = len(items) > 0
    has_size = has_product and all(bool(it.get("size")) for it in items)
    slots = {"phone": has_phone, "address": has_addr, "product": has_product, "size": has_size}
    return {**slots, "completed": sum(1 for v in slots.values() if v), "total": 4}


def attach_meta(ctx: Dict[str, Any]) -> Dict[str, Any]:
    ctx["slots"] = compute_slot_status(ctx)
    ctx["total_amount"] = sum(float(it.get("unit_price", 0)) * int(it.get("quantity", 1)) for it in ctx.get("items", []))
    ctx["updated_at"] = datetime.now(timezone.utc).isoformat()
    return ctx


def load_draft_context(channel: str, sender_id: str) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Đọc phiên nháp từ Redis; trả về (ctx, redis_ok) để fallback êm nếu Redis lỗi."""
    try:
        raw = get_redis_client().get(draft_ctx_key(channel, sender_id))
        if not raw:
            return None, True
        return json.loads(raw), True
    except Exception as e:
        print(f"[!] Redis load draft_ctx lỗi ({e}) -> fallback PostgreSQL messages.")
        return None, False


def save_draft_context(channel: str, sender_id: str, ctx: Dict[str, Any]) -> bool:
    try:
        attach_meta(ctx)
        get_redis_client().setex(draft_ctx_key(channel, sender_id), DRAFT_CTX_TTL, json.dumps(ctx, ensure_ascii=False))
        return True
    except Exception as e:
        print(f"[!] Redis save draft_ctx lỗi ({e}), tiếp tục không chặn Worker.")
        return False


def clear_draft_context(channel: str, sender_id: str) -> bool:
    try:
        get_redis_client().delete(draft_ctx_key(channel, sender_id))
        return True
    except Exception as e:
        print(f"[!] Redis clear draft_ctx lỗi ({e}).")
        return False


def resolve_draft_conflict(channel: str, sender_id: str, field: str, apply_value: bool = False) -> Optional[Dict[str, Any]]:
    """Gỡ (hoặc áp dụng rồi gỡ) một mục xung đột trên phiên nháp Redis."""
    ctx, ok = load_draft_context(channel, sender_id)
    if not ok or not ctx:
        return None
    conflicts = ctx.get("conflicts") or []
    target = next((c for c in conflicts if c.get("field") == field), None)
    if apply_value and target:
        if field == "phone" and target.get("incoming"):
            ctx["phone"] = target["incoming"]
        elif field == "address" and target.get("incoming"):
            ctx["shipping_address"] = target["incoming"]
            if target.get("incoming_city"):
                ctx["shipping_city"] = target["incoming_city"]
    ctx["conflicts"] = [c for c in conflicts if c.get("field") != field]
    save_draft_context(channel, sender_id, ctx)
    return ctx


def seed_context_from_silver_draft(
    channel: str,
    sender_id: str,
    sender_name: Optional[str],
    draft_order: Dict[str, Any],
    draft_items: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Dựng lại draft_ctx từ đơn Silver draft đang mở khi Redis trống hoặc vừa restart."""
    ctx = empty_context(channel, sender_id, sender_name)
    ctx["phone"] = draft_order.get("shipping_phone")
    addr = draft_order.get("shipping_address") or ""
    ctx["shipping_address"] = None if "Chưa rõ" in addr else (addr or None)
    city = draft_order.get("shipping_city") or ""
    ctx["shipping_city"] = None if "Chưa rõ" in city else (city or None)
    ctx["order_id"] = draft_order.get("id")
    ctx["order_code"] = draft_order.get("order_code")

    for it in draft_items:
        sku = it.get("sku") or ""
        name = it.get("name") or it.get("product_name") or ""
        if "Gợi ý mặc định" in name:
            continue
        meta = PRODUCT_CATALOG.get(sku)
        base_code = sku.rsplit("-", 1)[0] if "-" in sku else sku
        ctx["items"].append({
            "base_code": base_code,
            "sku": sku or None,
            "size": meta["size"] if meta else None,
            "name": meta["name"] if meta else name,
            "quantity": int(it.get("quantity", 1)),
            "qty_explicit": True,
            "is_generic": False,
            "price": float(it.get("price", it.get("unit_price", 0))),
            "unit_price": float(it.get("price", it.get("unit_price", 0))),
        })
    return attach_meta(ctx)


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

    # Luật 1: Câu hỏi tư vấn chỉ lưu gợi ý mờ, tuyệt đối không thêm vào danh sách mua
    if intent == "inquiry":
        inquired = list(ctx.get("inquired_items") or [])
        for it in delta.get("items") or []:
            label = it["name"].replace(" (Chưa chọn size)", "")
            if label not in inquired:
                inquired.append(label)
        ctx["inquired_items"] = inquired[-3:]
        return attach_meta(ctx), new_conflicts

    # Luật 4: SĐT & Địa chỉ — rỗng thì điền, đã có mà khác thì đẩy vào conflicts (PA 2 trung lập)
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
            c = {
                "field": "address",
                "current": cur_addr,
                "incoming": inc_addr,
                "incoming_city": inc_city,
                "message": raw_text,
            }
            _upsert_conflict(ctx, c)
            new_conflicts.append(c)
    elif inc_city and not ctx.get("shipping_city"):
        ctx["shipping_city"] = inc_city

    # Luật 2 & 3: Gộp sản phẩm, size rời, SL rời theo intent (add_item / modify_item / order)
    items = list(ctx.get("items") or [])
    inc_items = list(delta.get("items") or [])

    # Nếu khách nhắn câu chung ("lấy 2 áo size XL") khi đã có mẫu áo cụ thể -> vá vào món gần nhất
    if len(inc_items) == 1 and inc_items[0].get("is_generic") and items:
        g = inc_items[0]
        if g.get("size"):
            _apply_size_to_item(items[-1], g["size"])
        if g.get("qty_explicit"):
            items[-1]["quantity"] = g["quantity"]
        inc_items = []

    if inc_items:
        # Áp dụng pending_size / pending_qty khách đã nhắn từ lượt trước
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
        st_size = delta.get("standalone_size")
        st_qty = delta.get("standalone_qty")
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
