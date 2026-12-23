import time
from typing import Any, Callable, Collection, TypeVar

from fastapi import HTTPException, status
from pydantic import BaseModel

TResp = TypeVar("TResp")


def ingest_marketplace_webhook(
    *,
    payload: BaseModel,
    channel: str,
    channel_label: str,
    processable_statuses: Collection[str],
    routing_key: str,
    response_cls: Callable[..., TResp],
    save_bronze_fn: Callable[..., int | None],
    publish_fn: Callable[..., Any],
) -> TResp:
    """Luồng tiếp nhận chung cho Webhook sàn TMĐT (Shopee / TikTok): lọc trạng thái -> Bronze -> RabbitMQ."""
    start_time = time.time()
    source_order_id = str(getattr(payload, "source_order_id"))
    normalized_status = str(getattr(payload, "order_status")).strip().upper()
    tag = channel.upper()

    # Lọc trạng thái sẵn sàng giao trước khi ghi Bronze để tránh khóa trùng đơn UNPAID
    if normalized_status not in processable_statuses:
        return response_cls(
            status="IGNORED_STATUS",
            source_order_id=source_order_id,
            raw_order_id=None,
            routing_key=routing_key,
            duration_ms=round((time.time() - start_time) * 1000, 2),
            message=f"Bỏ qua đơn {channel_label} {source_order_id} vì trạng thái '{normalized_status}' chưa sẵn sàng giao.",
        )

    raw_dict = payload.model_dump(mode="json")

    try:
        raw_order_id = save_bronze_fn(
            source_channel=channel,
            source_order_id=source_order_id,
            raw_payload=raw_dict,
        )
    except Exception as e:
        print(f"[-] [{tag} INGESTION LOI BRONZE]: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi lưu trữ tầng Bronze {channel_label}.",
        )

    if raw_order_id is None:
        return response_cls(
            status="DUPLICATE_SKIPPED",
            source_order_id=source_order_id,
            raw_order_id=None,
            routing_key=routing_key,
            duration_ms=round((time.time() - start_time) * 1000, 2),
            message=f"Đơn {channel_label} {source_order_id} đã được tiếp nhận trước đó (Idempotent skip).",
        )

    event_payload = {
        **raw_dict,
        "raw_order_id": raw_order_id,
        "source_channel": channel,
        "source_order_id": source_order_id,
        "ingested_at": time.time(),
    }

    try:
        publish_fn(routing_key=routing_key, message_dict=event_payload)
    except Exception as e:
        print(f"[-] [{tag} INGESTION LOI RABBITMQ]: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Đơn đã lưu Bronze nhưng tạm thời chưa đẩy được vào hàng đợi RabbitMQ.",
        )

    duration_ms = round((time.time() - start_time) * 1000, 2)
    print(f"[{tag} INGESTION] OK {source_order_id} ({normalized_status}) | Bronze #{raw_order_id} | {duration_ms}ms")

    return response_cls(
        status="ACCEPTED",
        source_order_id=source_order_id,
        raw_order_id=raw_order_id,
        routing_key=routing_key,
        duration_ms=duration_ms,
        message=f"Đã tiếp nhận đơn {channel_label} {source_order_id} và đưa vào hàng đợi xử lý.",
    )
