import re
from typing import Any, Dict, List, Optional

from app.services.chat_extractor.constants import (
    ADD_ITEM_PATTERNS,
    MODIFY_ITEM_PATTERNS,
    PROVINCES,
    is_cancel_or_negative_intent,
    is_pure_inquiry,
)
from app.services.chat_extractor.contact_parser import (
    extract_address,
    extract_city,
    extract_phone,
)
from app.services.chat_extractor.item_parser import (
    _extract_standalone_qty,
    _extract_standalone_size,
    extract_items,
)

__all__ = [
    "PROVINCES",
    "extract_phone",
    "extract_city",
    "extract_address",
    "is_cancel_or_negative_intent",
    "is_pure_inquiry",
    "extract_items",
    "extract_message_delta",
    "extract_order_from_text",
]


def _detect_delta_intent(
    text: str,
    phone: Optional[str],
    address: Optional[str],
    items: List[Dict[str, Any]],
    standalone_size: Optional[str],
    standalone_qty: Optional[int],
) -> str:
    if is_cancel_or_negative_intent(text):
        return "cancel"
    if is_pure_inquiry(text) and not phone and not address:
        return "inquiry"
    t = text.lower()
    if any(re.search(p, t) for p in MODIFY_ITEM_PATTERNS) and (items or standalone_size or standalone_qty):
        return "modify_item"
    if any(re.search(p, t) for p in ADD_ITEM_PATTERNS) and items:
        return "add_item"
    if items or standalone_size or standalone_qty:
        return "order"
    if phone or address:
        return "info_only"
    return "chat"


def extract_message_delta(text: str) -> Dict[str, Any]:
    """Bóc tách mảnh thông tin (Delta) từ 1 tin nhắn đơn lẻ cho Stateful Slot-Filling."""
    if not text or not text.strip():
        return {
            "intent": "empty", "phone": None, "shipping_address": None, "shipping_city": None,
            "items": [], "standalone_size": None, "standalone_qty": None, "has_signal": False,
        }
    if is_cancel_or_negative_intent(text):
        return {
            "intent": "cancel", "phone": None, "shipping_address": None, "shipping_city": None,
            "items": [], "standalone_size": None, "standalone_qty": None, "has_signal": True,
        }

    phone = extract_phone(text)
    address, city = extract_address(text, detected_phone=phone)
    items = extract_items(text, require_explicit_size=True)
    standalone_size = None if items else _extract_standalone_size(text, has_address=bool(address))
    standalone_qty = None if items else _extract_standalone_qty(text, bool(phone), bool(address))
    intent = _detect_delta_intent(text, phone, address, items, standalone_size, standalone_qty)

    return {
        "intent": intent,
        "phone": phone,
        "shipping_address": address,
        "shipping_city": city,
        "items": items,
        "standalone_size": standalone_size,
        "standalone_qty": standalone_qty,
        "has_signal": bool(phone or address or items or standalone_size or standalone_qty),
    }


def _empty_result(intent: str, note: str) -> Dict[str, Any]:
    return {
        "has_phone": False, "phone": None, "shipping_address": None, "shipping_city": None,
        "items": [], "total_amount": 0.0, "confidence_score": 0.0, "intent": intent, "note": note,
    }


def extract_order_from_text(text: str) -> Dict[str, Any]:
    """Hàm tổng hợp tương thích ngược (mặc định size L khi cần 1-shot)."""
    if not text:
        return _empty_result("empty", "Tin nhắn rỗng")
    if is_cancel_or_negative_intent(text):
        return _empty_result("cancel", "Khách báo hủy hoặc từ chối mua hàng")

    phone = extract_phone(text)
    address, city = extract_address(text, detected_phone=phone)
    items = extract_items(text, require_explicit_size=False)
    total_amount = sum(item["unit_price"] * item["quantity"] for item in items)
    confidence = (0.5 if phone else 0.0) + (0.3 if address else 0.0) + (0.2 if items else 0.0)
    return {
        "has_phone": bool(phone), "phone": phone, "shipping_address": address, "shipping_city": city,
        "items": items, "total_amount": total_amount, "confidence_score": round(confidence, 2),
        "intent": "order" if (phone or items) else "chat",
        "note": "Trích xuất tự động từ câu chat khách hàng",
    }
