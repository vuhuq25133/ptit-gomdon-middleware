# Package chuẩn hóa tầng Silver (tách riêng phone_sku, customers, conversations, orders)
from app.core.database import get_db
from app.services.silver_service.conversations import (
    get_or_create_conversation,
    get_recent_customer_messages,
    save_chat_message,
)
from app.services.silver_service.customers import (
    get_customer_by_id,
    get_customer_id_by_identity,
    get_last_closed_order_time,
    get_or_create_customer,
    link_customer_identity,
)
from app.services.silver_service.orders import (
    _prepare_order_item,
    _recalculate_order_total,
    create_silver_order,
    get_existing_draft_order,
    get_order_items,
    update_silver_draft_order,
)
from app.services.silver_service.phone_sku import (
    normalize_or_isolate_phone,
    resolve_standard_sku,
    validate_marketplace_phone,
)

__all__ = [
    "get_db",
    "normalize_or_isolate_phone",
    "validate_marketplace_phone",
    "resolve_standard_sku",
    "get_or_create_customer",
    "link_customer_identity",
    "get_customer_id_by_identity",
    "get_customer_by_id",
    "get_last_closed_order_time",
    "get_or_create_conversation",
    "save_chat_message",
    "get_recent_customer_messages",
    "_prepare_order_item",
    "_recalculate_order_total",
    "create_silver_order",
    "get_existing_draft_order",
    "get_order_items",
    "update_silver_draft_order",
]
