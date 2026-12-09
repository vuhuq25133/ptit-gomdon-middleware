"""
Zalo Message & Draft Order Handler (Giai đoạn 3 - Task Zalo-2)
==============================================================
Xử lý tin nhắn Zalo từ RabbitMQ bằng cách tái sử dụng hàm lõi
`process_social_chat_message(data, default_channel="zalo")`:
1. Bóc tách SĐT, địa chỉ, sản phẩm qua `chat_extractor.py`.
2. Khử trùng khách hàng xuyên kênh theo SĐT (`customers`) & liên kết định danh Zalo UID vào `customer_identities`.
3. Hỗ trợ hội thoại nhiều tin nhắn (Multi-turn) & sinh/cập nhật ĐƠN NHÁP (`status = 'draft'`).
"""
from app.workers.handlers.facebook_handler import process_social_chat_message


def handle_zalo_message(data: dict):
    """Handler tiêu thụ sự kiện tin nhắn Zalo từ RabbitMQ"""
    process_social_chat_message(data, default_channel="zalo")

