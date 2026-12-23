from fastapi import APIRouter, Depends

from app.api.marketplace.common import ingest_marketplace_webhook
from app.core.config import settings
from app.core.rabbitmq_client import publish_order_event
from app.core.security import make_webhook_signature_verifier
from app.schemas.shopee import (
    SHOPEE_PROCESSABLE_STATUSES,
    ShopeeReadyOrder,
    ShopeeWebhookResponse,
)
from app.services.bronze_service import save_to_bronze

router = APIRouter(prefix="/shopee", tags=["4. Shopee"])
verify_shopee_signature = make_webhook_signature_verifier("SHOPEE_WEBHOOK_SECRET", "Shopee")


@router.post(
    "/webhook",
    response_model=ShopeeWebhookResponse,
    summary="Tiếp nhận đơn hàng từ Shopee Open API",
    dependencies=[Depends(verify_shopee_signature)],
)
def receive_shopee_webhook(payload: ShopeeReadyOrder):
    return ingest_marketplace_webhook(
        payload=payload,
        channel="shopee",
        channel_label="Shopee",
        processable_statuses=SHOPEE_PROCESSABLE_STATUSES,
        routing_key=settings.ROUTING_KEY_SHOPEE,
        response_cls=ShopeeWebhookResponse,
        save_bronze_fn=save_to_bronze,
        publish_fn=publish_order_event,
    )
