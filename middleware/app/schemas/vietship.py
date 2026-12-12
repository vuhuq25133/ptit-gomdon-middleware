from typing import Optional

from pydantic import BaseModel, Field, field_validator

VIETSHIP_CALLBACK_STATUSES = frozenset({"packed", "shipping", "delivered", "returned"})


class VietShipStatusCallbackPayload(BaseModel):
    """Payload callback trạng thái vận đơn gửi ngược từ VietShip về Middleware."""

    tracking_code: str = Field(..., min_length=3, max_length=64, description="Mã vận đơn VietShip (VNPOST_VS_...)")
    status: str = Field(..., description="Trạng thái mới: packed | shipping | delivered | returned")
    vietship_order_id: Optional[str] = Field(default=None, max_length=64, description="Mã đơn nội bộ phía VietShip (VS_...)")
    note: Optional[str] = Field(default=None, max_length=500, description="Ghi chú vận chuyển hoặc lý do hoàn hàng")
    event_time: Optional[str] = Field(default=None, max_length=64, description="Thời điểm phát sinh sự kiện (ISO-8601)")
    event_id: Optional[str] = Field(default=None, max_length=64, description="Mã sự kiện phía VietShip (nếu có)")

    @field_validator("tracking_code")
    @classmethod
    def normalize_tracking_code(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Thiếu mã vận đơn tracking_code")
        return cleaned

    @field_validator("status")
    @classmethod
    def validate_status(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in VIETSHIP_CALLBACK_STATUSES:
            allowed = ", ".join(sorted(VIETSHIP_CALLBACK_STATUSES))
            raise ValueError(f"Trạng thái VietShip '{value}' không hợp lệ (chỉ nhận: {allowed})")
        return normalized


class VietShipStatusWebhookResponse(BaseModel):
    """Phản hồi chuẩn sau khi tiếp nhận callback trạng thái từ VietShip."""

    status: str
    source_order_id: str
    tracking_code: str
    vietship_status: str
    raw_order_id: Optional[int] = None
    routing_key: str
    duration_ms: float
    message: str
