from app.workers.handlers.facebook_handler import process_social_chat_message


def handle_zalo_message(data: dict):
    """Handler tiêu thụ sự kiện tin nhắn Zalo từ RabbitMQ"""
    process_social_chat_message(data, default_channel="zalo")
