import threading
from contextlib import contextmanager
from psycopg2 import pool
from psycopg2.extras import RealDictCursor
from app.core.config import settings
from app.core.catalog import PRODUCT_CATALOG

# Hồ chứa kết nối dùng chung (Thread-safe Connection Pool)
_db_pool: pool.ThreadedConnectionPool | None = None
_pool_lock = threading.Lock()


def get_db_pool() -> pool.ThreadedConnectionPool:
    """Khởi tạo và trả về ThreadedConnectionPool (Singleton) giữ sẵn 2-20 kết nối TCP tới PostgreSQL"""
    global _db_pool
    if _db_pool is None:
        with _pool_lock:
            if _db_pool is None:
                _db_pool = pool.ThreadedConnectionPool(
                    minconn=2,
                    maxconn=20,
                    host=settings.POSTGRES_HOST,
                    port=settings.POSTGRES_PORT,
                    dbname=settings.POSTGRES_DB,
                    user=settings.POSTGRES_USER,
                    password=settings.POSTGRES_PASSWORD,
                )
    return _db_pool


@contextmanager
def get_db():
    """
    Mượn 1 kết nối đang mở sẵn từ Connection Pool (tốn ~0ms thay vì mở TCP mới),
    thực thi truy vấn và trả kết nối về lại Pool khi hoàn tất.
    """
    db_pool = get_db_pool()
    conn = db_pool.getconn()
    # Nếu kết nối trong pool bị đứt bất thường thì hủy và lấy kết nối mới
    if conn.closed != 0:
        db_pool.putconn(conn, close=True)
        conn = db_pool.getconn()

    conn.autocommit = False
    cur = None
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        yield cur
        conn.commit()
    except Exception:
        if conn.closed == 0:
            conn.rollback()
        raise
    finally:
        if cur is not None and not cur.closed:
            cur.close()
        # Trả kết nối về lại hồ chứa (Pool) để tái sử dụng, tuyệt đối không đóng TCP!
        db_pool.putconn(conn, close=(conn.closed != 0))


def ensure_schema_and_catalog():
    """
    Tự động bổ sung cột external_message_id vào bảng `messages` có sẵn
    và nạp danh mục SKU Alan Walker Store vào bảng `sku_mappings` có sẵn
    (cho cả 5 kênh: landing_page, facebook, zalo, shopee, tiktok).
    KHÔNG đẻ thêm bất kỳ bảng mới nào ngoài thiết kế gốc trong init_db.sql.
    """
    all_channels = ("landing_page", "facebook", "zalo", "shopee", "tiktok")
    upsert_sql = """
        INSERT INTO sku_mappings (source_channel, source_sku, standard_sku)
        VALUES (%s, %s, %s)
        ON CONFLICT (source_channel, source_sku)
        DO UPDATE SET standard_sku = EXCLUDED.standard_sku;
    """

    with get_db() as cur:
        cur.execute("ALTER TABLE messages ADD COLUMN IF NOT EXISTS external_message_id VARCHAR(100);")
        cur.execute(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_messages_conv_ext_id') THEN
                    ALTER TABLE messages ADD CONSTRAINT uq_messages_conv_ext_id UNIQUE (conversation_id, external_message_id);
                END IF;
            END $$;
            """
        )

        cur.execute(
            """
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM information_schema.columns
                    WHERE table_name = 'orders' AND column_name = 'shoptrack_order_id'
                ) AND NOT EXISTS (
                    SELECT 1 FROM information_schema.columns
                    WHERE table_name = 'orders' AND column_name = 'vietship_order_id'
                ) THEN
                    ALTER TABLE orders RENAME COLUMN shoptrack_order_id TO vietship_order_id;
                END IF;
            END $$;
            """
        )
        cur.execute("UPDATE orders SET status = 'pushed_to_vietship' WHERE status = 'pushed_to_shoptrack';")
        cur.execute("UPDATE sync_audit_logs SET action = 'push_to_vietship' WHERE action = 'push_to_shoptrack';")

        cur.execute("DELETE FROM sku_mappings WHERE standard_sku LIKE 'POLO-%' OR standard_sku LIKE 'JEAN-%';")

        for sku in PRODUCT_CATALOG.keys():
            sku_u = sku.replace("-", "_")
            mappings = [(ch, sku, sku) for ch in all_channels]
            mappings.extend(("shopee", alias, sku) for alias in (f"SP-{sku}", f"SP_{sku_u}", f"SHOPEE_{sku_u}"))
            mappings.extend(("tiktok", alias, sku) for alias in (f"TT-{sku}", f"TT_{sku_u}", f"TIKTOK_{sku_u}"))

            for channel, source_sku, standard_sku in mappings:
                cur.execute(upsert_sql, (channel, source_sku, standard_sku))

        # Tầng Gold (Task C.2): Tạo / cập nhật 3 SQL Views thống kê (không đẻ thêm bảng)
        cur.execute(
            """
            CREATE OR REPLACE VIEW v_orders_by_channel AS
            SELECT
                source_channel,
                COUNT(*)::INT AS total_orders,
                COUNT(*) FILTER (WHERE status = 'draft')::INT AS draft_orders,
                COUNT(*) FILTER (WHERE status = 'processing')::INT AS processing_orders,
                COUNT(*) FILTER (WHERE status = 'pushed_to_vietship')::INT AS pushed_orders,
                COUNT(*) FILTER (WHERE status = 'cancelled')::INT AS cancelled_orders,
                COALESCE(SUM(total_amount) FILTER (WHERE status != 'cancelled'), 0)::NUMERIC(14, 2) AS gross_revenue
            FROM orders
            GROUP BY source_channel
            ORDER BY total_orders DESC;
            """
        )
        cur.execute(
            """
            CREATE OR REPLACE VIEW v_chat_conversion_rate AS
            SELECT
                c.channel,
                COUNT(DISTINCT c.id)::INT AS total_conversations,
                COUNT(DISTINCT CASE WHEN o.id IS NOT NULL THEN c.id END)::INT AS converted_conversations,
                COUNT(DISTINCT o.id)::INT AS total_orders_from_chat,
                ROUND(
                    100.0 * COUNT(DISTINCT CASE WHEN o.id IS NOT NULL THEN c.id END)
                    / NULLIF(COUNT(DISTINCT c.id), 0),
                    2
                ) AS conversion_rate_pct
            FROM conversations c
            LEFT JOIN orders o
                ON o.customer_id = c.customer_id
               AND o.source_channel = c.channel
               AND o.status != 'cancelled'
            GROUP BY c.channel
            ORDER BY c.channel;
            """
        )
        cur.execute(
            """
            CREATE OR REPLACE VIEW v_sync_audit_summary AS
            SELECT
                action,
                COUNT(*)::INT AS total_attempts,
                COUNT(*) FILTER (WHERE status = 'success')::INT AS success_count,
                COUNT(*) FILTER (WHERE status != 'success')::INT AS failed_count,
                ROUND(
                    100.0 * COUNT(*) FILTER (WHERE status = 'success')
                    / NULLIF(COUNT(*), 0),
                    2
                ) AS success_rate_pct,
                MAX(created_at) AS last_sync_at
            FROM sync_audit_logs
            GROUP BY action;
            """
        )
