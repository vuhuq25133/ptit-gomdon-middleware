import hmac
import time

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse

from app.core.config import settings
from app.core.rabbitmq_client import publish_order_event
from app.core.security import mask_phones_in_text, verify_facebook_signature
from app.services.bronze_service import save_to_bronze
from app.schemas.facebook import FacebookWebhookPayload, FacebookWebhookResponse

router = APIRouter(prefix="/facebook", tags=["Facebook Messenger Webhook"])


@router.get(
    "/webhook",
    response_class=PlainTextResponse,
    summary="Xác thực Webhook Meta (Hub Challenge)"
)
def verify_facebook_webhook(
    hub_mode: str = Query(..., alias="hub.mode", description="Chế độ đăng ký, mặc định là 'subscribe'"),
    hub_verify_token: str = Query(..., alias="hub.verify_token", description="Token bí mật cài đặt trên Meta App"),
    hub_challenge: str = Query(..., alias="hub.challenge", description="Mã thử thách từ Meta")
):
    """Xác thực Webhook Meta Graph API"""
    if (
        hub_mode == "subscribe"
        and settings.FB_VERIFY_TOKEN
        and hmac.compare_digest(hub_verify_token, settings.FB_VERIFY_TOKEN)
    ):
        print(f"[+] [FACEBOOK WEBHOOK] Xác thực Hub Challenge thành công (challenge={hub_challenge})")
        return hub_challenge

    print("[-] [FACEBOOK WEBHOOK] Xác thực thất bại: Verify token không khớp.")
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Verification token mismatch"
    )


@router.post(
    "/webhook",
    response_model=FacebookWebhookResponse,
    summary="Tiếp nhận tin nhắn Facebook Messenger",
    dependencies=[Depends(verify_facebook_signature)],
)
async def receive_facebook_webhook(payload: FacebookWebhookPayload):
    """Cổng tiếp nhận sự kiện Facebook Messenger"""
    start_time = time.time()
    processed_count = 0
    created_raw_order_ids = []

    for entry in payload.entry:
        page_id = entry.id
        events = (entry.messaging or []) + (entry.standby or [])

        for event in events:
            # Bỏ qua nếu là tin nhắn do chính Fanpage gửi đi (echo)
            if event.message and event.message.is_echo:
                continue

            # Bỏ qua nếu không có nội dung văn bản (chỉ xử lý tin nhắn text)
            if not event.message or not event.message.text:
                continue

            mid = event.message.mid
            sender_id = event.sender.id  # Facebook Page-Scoped ID (PSID)
            message_text = event.message.text.strip()
            source_order_id = f"FB_{mid}"

            # Lưu nguyên bản Tầng Bronze kèm khóa chống trùng (Idempotent) qua threadpool
            try:
                raw_order_id = await run_in_threadpool(
                    save_to_bronze,
                    source_channel="facebook",
                    source_order_id=source_order_id,
                    raw_payload=payload.model_dump(),
                )
            except Exception as e:
                print(f"[-] [FACEBOOK INGESTION LOI BRONZE]: {mask_phones_in_text(str(e))}")
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Lỗi lưu trữ tầng Bronze Facebook."
                )

            # Bỏ qua nếu webhook bị Meta gửi trùng
            if raw_order_id is None:
                print(f"[IDEMPOTENT SKIP] Tin nhắn Facebook {source_order_id} đã được xử lý trước đó.")
                continue

            created_raw_order_ids.append(raw_order_id)

            # Đẩy sự kiện vào RabbitMQ (order.facebook.message) qua threadpool
            message_payload = {
                "raw_order_id": raw_order_id,
                "source_channel": "facebook",
                "source_order_id": source_order_id,
                "sender_id": sender_id,
                "page_id": page_id,
                "message_id": mid,
                "text": message_text,
                "timestamp": event.timestamp,
                "ingested_at": time.time()
            }

            try:
                await run_in_threadpool(
                    publish_order_event,
                    routing_key=settings.ROUTING_KEY_FACEBOOK_MESSAGE,
                    message_dict=message_payload,
                )
                processed_count += 1
            except Exception as e:
                print(f"[-] [FACEBOOK INGESTION LOI RABBITMQ]: {mask_phones_in_text(str(e))}")
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Lỗi đẩy sự kiện Facebook vào hàng đợi RabbitMQ."
                )

            duration_ms = round((time.time() - start_time) * 1000, 2)
            print(
                f"[FACEBOOK INGESTION] OK ({duration_ms}ms) | Page {page_id} | PSID {sender_id} | "
                f"Bronze #{raw_order_id} | Chat: {mask_phones_in_text(message_text)}"
            )

    return FacebookWebhookResponse(
        status="EVENT_RECEIVED",
        processed_messages=processed_count,
        raw_order_ids=created_raw_order_ids
    )
