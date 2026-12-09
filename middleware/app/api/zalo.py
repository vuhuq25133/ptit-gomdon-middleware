"""
Zalo Webhook Ingestion Router (Giai đoạn 3 - Task Zalo-2)
=========================================================
Tiếp nhận tin nhắn thời gian thực từ `zalo-bridge` (zca-js) hoặc Zalo OA Webhook:
- POST /inbound/zalo/webhook:
  1. Chặn tin nhắn tự gửi (is_self / Self-Echo Loop).
  2. Lưu nguyên bản vào Tầng Bronze (`raw_orders`) kèm khóa chống trùng `ZL_{msg_id}`.
  3. Đẩy sự kiện vào RabbitMQ (`orders.exchange`, routing key `order.zalo.message`).
  4. Phản hồi 200 OK trong <15ms.
"""
import time
from fastapi import APIRouter, HTTPException, status

from app.core.config import settings
from app.core.rabbitmq_client import publish_order_event
from app.services.bronze_service import save_to_bronze
from app.schemas.zalo import ZaloWebhookPayload, ZaloWebhookResponse

router = APIRouter(prefix="/zalo", tags=["Zalo Webhook (zca-js / Zalo OA)"])


@router.post(
    "/webhook",
    response_model=ZaloWebhookResponse,
    summary="Tiếp nhận tin nhắn Zalo thời gian thực (Task Zalo-2)"
)
def receive_zalo_webhook(payload: ZaloWebhookPayload):
    start_time = time.time()

    # 1. Chặn tin nhắn do chính Shop gửi đi (Chống Self-Echo Loop ở cả Bridge lẫn Gateway)
    if payload.is_self or (payload.event_name and "oa_send" in payload.event_name):
        return ZaloWebhookResponse(status="IGNORED_SELF_ECHO", processed_messages=0, raw_order_ids=[])

    # 2. Chuẩn hóa trường dữ liệu từ cả 2 định dạng (zalo-bridge phẳng & Zalo OA lồng)
    sender_id = payload.sender_id or (payload.sender or {}).get("id")
    msg_id = payload.message_id or (payload.message or {}).get("msg_id")
    message_text = payload.text or (payload.message or {}).get("text")

    if not sender_id or not message_text or not str(message_text).strip():
        return ZaloWebhookResponse(status="IGNORED_EMPTY", processed_messages=0, raw_order_ids=[])

    sender_id = str(sender_id).strip()
    message_text = str(message_text).strip()
    msg_id = str(msg_id or f"{int(time.time() * 1000)}").strip()
    source_order_id = msg_id if msg_id.startswith("ZL_") else f"ZL_{msg_id}"
    sender_name = payload.sender_name or f"Khách Zalo ({sender_id[-4:]})"

    # 3. Lưu nguyên bản vào Tầng Bronze kèm khóa chống trùng (Idempotent)
    try:
        raw_order_id = save_to_bronze(
            source_channel="zalo",
            source_order_id=source_order_id,
            raw_payload=payload.model_dump()
        )
    except Exception as e:
        print(f"[-] [ZALO INGESTION LỖI BRONZE]: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi lưu trữ kho Bronze Zalo: {str(e)}"
        )

    if raw_order_id is None:
        print(f"[⚡ IDEMPOTENT SKIP] Tin nhắn Zalo {source_order_id} đã được xử lý trước đó, bỏ qua!")
        return ZaloWebhookResponse(status="EVENT_RECEIVED", processed_messages=0, raw_order_ids=[])

    # 4. Đóng gói và bắn sự kiện vào RabbitMQ (Routing key: order.zalo.message)
    message_payload = {
        "raw_order_id": raw_order_id,
        "source_channel": "zalo",
        "source_order_id": source_order_id,
        "sender_id": sender_id,
        "sender_name": sender_name,
        "sender_avatar": payload.sender_avatar,
        "message_id": msg_id,
        "text": message_text,
        "timestamp": payload.timestamp or int(time.time() * 1000),
        "ingested_at": time.time()
    }

    try:
        publish_order_event(
            routing_key=settings.ROUTING_KEY_ZALO,
            message_dict=message_payload
        )
    except Exception as e:
        print(f"[-] [ZALO INGESTION LỖI RABBITMQ]: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi đẩy vào hàng đợi RabbitMQ: {str(e)}"
        )

    duration_ms = round((time.time() - start_time) * 1000, 2)
    print("\n" + "=" * 70)
    print(f"[ZALO INGESTION] TIẾP NHẬN TIN NHẮN ZALO THÀNH CÔNG ({duration_ms} ms)")
    print(f"   * Khách hàng Zalo: {sender_name} (UID: {sender_id})")
    print(f"   * Message ID:      {source_order_id}")
    print(f"   * Bronze Record:   ID #{raw_order_id} (Bảng raw_orders)")
    print(f"   * Nội dung chat:   {message_text}")
    print(f"   * RabbitMQ Queue:  orders.inbound.queue (Routing key: {settings.ROUTING_KEY_ZALO})")
    print("=" * 70 + "\n")

    return ZaloWebhookResponse(
        status="EVENT_RECEIVED",
        processed_messages=1,
        raw_order_ids=[raw_order_id]
    )

