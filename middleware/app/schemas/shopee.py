from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.services.silver_service import validate_marketplace_phone

Sku = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
Money = Annotated[float, Field(ge=0, le=9_999_999_999.99, allow_inf_nan=False)]

SHOPEE_PROCESSABLE_STATUSES = frozenset({"READY_TO_SHIP", "PROCESSED"})


class ShopeeOrderNotification(BaseModel):
    shop_id: int = Field(gt=0, le=9_223_372_036_854_775_807)
    order_sn: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    order_status: str = Field(min_length=1, max_length=32)

    @property
    def source_order_id(self) -> str:
        return f"{self.shop_id}:{self.order_sn}"


class ShopeeBuyer(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
    phone: str

    @model_validator(mode="after")
    def validate_phone(self):
        self.phone = validate_marketplace_phone(self.phone)
        return self


class ShopeeAddress(BaseModel):
    name: str | None = Field(default=None, max_length=150)
    phone: str | None = Field(default=None, max_length=32)
    full_address: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    city: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class ShopeeOrderItem(BaseModel):
    item_name: str | None = Field(default=None, max_length=255)
    item_sku: Sku = ""
    model_sku: Sku = ""
    model_quantity_purchased: int = Field(gt=0, le=2_147_483_647)
    model_discounted_price: Money

    @property
    def source_sku(self) -> str:
        return self.model_sku or self.item_sku

    @model_validator(mode="after")
    def validate_sku(self):
        if not self.source_sku:
            raise ValueError("Dòng sản phẩm thiếu SKU Shopee")
        return self


class ShopeeReadyOrder(ShopeeOrderNotification):
    buyer_user: ShopeeBuyer | None = None
    recipient_address: ShopeeAddress
    item_list: list[ShopeeOrderItem] = Field(min_length=1)
    total_amount: Money = 0.0
    note: str | None = None
    message_to_seller: str | None = None
    buyer_user_id: str | int | None = None

    @model_validator(mode="after")
    def resolve_buyer_and_limits(self):
        # Hỗ trợ cả JSON có buyer_user lẫn chuẩn Shopee v2 đặt name/phone trong recipient_address
        if self.buyer_user is None:
            if not self.recipient_address.name or not self.recipient_address.phone:
                raise ValueError("Thiếu thông tin người mua (buyer_user hoặc recipient_address.name/phone)")
            self.buyer_user = ShopeeBuyer(
                name=self.recipient_address.name,
                phone=self.recipient_address.phone,
            )
        if len(self.source_order_id) > 100:
            raise ValueError("source_order_id vượt quá giới hạn 100 ký tự")
        if self.buyer_user_id is not None and len(str(self.buyer_user_id).strip()) > 100:
            raise ValueError("buyer_user_id vượt quá giới hạn 100 ký tự")
        return self

    @property
    def order_note(self) -> str:
        return self.note or self.message_to_seller or "Đơn đồng bộ từ SHOPEE"


class ShopeeWebhookResponse(BaseModel):
    status: str
    source_channel: str = "shopee"
    source_order_id: str
    raw_order_id: int | None = None
    routing_key: str
    duration_ms: float
    message: str
