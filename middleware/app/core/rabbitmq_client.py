import json
import threading
import pika
from app.core.config import settings

# Persistent RabbitMQ publisher connection & channel
_publisher_conn: pika.BlockingConnection | None = None
_publisher_ch = None
_publisher_lock = threading.Lock()


def get_rabbitmq_connection():
    creds = pika.PlainCredentials(settings.RABBITMQ_USER, settings.RABBITMQ_PASSWORD)
    params = pika.ConnectionParameters(
        host=settings.RABBITMQ_HOST,
        port=settings.RABBITMQ_PORT,
        credentials=creds,
        heartbeat=600
    )
    return pika.BlockingConnection(params)


def get_publisher_channel():
    """Lấy Channel gửi tin nhắn đang mở sẵn (Persistent Channel)."""
    global _publisher_conn, _publisher_ch
    if _publisher_conn is None or _publisher_conn.is_closed:
        _publisher_conn = get_rabbitmq_connection()
        _publisher_ch = _publisher_conn.channel()
    elif _publisher_ch is None or _publisher_ch.is_closed:
        _publisher_ch = _publisher_conn.channel()
    return _publisher_ch


def init_rabbitmq_topology():
    """Khởi tạo kiến trúc hàng đợi RabbitMQ chuẩn Event-Driven"""
    conn = get_rabbitmq_connection()
    ch = conn.channel()

    # Xây trạm lỗi Dead Letter Exchange (DLX) & Dead Letter Queue (DLQ)
    ch.exchange_declare(
        exchange=settings.DLX_EXCHANGE_NAME,
        exchange_type="topic",
        durable=True
    )
    ch.queue_declare(
        queue=settings.DLQ_QUEUE_NAME,
        durable=True
    )
    ch.queue_bind(
        queue=settings.DLQ_QUEUE_NAME,
        exchange=settings.DLX_EXCHANGE_NAME,
        routing_key="order.#"
    )
    ch.queue_bind(
        queue=settings.DLQ_QUEUE_NAME,
        exchange=settings.DLX_EXCHANGE_NAME,
        routing_key="notify.#"
    )

    # Xây trạm phân loại hàng chính
    ch.exchange_declare(
        exchange=settings.EXCHANGE_NAME,
        exchange_type="topic",
        durable=True
    )

    # Tạo queue chính bền vững gắn Dead Letter Exchange
    queue_args = {
        "x-dead-letter-exchange": settings.DLX_EXCHANGE_NAME
    }
    for q_name, r_key in (
        (settings.QUEUE_NAME, "order.#"),
        (settings.NOTIFY_QUEUE_NAME, "notify.#"),
    ):
        try:
            ch.queue_declare(queue=q_name, durable=True, arguments=queue_args)
        except pika.exceptions.ChannelClosedByBroker as err:
            if err.reply_code == 406:
                ch = conn.channel()
                ch.queue_delete(queue=q_name, if_empty=True)
                ch.queue_declare(queue=q_name, durable=True, arguments=queue_args)
            else:
                raise
        ch.queue_bind(queue=q_name, exchange=settings.EXCHANGE_NAME, routing_key=r_key)

    conn.close()

    # Mở sẵn kết nối Publisher dùng chung ngay sau khi khởi tạo Topology
    with _publisher_lock:
        get_publisher_channel()


def publish_order_event(routing_key: str, message_dict: dict) -> bool:
    """Publish thông điệp vào RabbitMQ Exchange qua kết nối đang mở sẵn."""
    global _publisher_conn, _publisher_ch
    body = json.dumps(message_dict, ensure_ascii=False).encode("utf-8")
    properties = pika.BasicProperties(
        delivery_mode=pika.DeliveryMode.Persistent,
        content_type="application/json"
    )

    with _publisher_lock:
        try:
            ch = get_publisher_channel()
            ch.basic_publish(
                exchange=settings.EXCHANGE_NAME,
                routing_key=routing_key,
                body=body,
                properties=properties
            )
        except Exception:
            _publisher_conn = None
            _publisher_ch = None
            ch = get_publisher_channel()
            ch.basic_publish(
                exchange=settings.EXCHANGE_NAME,
                routing_key=routing_key,
                body=body,
                properties=properties
            )

    return True


def publish_notification_event(message_dict: dict) -> bool:
    """Đẩy sự kiện báo vận đơn vào hàng đợi notifications.outbound.queue (FIFO)."""
    return publish_order_event(settings.NOTIFY_ROUTING_KEY, message_dict)


def replay_dlq_messages() -> dict:
    """Tiện ích Phục hồi hàng loạt (Batch Replay)"""
    conn = get_rabbitmq_connection()
    ch = conn.channel()

    replayed_count = 0
    replayed_ids = []

    while True:
        method_frame, header_frame, body = ch.basic_get(
            queue=settings.DLQ_QUEUE_NAME,
            auto_ack=False
        )
        if not method_frame:
            break

        # Lấy lại routing_key gốc từ lịch sử x-death của RabbitMQ (nếu có)
        routing_key = None
        if header_frame and header_frame.headers and "x-death" in header_frame.headers:
            x_death = header_frame.headers["x-death"]
            if isinstance(x_death, list) and len(x_death) > 0:
                routing_keys = x_death[0].get("routing-keys", [])
                if routing_keys:
                    routing_key = routing_keys[0]
        if not routing_key:
            try:
                probe = json.loads(body.decode("utf-8"))
                routing_key = settings.NOTIFY_ROUTING_KEY if probe.get("tracking_code") and not probe.get("raw_order_id") else "order.replay"
            except Exception:
                routing_key = "order.replay"

        # Bắn lại gói tin về Main Exchange
        properties = pika.BasicProperties(
            delivery_mode=pika.DeliveryMode.Persistent,
            content_type="application/json"
        )
        ch.basic_publish(
            exchange=settings.EXCHANGE_NAME,
            routing_key=routing_key,
            body=body,
            properties=properties
        )
        # Xóa khỏi DLQ sau khi đẩy lại queue chính
        ch.basic_ack(delivery_tag=method_frame.delivery_tag)
        replayed_count += 1

        try:
            payload = json.loads(body.decode("utf-8"))
            replayed_ids.append(payload.get("source_order_id", payload.get("raw_order_id")))
        except Exception:
            pass

    conn.close()
    return {
        "replayed_count": replayed_count,
        "replayed_items": replayed_ids
    }
