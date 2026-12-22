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
    """Tự động đồng bộ schema Lakehouse (Bronze - Silver - 4 Gold Views), danh mục 290 SKU, kho DB và khuyến mãi."""
    all_channels = ("landing_page", "facebook", "zalo", "shopee", "tiktok")
    upsert_sql = """
        INSERT INTO sku_mappings (source_channel, source_sku, standard_sku)
        VALUES (%s, %s, %s)
        ON CONFLICT (source_channel, source_sku)
        DO UPDATE SET standard_sku = EXCLUDED.standard_sku;
    """
    seed_inv_sql = """
        INSERT INTO inventory_items (
            sku, base_code, product_name, category, size,
            unit_price, base_stock, low_stock_threshold, image_url, description
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (sku) DO UPDATE SET
            base_code = EXCLUDED.base_code,
            product_name = EXCLUDED.product_name,
            category = EXCLUDED.category,
            size = EXCLUDED.size,
            image_url = EXCLUDED.image_url,
            description = EXCLUDED.description;
    """
    default_promos = [
        (
            "AUTO_BULK_2",
            "Mua từ 2 sản phẩm giảm 10%",
            "Tự động giảm 10% (tối đa 150.000đ) khi đặt từ 2 sản phẩm trở lên.",
            "bulk_tier",
            10.0,
            0.0,
            2,
            150000.0,
            None,
            True,
        ),
        (
            "AUTO_BULK_4",
            "Mua từ 4 sản phẩm giảm 18%",
            "Tự động giảm 18% (tối đa 400.000đ) khi đặt từ 4 sản phẩm trở lên.",
            "bulk_tier",
            18.0,
            0.0,
            4,
            400000.0,
            None,
            True,
        ),
        (
            "AW50K",
            "Giảm ngay 50.000đ",
            "Giảm trực tiếp 50.000đ cho đơn hàng từ 400.000đ trở lên.",
            "fixed",
            50000.0,
            400000.0,
            1,
            50000.0,
            100,
            False,
        ),
        (
            "PTIT15",
            "Ưu đãi PTIT giảm 15%",
            "Giảm 15% (tối đa 200.000đ) cho đơn hàng từ 300.000đ trở lên.",
            "percent",
            15.0,
            300000.0,
            1,
            200000.0,
            200,
            False,
        ),
    ]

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

        # Cột khuyến mãi trên orders (tương thích ngược)
        cur.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS subtotal_amount NUMERIC(12, 2);")
        cur.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS discount_amount NUMERIC(12, 2) NOT NULL DEFAULT 0;")
        cur.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS promotion_code VARCHAR(50);")

        # 4 bảng mở rộng khép kín vòng đời (Kho thực, Sổ cái tồn, Phiếu đóng gói 5 kênh, Khuyến mãi)
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory_items (
                sku VARCHAR(50) PRIMARY KEY,
                base_code VARCHAR(50) NOT NULL,
                product_name VARCHAR(255) NOT NULL,
                category VARCHAR(50) NOT NULL,
                size VARCHAR(10) NOT NULL,
                unit_price NUMERIC(12, 2) NOT NULL,
                base_stock INT NOT NULL DEFAULT 20 CHECK (base_stock >= 0),
                low_stock_threshold INT NOT NULL DEFAULT 5,
                image_url TEXT,
                description TEXT,
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS stock_movements (
                id SERIAL PRIMARY KEY,
                sku VARCHAR(50) NOT NULL REFERENCES inventory_items(sku),
                movement_type VARCHAR(30) NOT NULL,
                quantity_delta INT NOT NULL,
                balance_after INT,
                reference_order_code VARCHAR(50),
                note TEXT,
                actor VARCHAR(80) DEFAULT 'system',
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_stock_movements_sku ON stock_movements(sku);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_stock_movements_created ON stock_movements(created_at DESC);")

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS warehouse_fulfillments (
                id SERIAL PRIMARY KEY,
                order_id INT UNIQUE NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
                status VARCHAR(30) NOT NULL DEFAULT 'pending_pick',
                warehouse_code VARCHAR(30) NOT NULL DEFAULT 'WH-HN-01',
                packer_name VARCHAR(100),
                package_weight_gram INT DEFAULT 500,
                note TEXT,
                packed_at TIMESTAMP WITH TIME ZONE,
                handed_over_at TIMESTAMP WITH TIME ZONE,
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_warehouse_fulfillments_status ON warehouse_fulfillments(status);")

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS promotions (
                id SERIAL PRIMARY KEY,
                code VARCHAR(50) UNIQUE NOT NULL,
                name VARCHAR(150) NOT NULL,
                description TEXT,
                promo_type VARCHAR(20) NOT NULL,
                discount_value NUMERIC(12, 2) NOT NULL,
                min_order_amount NUMERIC(12, 2) NOT NULL DEFAULT 0,
                min_total_qty INT NOT NULL DEFAULT 1,
                max_discount NUMERIC(12, 2),
                usage_limit INT,
                used_count INT NOT NULL DEFAULT 0,
                is_auto BOOLEAN NOT NULL DEFAULT FALSE,
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                starts_at TIMESTAMP WITH TIME ZONE,
                ends_at TIMESTAMP WITH TIME ZONE,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
                updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            );
            """
        )

        # Seed 290 SKU vào sku_mappings & inventory_items (không ghi đè base_stock & unit_price hiện có)
        for sku, meta in PRODUCT_CATALOG.items():
            sku_u = sku.replace("-", "_")
            mappings = [(ch, sku, sku) for ch in all_channels]
            mappings.extend(("shopee", alias, sku) for alias in (f"SP-{sku}", f"SP_{sku_u}", f"SHOPEE_{sku_u}"))
            mappings.extend(("tiktok", alias, sku) for alias in (f"TT-{sku}", f"TT_{sku_u}", f"TIKTOK_{sku_u}"))

            for channel, source_sku, standard_sku in mappings:
                cur.execute(upsert_sql, (channel, source_sku, standard_sku))

            cur.execute(
                seed_inv_sql,
                (
                    sku,
                    meta.get("base_code", ""),
                    meta["name"],
                    meta.get("type", ""),
                    meta.get("size", ""),
                    float(meta["price"]),
                    int(meta.get("stock", 20)),
                    5,
                    meta.get("image_url", ""),
                    meta.get("description", ""),
                ),
            )

        # Seed 4 chương trình khuyến mãi mặc định
        for promo in default_promos:
            cur.execute(
                """
                INSERT INTO promotions (
                    code, name, description, promo_type, discount_value,
                    min_order_amount, min_total_qty, max_discount, usage_limit, is_auto, is_active
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE)
                ON CONFLICT (code) DO NOTHING;
                """,
                promo,
            )

        # Tự điền phiếu kho cho các đơn đã tồn tại chưa có bản ghi warehouse_fulfillments
        cur.execute(
            """
            INSERT INTO warehouse_fulfillments (order_id, status, packed_at, handed_over_at)
            SELECT
                o.id,
                CASE
                    WHEN o.status IN ('pushed_to_vietship', 'packed', 'shipping', 'delivered', 'returned') THEN 'handed_over'
                    ELSE 'pending_pick'
                END,
                CASE
                    WHEN o.status IN ('pushed_to_vietship', 'packed', 'shipping', 'delivered', 'returned') THEN o.updated_at
                    ELSE NULL
                END,
                CASE
                    WHEN o.status IN ('pushed_to_vietship', 'packed', 'shipping', 'delivered', 'returned') THEN o.updated_at
                    ELSE NULL
                END
            FROM orders o
            WHERE o.status NOT IN ('draft', 'cancelled')
            ON CONFLICT (order_id) DO NOTHING;
            """
        )

        # Tầng Gold: Tạo / cập nhật 4 SQL Views thống kê (thời gian thực & định kỳ)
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
        cur.execute("DROP VIEW IF EXISTS v_periodic_revenue_daily;")
        cur.execute("DROP VIEW IF EXISTS v_periodic_revenue;")
        cur.execute(
            """
            CREATE OR REPLACE VIEW v_periodic_revenue AS
            SELECT
                (created_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS report_date,
                DATE_TRUNC('week', created_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS report_week,
                TO_CHAR(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM') AS report_month,
                TO_CHAR(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-"Q"Q') AS report_quarter,
                source_channel,
                COUNT(*)::INT AS total_orders,
                COUNT(*) FILTER (WHERE status NOT IN ('cancelled', 'returned'))::INT AS valid_orders,
                COUNT(*) FILTER (WHERE status IN ('cancelled', 'returned'))::INT AS cancelled_orders,
                COALESCE(SUM(total_amount) FILTER (WHERE status NOT IN ('cancelled', 'returned')), 0)::NUMERIC(14, 2) AS net_revenue,
                COALESCE(SUM(discount_amount) FILTER (WHERE status NOT IN ('cancelled', 'returned')), 0)::NUMERIC(14, 2) AS total_discount
            FROM orders
            GROUP BY
                (created_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE,
                DATE_TRUNC('week', created_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE,
                TO_CHAR(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM'),
                TO_CHAR(created_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-"Q"Q'),
                source_channel
            ORDER BY report_date DESC, source_channel;
            """
        )
