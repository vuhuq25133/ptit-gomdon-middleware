import time
from fastapi import APIRouter, Depends, HTTPException, status

from app.core.config import settings
from app.core.rabbitmq_client import publish_order_event
from app.core.security import make_webhook_signature_verifier
from app.services.bronze_service import save_to_bronze
from app.schemas.shopee import (
    SHOPEE_PROCESSABLE_STATUSES,
    ShopeeReadyOrder,
    ShopeeWebhookResponse,
)

router = APIRouter(prefix="/shopee", tags=["Shopee Open API"])
verify_shopee_signature = make_webhook_signature_verifier("SHOPEE_WEBHOOK_SECRET", "Shopee")


@router.post(
    "/webhook",
    response_model=ShopeeWebhookResponse,
    summary="Tiếp nhận đơn hàng từ Shopee Open API",
    dependencies=[Depends(verify_shopee_signature)],
)
def receive_shopee_webhook(payload: ShopeeReadyOrder):
    start_time = time.time()
    source_order_id = payload.source_order_id
    normalized_status = payload.order_status.strip().upper()

    # Lọc trạng thái sẵn sàng giao trước khi ghi Bronze để tránh khóa trùng đơn UNPAID
    if normalized_status not in SHOPEE_PROCESSABLE_STATUSES:
        duration_ms = round((time.time() - start_time) * 1000, 2)
        return ShopeeWebhookResponse(
            status="IGNORED_STATUS",
            source_order_id=source_order_id,
            raw_order_id=None,
            routing_key=settings.ROUTING_KEY_SHOPEE,
            duration_ms=duration_ms,
            message=f"Bỏ qua đơn Shopee {source_order_id} vì trạng thái '{normalized_status}' chưa sẵn sàng giao.",
        )

    raw_dict = payload.model_dump(mode="json")

    try:
        raw_order_id = save_to_bronze(
            source_channel="shopee",
            source_order_id=source_order_id,
            raw_payload=raw_dict,
        )
    except Exception as e:
        print(f"[-] [SHOPEE INGESTION LOI BRONZE]: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Lỗi lưu trữ tầng Bronze Shopee.",
        )

    if raw_order_id is None:
        duration_ms = round((time.time() - start_time) * 1000, 2)
        return ShopeeWebhookResponse(
            status="DUPLICATE_SKIPPED",
            source_order_id=source_order_id,
            raw_order_id=None,
            routing_key=settings.ROUTING_KEY_SHOPEE,
            duration_ms=duration_ms,
            message=f"Đơn Shopee {source_order_id} đã được tiếp nhận trước đó (Idempotent skip).",
        )

    event_payload = {
        **raw_dict,
        "raw_order_id": raw_order_id,
        "source_channel": "shopee",
        "source_order_id": source_order_id,
        "ingested_at": time.time(),
    }

    try:
        publish_order_event(
            routing_key=settings.ROUTING_KEY_SHOPEE,
            message_dict=event_payload,
        )
    except Exception as e:
        print(f"[-] [SHOPEE INGESTION LOI RABBITMQ]: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Đơn đã lưu Bronze nhưng tạm thời chưa đẩy được vào hàng đợi RabbitMQ.",
        )

    duration_ms = round((time.time() - start_time) * 1000, 2)
    print(f"[SHOPEE INGESTION] OK {source_order_id} ({normalized_status}) | Bronze #{raw_order_id} | {duration_ms}ms")

    return ShopeeWebhookResponse(
        status="ACCEPTED",
        source_order_id=source_order_id,
        raw_order_id=raw_order_id,
        routing_key=settings.ROUTING_KEY_SHOPEE,
        duration_ms=duration_ms,
        message=f"Đã tiếp nhận đơn Shopee {source_order_id} và đưa vào hàng đợi xử lý.",
    )
