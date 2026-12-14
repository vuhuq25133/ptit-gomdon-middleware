from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from app.core.rabbitmq_client import replay_dlq_messages
from app.core.security import require_internal_api_key
from app.services.batch_dispatcher import (
    dispatch_pending_batch,
    express_push_order,
    get_pending_batch_summary,
)
from app.services.draft_context_service import (
    clear_draft_context,
    load_draft_context,
    resolve_draft_conflict,
)

router = APIRouter(dependencies=[Depends(require_internal_api_key)])


class BatchDispatchPayload(BaseModel):
    trigger: str = "manual"


class ResolveConflictPayload(BaseModel):
    channel: str
    sender_id: str
    field: str
    apply_value: bool = False


TAG_INTERNAL = "10. Nội bộ & Quản trị (Admin / Internal)"


@router.post(
    "/admin/dlq/replay",
    tags=[TAG_INTERNAL],
    summary="Phát lại toàn bộ bản tin lỗi trong Dead Letter Queue (X-Internal-API-Key)",
)
def admin_replay_dlq():
    """Phục hồi hàng loạt (Batch Replay) toàn bộ các đơn/tin nhắn đang nằm trong hàng đợi lỗi (DLQ)."""
    result = replay_dlq_messages()
    return {
        "status": "success",
        "message": f"Đã đẩy thành công {result['replayed_count']} gói tin từ DLQ về lại hàng đợi chính!",
        "data": result,
    }


@router.get(
    "/internal/batches/pending-summary",
    tags=[TAG_INTERNAL],
    summary="Thống kê đơn MXH chờ gom đợt & đếm ngược khung giờ Cut-off",
)
def internal_get_pending_batch_summary():
    """Thống kê đơn MXH chờ gom đợt, dự kiến gộp kiện cùng khách và đếm ngược Cut-off."""
    return get_pending_batch_summary()


@router.post(
    "/internal/batches/dispatch",
    tags=[TAG_INTERNAL],
    summary="Gom kiện xuyên kênh và đẩy toàn bộ đợt chờ sang VietShip",
)
def internal_dispatch_batch(payload: BatchDispatchPayload = BatchDispatchPayload()):
    """Gom các đơn processing cùng khách + địa chỉ và đẩy theo lô sang VietShip."""
    return dispatch_pending_batch(trigger=payload.trigger)


@router.post(
    "/internal/orders/{order_code}/express-push",
    tags=[TAG_INTERNAL],
    summary="Đẩy Hỏa tốc 1 đơn hàng sang VietShip ngoài khung giờ Cut-off",
)
def internal_express_push_order(order_code: str):
    """Đẩy Hỏa tốc 1 đơn ngoài khung giờ Cut-off (khóa SKIP LOCKED + báo vận đơn FIFO)."""
    return express_push_order(order_code)


@router.post(
    "/internal/orders/{order_code}/push-vietship",
    tags=[TAG_INTERNAL],
    include_in_schema=False,
)
def internal_push_order_to_vietship(order_code: str):
    """Alias tương thích cũ — trỏ về cùng cửa đẩy Hỏa tốc an toàn."""
    return express_push_order(order_code)


@router.get(
    "/internal/draft-context",
    tags=[TAG_INTERNAL],
    summary="Đọc ngữ cảnh phiên nháp Slot-Filling từ Redis",
)
def internal_get_draft_context(channel: str = Query(...), sender_id: str = Query(...)):
    """Đọc ngữ cảnh phiên nháp tư vấn từ Redis cho Cột 3 Web Hub."""
    ctx, ok = load_draft_context(channel, sender_id)
    return {"success": True, "redis_ok": ok, "data": ctx}


@router.delete(
    "/internal/draft-context",
    tags=[TAG_INTERNAL],
    summary="Xóa phiên nháp tư vấn trên Redis sau khi chốt/hủy đơn",
)
def internal_delete_draft_context(channel: str = Query(...), sender_id: str = Query(...)):
    """Xóa phiên nháp Redis sau khi nhân viên chốt hoặc hủy đơn."""
    cleared = clear_draft_context(channel, sender_id)
    return {"success": True, "cleared": cleared}


@router.post(
    "/internal/draft-context/resolve-conflict",
    tags=[TAG_INTERNAL],
    summary="Áp dụng hoặc bỏ qua cảnh báo xung đột SĐT/địa chỉ trên Redis",
)
def internal_resolve_draft_conflict(payload: ResolveConflictPayload):
    """Gỡ hoặc áp dụng một mục xung đột SĐT/địa chỉ trên Redis."""
    ctx = resolve_draft_conflict(payload.channel, payload.sender_id, payload.field, payload.apply_value)
    return {"success": True, "data": ctx}
