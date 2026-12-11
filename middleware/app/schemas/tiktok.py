from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.services.silver_service import validate_marketplace_phone

Sku = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
Money = Annotated[float, Field(ge=0, le=9_999_999_999.99, allow_inf_nan=False)]

TIKTOK_PROCESSABLE_STATUSES = frozenset({"AWAITING_SHIPMENT", "AWAITING_COLLECTION"})


class TikTokOrderNotification(BaseModel):
    shop_id: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=35, pattern=r"^[A-Za-z0-9_-]+$"),
    ]
    order_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    order_status: str = Field(min_length=1, max_length=32)

    @property
    def source_order_id(self) -> str:
        return f"{self.shop_id}:{self.order_id}"


class TikTokRecipientAddress(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
    phone_number: str
    full_address: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    region: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]

    @model_validator(mode="after")
    def validate_phone(self):
        self.phone_number = validate_marketplace_phone(self.phone_number)
        return self


class TikTokLineItem(BaseModel):
    product_name: str | None = Field(default=None, max_length=255)
    seller_sku: Sku = ""
    sku_id: Sku = ""
    quantity: int = Field(gt=0, le=2_147_483_647)
    sale_price: Money

    @property
    def source_sku(self) -> str:
        return self.seller_sku or self.sku_id

    @model_validator(mode="after")
    def validate_sku(self):
        if not self.source_sku:
            raise ValueError("Dòng sản phẩm thiếu SKU TikTok Shop")
        return self


class TikTokPayment(BaseModel):
    total_amount: Money


class TikTokReadyOrder(TikTokOrderNotification):
    recipient_address: TikTokRecipientAddress
    line_items: list[TikTokLineItem] = Field(min_length=1)
    payment: TikTokPayment | None = None
    total_amount: Money = 0.0
    buyer_user_id: str | int | None = None
    buyer_message: str | None = None
    note: str | None = None

    @model_validator(mode="after")
    def validate_db_limits(self):
        if len(self.source_order_id) > 100:
            raise ValueError("source_order_id vượt quá giới hạn 100 ký tự")
        if self.buyer_user_id is not None and len(str(self.buyer_user_id).strip()) > 100:
            raise ValueError("buyer_user_id vượt quá giới hạn 100 ký tự")
        return self

    @property
    def resolved_total_amount(self) -> float:
        if self.payment is not None and self.payment.total_amount > 0:
            return float(self.payment.total_amount)
        return float(self.total_amount)

    @property
    def order_note(self) -> str:
        return self.note or self.buyer_message or "Đơn đồng bộ từ TIKTOK"


class TikTokWebhookResponse(BaseModel):
    status: str
    source_channel: str = "tiktok"
    source_order_id: str
    raw_order_id: int | None = None
    routing_key: str
    duration_ms: float
    message: str
