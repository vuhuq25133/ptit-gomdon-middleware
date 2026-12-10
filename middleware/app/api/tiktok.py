import time
from fastapi import APIRouter, HTTPException, status

from app.core.config import settings
from app.core.rabbitmq_client import publish_order_event
from app.services.bronze_service import save_to_bronze
from app.schemas.tiktok import TikTokReadyOrder, TikTokWebhookResponse

router = APIRouter(prefix="/tiktok", tags=["TikTok Shop Partner API"])


@router.post(
    "/webhook",
    response_model=TikTokWebhookResponse,
    summary="Tiếp nhận đơn hàng từ TikTok Shop Partner API",
)
def receive_tiktok_webhook(payload: TikTokReadyOrder):
    start_time = time.time()
    source_order_id = payload.source_order_id
    raw_dict = payload.model_dump(mode="json")

    # 1. Lưu nguyên bản vào Tầng Bronze (raw_orders) kèm khóa chống trùng
    try:
        raw_order_id = save_to_bronze(
            source_channel="tiktok",
            source_order_id=source_order_id,
            raw_payload=raw_dict,
        )
    except Exception as e:
        print(f"[-] [TIKTOK INGESTION LỖI BRONZE]: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi lưu trữ kho Bronze TikTok: {str(e)}",
        )

    if raw_order_id is None:
        duration_ms = round((time.time() - start_time) * 1000, 2)
        print(f"[⚡ IDEMPOTENT SKIP] Đơn TikTok {source_order_id} đã tồn tại, bỏ qua!")
        return TikTokWebhookResponse(
            status="DUPLICATE_SKIPPED",
            source_order_id=source_order_id,
            raw_order_id=None,
            routing_key=settings.ROUTING_KEY_TIKTOK,
            duration_ms=duration_ms,
            message=f"Đơn TikTok {source_order_id} đã được tiếp nhận trước đó (Idempotent skip).",
        )

    # 2. Đẩy sự kiện vào RabbitMQ (order.tiktok)
    event_payload = {
        **raw_dict,
        "raw_order_id": raw_order_id,
        "source_channel": "tiktok",
        "source_order_id": source_order_id,
        "ingested_at": time.time(),
    }

    try:
        publish_order_event(
            routing_key=settings.ROUTING_KEY_TIKTOK,
            message_dict=event_payload,
        )
    except Exception as e:
        print(f"[-] [TIKTOK INGESTION LỖI RABBITMQ]: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi đẩy vào hàng đợi RabbitMQ (TikTok): {str(e)}",
        )

    duration_ms = round((time.time() - start_time) * 1000, 2)
    print("\n" + "=" * 70)
    print(f"[TIKTOK INGESTION] TIẾP NHẬN ĐƠN TIKTOK SHOP THÀNH CÔNG ({duration_ms} ms)")
    print(f"   * Mã đơn TikTok:   {source_order_id} (Status: {payload.order_status})")
    print(f"   * Khách hàng:      {payload.recipient_address.name} - {payload.recipient_address.phone_number}")
    print(f"   * Bronze Record:   ID #{raw_order_id} (Bảng raw_orders)")
    print(f"   * Số dòng hàng:    {len(payload.line_items)}")
    print(f"   * RabbitMQ Queue:  {settings.QUEUE_NAME} (Routing key: {settings.ROUTING_KEY_TIKTOK})")
    print("=" * 70 + "\n")

    return TikTokWebhookResponse(
        status="ACCEPTED",
        source_order_id=source_order_id,
        raw_order_id=raw_order_id,
        routing_key=settings.ROUTING_KEY_TIKTOK,
        duration_ms=duration_ms,
        message=f"Đã tiếp nhận đơn TikTok {source_order_id} và đưa vào hàng đợi xử lý.",
    )
