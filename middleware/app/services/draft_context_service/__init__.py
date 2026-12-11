# Package quản lý phiên nháp tư vấn Redis (tách riêng storage và 4 luật merger)
from app.core.redis_client import get_redis_client
from app.services.draft_context_service.merger import (
    materialize_items_for_silver,
    merge_delta_into_context,
)
from app.services.draft_context_service.storage import (
    DRAFT_CTX_TTL,
    FALLBACK_SKU,
    attach_meta,
    clear_draft_context,
    compute_slot_status,
    draft_ctx_key,
    empty_context,
    load_draft_context,
    resolve_draft_conflict,
    save_draft_context,
    seed_context_from_silver_draft,
)

__all__ = [
    "get_redis_client",
    "DRAFT_CTX_TTL",
    "FALLBACK_SKU",
    "draft_ctx_key",
    "empty_context",
    "compute_slot_status",
    "attach_meta",
    "load_draft_context",
    "save_draft_context",
    "clear_draft_context",
    "resolve_draft_conflict",
    "seed_context_from_silver_draft",
    "merge_delta_into_context",
    "materialize_items_for_silver",
]
