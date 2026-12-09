from typing import Optional, Dict, Any, List
from pydantic import BaseModel, Field


class ZaloWebhookPayload(BaseModel):
    """
    Schema tiếp nhận sự kiện tin nhắn Zalo (Giai đoạn 3 - Task Zalo-2).
    Hỗ trợ đồng thời:
      1. Cấu trúc chuẩn hóa từ dịch vụ `zalo-bridge` (zca-js).
      2. Cấu trúc Webhook của Zalo Official Account (Zalo OA: sender.id, message.text, message.msg_id).
    """
    event_name: Optional[str] = Field(default="user_send_text", description="Tên sự kiện Zalo")
    message_id: Optional[str] = Field(default=None, description="Mã định danh tin nhắn Zalo (msgId)")
    sender_id: Optional[str] = Field(default=None, description="Zalo UID của khách hàng")
    sender_name: Optional[str] = Field(default=None, description="Tên hiển thị Zalo của khách hàng")
    sender_avatar: Optional[str] = Field(default=None, description="Ảnh đại diện Zalo của khách hàng")
    text: Optional[str] = Field(default=None, description="Nội dung tin nhắn văn bản")
    is_self: Optional[bool] = Field(default=False, description="True nếu là tin nhắn do chính Shop gửi đi")
    timestamp: Optional[int] = Field(default=None, description="Thời gian phát sinh tin nhắn")

    # Hỗ trợ thêm cấu trúc lồng của Zalo OA chính thức (nếu gửi từ Zalo OA Webhook Simulator)
    sender: Optional[Dict[str, Any]] = Field(default=None, description="Object sender của Zalo OA ({'id': '...'})")
    message: Optional[Dict[str, Any]] = Field(default=None, description="Object message của Zalo OA ({'msg_id': '...', 'text': '...'})")


class ZaloWebhookResponse(BaseModel):
    status: str = Field(default="EVENT_RECEIVED", description="Trạng thái phản hồi Webhook Zalo")
    processed_messages: int = Field(default=0, description="Số tin nhắn Zalo đã đưa vào hàng đợi")
    raw_order_ids: List[int] = Field(default_factory=list, description="Danh sách Bronze ID đã tạo")

