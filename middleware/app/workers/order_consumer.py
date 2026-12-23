import json
import sys
import threading
import time

# Đảm bảo UTF-8 trên Windows console
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

from app.core.config import settings
from app.core.rabbitmq_client import get_rabbitmq_connection, init_rabbitmq_topology
from app.services.bronze_service import update_bronze_status
from app.services.notification_service import send_tracking_notification
from app.workers.batch_scheduler import start_batch_scheduler_thread

# Import các handlers chuyên biệt theo từng kênh
from app.workers.handlers.landing_page_handler import handle_landing_page_order
from app.workers.handlers.facebook_handler import handle_facebook_message
from app.workers.handlers.zalo_handler import handle_zalo_message
from app.workers.handlers.shopee_handler import handle_shopee_order
from app.workers.handlers.tiktok_handler import handle_tiktok_order
from app.workers.handlers.vietship_status_handler import handle_vietship_status_callback

# Bản đồ đăng ký các bộ xử lý theo kênh bán (Registry Pattern)
CHANNEL_HANDLERS = {
    "landing_page": handle_landing_page_order,
    "facebook": handle_facebook_message,
    "zalo": handle_zalo_message,
    "shopee": handle_shopee_order,
    "tiktok": handle_tiktok_order,
    "vietship_status": handle_vietship_status_callback,
}

# Retry Exponential Backoff: 1s -> 2s -> 4s
RETRY_DELAYS = [1, 2, 4]


def _sleep_preserving_heartbeat(ch, seconds: float):
    """Nếu dùng time.sleep(), luồng bị "đơ" không gửi được tín hiệu heartbeat báo còn sống về RabbitMQ"""
    if hasattr(ch, "connection") and ch.connection and hasattr(ch.connection, "sleep"):
        try:
            ch.connection.sleep(seconds)
            return
        except Exception:
            pass
    time.sleep(seconds)


def process_order_message(ch, method, properties, body):
    """Callback xử lý message từ RabbitMQ và phân phối tới Handler tương ứng."""
    raw_order_id = None
    source_order_id = None
    try:
        data = json.loads(body.decode("utf-8"))
        raw_order_id = data.get("raw_order_id")
        source_order_id = data.get("source_order_id")
        source_channel = data.get("source_channel", "landing_page")
        # điều phối theo kênh
        handler = CHANNEL_HANDLERS.get(source_channel)
        if handler:
            max_attempts = len(RETRY_DELAYS) + 1
            for attempt in range(1, max_attempts + 1):
                try:
                    handler(data)
                    if attempt > 1:
                        print(f"[+] [RETRY THANH CONG] Don {source_order_id} da xu ly thanh cong o lan thu {attempt}!")
                    break
                except Exception as handler_err:
                    if attempt <= len(RETRY_DELAYS):
                        delay = RETRY_DELAYS[attempt - 1]
                        print(
                            f"[!] [RETRY {attempt}/{len(RETRY_DELAYS)}] Loi xu ly don {source_order_id}: {handler_err}. "
                            f"Tu dong thu lai sau {delay}s (Exponential Backoff)..."
                        )
                        _sleep_preserving_heartbeat(ch, delay)
                    else:
                        # Hết số lần retry -> đẩy lỗi sang DLQ
                        raise handler_err
        else:
            # Kênh chưa hỗ trợ -> ném lỗi đẩy vào DLQ
            raise ValueError(f"Kênh chưa được hỗ trợ trong CHANNEL_HANDLERS: {source_channel}")

        # ACK message khi xử lý thành công
        ch.basic_ack(delivery_tag=method.delivery_tag)

    except Exception as e:
        print(f"[-] [WORKER LOI NGHIEM TRONG -> CHUYEN VAO DLQ ({settings.DLQ_QUEUE_NAME})]: {str(e)}")
        # Đánh dấu Bronze failed (bọc try-except tránh sập Worker)
        if raw_order_id:
            try:
                update_bronze_status(raw_order_id, "failed", error_message=str(e))
            except Exception as db_err:
                print(f"[!] [CANH BAO] Khong the cap nhat trang thai Bronze do DB dang mat ket noi: {db_err}")

        # NACK (requeue=False) để RabbitMQ chuyển vào DLQ
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)


def process_notification_message(ch, method, properties, body):
    """Tiêu thụ notifications.outbound.queue theo thứ tự FIFO + nhịp Pacing (Bulkhead)."""
    try:
        data = json.loads(body.decode("utf-8"))
        max_attempts = len(RETRY_DELAYS) + 1
        for attempt in range(1, max_attempts + 1):
            try:
                send_tracking_notification(data, raise_on_retryable=True)
                break
            except Exception as err:
                if attempt <= len(RETRY_DELAYS):
                    delay = RETRY_DELAYS[attempt - 1]
                    print(f"[!] [NOTIFY RETRY {attempt}/{len(RETRY_DELAYS)}] {err} -> thu lai sau {delay}s")
                    _sleep_preserving_heartbeat(ch, delay)
                else:
                    raise err

        ch.basic_ack(delivery_tag=method.delivery_tag)
        if settings.NOTIFY_PACING_SECONDS > 0:
            _sleep_preserving_heartbeat(ch, settings.NOTIFY_PACING_SECONDS)
    except Exception as exc:
        print(f"[-] [NOTIFY LOI -> DLQ ({settings.DLQ_QUEUE_NAME})]: {exc}")
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)


def _start_notify_consumer_thread(stop_event: threading.Event) -> threading.Thread:
    """Chạy luồng riêng tiêu thụ notifications.outbound.queue (FIFO) để không cản luồng inbound."""
    def _run():
        while not stop_event.is_set():
            conn = None
            try:
                conn = get_rabbitmq_connection()
                ch = conn.channel()
                ch.basic_qos(prefetch_count=1)
                ch.basic_consume(
                    queue=settings.NOTIFY_QUEUE_NAME,
                    on_message_callback=process_notification_message,
                    auto_ack=False,
                )
                print(f"[*] [NOTIFY WORKER] Lang nghe FIFO {settings.NOTIFY_QUEUE_NAME} (pacing={settings.NOTIFY_PACING_SECONDS}s)")
                ch.start_consuming()
            except Exception as exc:
                if not stop_event.is_set():
                    print(f"[!] [NOTIFY WORKER] Mat ket noi RabbitMQ ({exc}), thu lai sau 3s...")
                    stop_event.wait(3)
            finally:
                if conn and not conn.is_closed:
                    try:
                        conn.close()
                    except Exception:
                        pass

    t = threading.Thread(target=_run, name="notify-fifo-consumer", daemon=True)
    t.start()
    return t


def start_worker():
    """Khởi động tiến trình lắng nghe thông điệp từ RabbitMQ + lịch cắt đợt tự động."""
    print("=" * 70)
    print("🚀 [ASYNC WORKER] KHOI DONG TIEN TRINH TIEU THU THONG DIEP RABBITMQ...")
    print(f"   * Exchange: {settings.EXCHANGE_NAME}")
    print(f"   * Inbound:  {settings.QUEUE_NAME} ({', '.join(CHANNEL_HANDLERS.keys())})")
    print(f"   * Outbound: {settings.NOTIFY_QUEUE_NAME} (FIFO pacing={settings.NOTIFY_PACING_SECONDS}s)")
    print("=" * 70)

    init_rabbitmq_topology()

    stop_event = threading.Event()
    _start_notify_consumer_thread(stop_event)
    start_batch_scheduler_thread(stop_event)

    print("[*] Worker dang lang nghe don hang moi... (Bam Ctrl + C de thoat)\n")
    try:
        while not stop_event.is_set():
            conn = None
            ch = None
            try:
                conn = get_rabbitmq_connection()
                ch = conn.channel()
                ch.basic_qos(prefetch_count=1)
                ch.basic_consume(
                    queue=settings.QUEUE_NAME,
                    on_message_callback=process_order_message,
                    auto_ack=False,
                )
                ch.start_consuming()
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                if not stop_event.is_set():
                    print(f"[!] [INBOUND WORKER] Mat ket noi RabbitMQ ({exc}), tu ket noi lai sau 3s...")
                    stop_event.wait(3)
            finally:
                if conn and not conn.is_closed:
                    try:
                        conn.close()
                    except Exception:
                        pass
    except KeyboardInterrupt:
        print("\n[!] Nhan lenh dung Worker tu nguoi dung. Dang dong ket noi...")
        stop_event.set()
        print("[+] Worker da dung an toan!")


if __name__ == "__main__":
    start_worker()
