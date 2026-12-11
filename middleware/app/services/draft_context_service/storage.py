import json
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.core.catalog import PRODUCT_CATALOG
from app.core.redis_client import get_redis_client as _default_get_redis

DRAFT_CTX_TTL = 86400  # 24 giờ
FALLBACK_SKU = "AW-HOOD-WWLH-L"


def _get_redis():
    pkg = sys.modules.get("app.services.draft_context_service")
    return getattr(pkg, "get_redis_client", _default_get_redis)()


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
    has_product = len(items) > 0
    slots = {
        "phone": bool(ctx.get("phone")),
        "address": bool(addr) and "chưa rõ" not in addr.lower(),
        "product": has_product,
        "size": has_product and all(bool(it.get("size")) for it in items),
    }
    return {**slots, "completed": sum(1 for v in slots.values() if v), "total": 4}


def attach_meta(ctx: Dict[str, Any]) -> Dict[str, Any]:
    ctx["slots"] = compute_slot_status(ctx)
    ctx["total_amount"] = sum(float(it.get("unit_price", 0)) * int(it.get("quantity", 1)) for it in ctx.get("items", []))
    ctx["updated_at"] = datetime.now(timezone.utc).isoformat()
    return ctx


def load_draft_context(channel: str, sender_id: str) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Đọc phiên nháp từ Redis; trả về (ctx, redis_ok) để fallback êm nếu Redis lỗi."""
    try:
        raw = _get_redis().get(draft_ctx_key(channel, sender_id))
        return (json.loads(raw), True) if raw else (None, True)
    except Exception as e:
        print(f"[!] Redis load draft_ctx lỗi ({e}) -> fallback PostgreSQL messages.")
        return None, False


def save_draft_context(channel: str, sender_id: str, ctx: Dict[str, Any]) -> bool:
    try:
        attach_meta(ctx)
        _get_redis().setex(draft_ctx_key(channel, sender_id), DRAFT_CTX_TTL, json.dumps(ctx, ensure_ascii=False))
        return True
    except Exception as e:
        print(f"[!] Redis save draft_ctx lỗi ({e}), tiếp tục không chặn Worker.")
        return False


def clear_draft_context(channel: str, sender_id: str) -> bool:
    try:
        _get_redis().delete(draft_ctx_key(channel, sender_id))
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
        ctx["items"].append({
            "base_code": sku.rsplit("-", 1)[0] if "-" in sku else sku,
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
