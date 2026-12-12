import time

from fastapi import APIRouter, Depends, HTTPException, status

from app.core.config import settings
from app.core.rabbitmq_client import publish_order_event
from app.core.security import make_webhook_signature_verifier, mask_phones_in_text
from app.schemas.vietship import VietShipStatusCallbackPayload, VietShipStatusWebhookResponse
from app.services.bronze_service import save_to_bronze

router = APIRouter(prefix="/vietship", tags=["VietShip Status Callback"])
verify_vietship_signature = make_webhook_signature_verifier("VIETSHIP_WEBHOOK_SECRET", "VietShip")


@router.post(
    "/status",
    response_model=VietShipStatusWebhookResponse,
    summary="Tiếp nhận callback cập nhật trạng thái vận chuyển từ VietShip",
    dependencies=[Depends(verify_vietship_signature)],
)
def receive_vietship_status_webhook(payload: VietShipStatusCallbackPayload):
    """Nhận callback VietShip (HMAC-SHA256) -> lưu Bronze idempotent (tracking_code:status) -> đẩy RabbitMQ."""
    start_time = time.time()
    source_order_id = f"{payload.tracking_code}:{payload.status}"
    raw_dict = payload.model_dump(mode="json")

    try:
        raw_order_id = save_to_bronze(
            source_channel="vietship",
            source_order_id=source_order_id,
            raw_payload=raw_dict,
        )
    except Exception as exc:
        print(f"[-] [VIETSHIP CALLBACK LOI BRONZE]: {mask_phones_in_text(str(exc))}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Lỗi lưu trữ tầng Bronze cho callback VietShip.",
        )

    if raw_order_id is None:
        duration_ms = round((time.time() - start_time) * 1000, 2)
        return VietShipStatusWebhookResponse(
            status="DUPLICATE_SKIPPED",
            source_order_id=source_order_id,
            tracking_code=payload.tracking_code,
            vietship_status=payload.status,
            raw_order_id=None,
            routing_key=settings.ROUTING_KEY_VIETSHIP_STATUS,
            duration_ms=duration_ms,
            message=f"Callback VietShip {source_order_id} đã được xử lý trước đó (Idempotent skip).",
        )

    event_payload = {
        **raw_dict,
        "raw_order_id": raw_order_id,
        "source_channel": "vietship_status",
        "source_order_id": source_order_id,
        "ingested_at": time.time(),
    }

    try:
        publish_order_event(
            routing_key=settings.ROUTING_KEY_VIETSHIP_STATUS,
            message_dict=event_payload,
        )
    except Exception as exc:
        print(f"[-] [VIETSHIP CALLBACK LOI RABBITMQ]: {mask_phones_in_text(str(exc))}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Callback đã lưu Bronze nhưng tạm thời chưa đẩy được vào RabbitMQ.",
        )

    duration_ms = round((time.time() - start_time) * 1000, 2)
    print(
        f"[VIETSHIP CALLBACK] OK ({duration_ms}ms) | {payload.tracking_code} -> {payload.status} | "
        f"Bronze #{raw_order_id}"
    )

    return VietShipStatusWebhookResponse(
        status="ACCEPTED",
        source_order_id=source_order_id,
        tracking_code=payload.tracking_code,
        vietship_status=payload.status,
        raw_order_id=raw_order_id,
        routing_key=settings.ROUTING_KEY_VIETSHIP_STATUS,
        duration_ms=duration_ms,
        message=f"Đã tiếp nhận callback VietShip {payload.tracking_code} -> {payload.status}.",
    )
