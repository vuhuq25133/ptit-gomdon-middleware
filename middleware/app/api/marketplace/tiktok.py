from fastapi import APIRouter, Depends

from app.api.marketplace.common import ingest_marketplace_webhook
from app.core.config import settings
from app.core.rabbitmq_client import publish_order_event
from app.core.security import make_webhook_signature_verifier
from app.schemas.tiktok import (
    TIKTOK_PROCESSABLE_STATUSES,
    TikTokReadyOrder,
    TikTokWebhookResponse,
)
from app.services.bronze_service import save_to_bronze

router = APIRouter(prefix="/tiktok", tags=["5. TikTok Shop"])
verify_tiktok_signature = make_webhook_signature_verifier("TIKTOK_WEBHOOK_SECRET", "TikTok")


@router.post(
    "/webhook",
    response_model=TikTokWebhookResponse,
    summary="Tiếp nhận đơn hàng từ TikTok Shop Partner API",
    dependencies=[Depends(verify_tiktok_signature)],
)
def receive_tiktok_webhook(payload: TikTokReadyOrder):
    return ingest_marketplace_webhook(
        payload=payload,
        channel="tiktok",
        channel_label="TikTok",
        processable_statuses=TIKTOK_PROCESSABLE_STATUSES,
        routing_key=settings.ROUTING_KEY_TIKTOK,
        response_cls=TikTokWebhookResponse,
        save_bronze_fn=save_to_bronze,
        publish_fn=publish_order_event,
    )
