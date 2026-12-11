import os
import sys
from pathlib import Path
from dotenv import load_dotenv

# Đảm bảo UTF-8
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

# Nạp file .env từ thư mục middleware
env_path = Path(__file__).resolve().parent.parent.parent / ".env"
load_dotenv(dotenv_path=env_path)

class Settings:
    APP_NAME: str = os.getenv("APP_NAME", "Gom Đơn Đa Nền Tảng")
    APP_PORT: int = int(os.getenv("APP_PORT", "8000"))
    DEBUG: bool = os.getenv("DEBUG", "True").lower() == "true"

    # PostgreSQL
    POSTGRES_HOST: str = os.getenv("POSTGRES_HOST", "127.0.0.1")
    POSTGRES_PORT: int = int(os.getenv("POSTGRES_PORT", "5432"))
    POSTGRES_USER: str = os.getenv("POSTGRES_USER", "postgres")
    POSTGRES_PASSWORD: str = os.getenv("POSTGRES_PASSWORD", "StrongPassword@2026")
    POSTGRES_DB: str = os.getenv("POSTGRES_DB", "gomdon_lakehouse")

    # Redis
    REDIS_HOST: str = os.getenv("REDIS_HOST", "127.0.0.1")
    REDIS_PORT: int = int(os.getenv("REDIS_PORT", "6379"))
    REDIS_PASSWORD: str = os.getenv("REDIS_PASSWORD", "RedisPass@2026")

    # RabbitMQ
    RABBITMQ_HOST: str = os.getenv("RABBITMQ_HOST", "127.0.0.1")
    RABBITMQ_PORT: int = int(os.getenv("RABBITMQ_PORT", "5672"))
    RABBITMQ_USER: str = os.getenv("RABBITMQ_USER", "admin")
    RABBITMQ_PASSWORD: str = os.getenv("RABBITMQ_PASSWORD", "RabbitAdmin@2026")

    # RabbitMQ Topology (Inbound, Outbound Notify FIFO & Dead Letter Queue)
    EXCHANGE_NAME: str = "orders.exchange"
    QUEUE_NAME: str = "orders.inbound.queue"
    NOTIFY_QUEUE_NAME: str = "notifications.outbound.queue"
    NOTIFY_ROUTING_KEY: str = "notify.outbound"
    DLX_EXCHANGE_NAME: str = "orders.dlx"
    DLQ_QUEUE_NAME: str = "orders.dlq.queue"

    # Routing key cho 5 kênh thu thập đơn hàng
    ROUTING_KEY_LANDING: str = "order.landing"

    # Nguồn 2: Kênh Facebook Fanpage (Messenger Webhook)
    ROUTING_KEY_FACEBOOK_MESSAGE: str = "order.facebook.message"
    FB_VERIFY_TOKEN: str = os.getenv("META_VERIFY_TOKEN", os.getenv("FB_VERIFY_TOKEN", "ptit_webhook_secret_token_2026"))
    FB_PAGE_ACCESS_TOKEN: str = os.getenv("FB_PAGE_ACCESS_TOKEN", "")

    # Nguồn 3: Kênh Zalo OA / Bridge
    ROUTING_KEY_ZALO: str = "order.zalo.message"
    ZALO_OA_SECRET_KEY: str = os.getenv("ZALO_OA_SECRET_KEY", "zalo_oa_mock_secret_2026")
    ZALO_BRIDGE_URL: str = os.getenv("ZALO_BRIDGE_URL", "http://127.0.0.1:5000/zalo/send")

    # Nguồn 4 & 5: Sàn Shopee & TikTok Shop
    ROUTING_KEY_SHOPEE: str = "order.shopee"
    ROUTING_KEY_TIKTOK: str = "order.tiktok"

    # Đối tác kho vận VietShip
    VIETSHIP_API_URL: str = os.getenv("VIETSHIP_API_URL", "http://127.0.0.1:8001/api/v1/orders")
    VIETSHIP_BATCH_API_URL: str = os.getenv(
        "VIETSHIP_BATCH_API_URL",
        os.getenv("VIETSHIP_API_URL", "http://127.0.0.1:8001/api/v1/orders").rstrip("/") + "/batch",
    )

    # Cấu hình Gom đợt Cut-off (mặc định chỉ gom 2 kênh MXH; 3 kênh chuẩn tự đẩy thẳng)
    BATCH_CHANNELS: tuple[str, ...] = tuple(
        ch.strip().lower()
        for ch in os.getenv("BATCH_CHANNELS", "facebook,zalo").split(",")
        if ch.strip()
    )
    BATCH_CUTOFF_TIMES: tuple[str, ...] = tuple(
        t.strip()
        for t in os.getenv("BATCH_CUTOFF_TIMES", "11:30,16:30,21:00").split(",")
        if t.strip()
    )
    BATCH_DEMO_INTERVAL_SECONDS: int = int(os.getenv("BATCH_DEMO_INTERVAL_SECONDS", "0"))
    BATCH_TIMEZONE: str = os.getenv("BATCH_TIMEZONE", "Asia/Ho_Chi_Minh")
    NOTIFY_PACING_SECONDS: float = float(os.getenv("NOTIFY_PACING_SECONDS", "0.25"))

settings = Settings()
