import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Optional
from psycopg2 import pool
from psycopg2.extras import RealDictCursor
from app.core.config import settings
from app.core.catalog import PRODUCT_CATALOG

# Hồ chứa kết nối dùng chung (Thread-safe Connection Pool)
_db_pool: pool.ThreadedConnectionPool | None = None
_pool_lock = threading.Lock()
# Cursor của transaction nguyên tử đang mở trên luồng/context hiện tại (cho phép lồng get_db())
_active_tx_cur: ContextVar[Any] = ContextVar("active_tx_cur", default=None)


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
def db_transaction(advisory_lock_key: Optional[str] = None):
    """Mở 1 transaction nguyên tử kèm khóa pg_advisory_xact_lock tùy chọn; mọi get_db() bên trong dùng chung cursor."""
    existing = _active_tx_cur.get()
    if existing is not None:
        if advisory_lock_key:
            existing.execute("SELECT pg_advisory_xact_lock(hashtext(%s));", (advisory_lock_key,))
        yield existing
        return

    db_pool = get_db_pool()
    conn = db_pool.getconn()
    if conn.closed != 0:
        db_pool.putconn(conn, close=True)
        conn = db_pool.getconn()

    conn.autocommit = False
    cur = None
    token = None
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        if advisory_lock_key:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s));", (advisory_lock_key,))
        token = _active_tx_cur.set(cur)
        yield cur
        conn.commit()
    except Exception:
        if conn.closed == 0:
            conn.rollback()
        raise
    finally:
        if token is not None:
            _active_tx_cur.reset(token)
        if cur is not None and not cur.closed:
            cur.close()
        db_pool.putconn(conn, close=(conn.closed != 0))


@contextmanager
def get_db():
    """Mượn 1 kết nối từ Pool (hoặc tái sử dụng cursor của db_transaction đang mở trên cùng luồng)."""
    existing = _active_tx_cur.get()
    if existing is not None:
        yield existing
        return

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
        # Trả kết nối về pool để tái sử dụng
        db_pool.putconn(conn, close=(conn.closed != 0))


def check_db_health() -> tuple[bool, float, Optional[str]]:
    """Kiểm tra kết nối PostgreSQL thật bằng truy vấn SELECT 1 và trả về (ok, latency_ms, error)."""
    start = time.perf_counter()
    try:
        with get_db() as cur:
            cur.execute("SELECT 1 AS ok;")
            row = cur.fetchone()
            ok = bool(row and row.get("ok") == 1)
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return ok, latency_ms, None if ok else "SELECT 1 returned unexpected result"
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return False, latency_ms, str(exc)


def ensure_schema_and_catalog():
    """Tự động bổ sung cột external_message_id vào bảng `messages` có sẵn"""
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

        # Tầng Gold: Tạo / cập nhật 3 SQL Views thống kê (không đẻ thêm bảng)
        cur.execute(
            """
            CREATE OR REPLACE VIEW v_orders_by_channel AS
            SELECT
                source_channel,
                COUNT(*)::INT AS total_orders,
                COUNT(*) FILTER (WHERE status = 'draft')::INT AS draft_orders,
                COUNT(*) FILTER (WHERE status IN ('processing', 'dispatching'))::INT AS processing_orders,
                COUNT(*) FILTER (WHERE status IN ('pushed_to_vietship', 'packed', 'shipping', 'delivered'))::INT AS pushed_orders,
                COUNT(*) FILTER (WHERE status IN ('cancelled', 'returned'))::INT AS cancelled_orders,
                COALESCE(SUM(total_amount) FILTER (WHERE status NOT IN ('cancelled', 'returned')), 0)::NUMERIC(14, 2) AS gross_revenue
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
               AND o.status NOT IN ('cancelled', 'returned')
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
