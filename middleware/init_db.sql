-- Bronze: raw inbound payloads (idempotent by source_channel + source_order_id)
CREATE TABLE IF NOT EXISTS raw_orders (
    id BIGSERIAL PRIMARY KEY,
    source_channel VARCHAR(50) NOT NULL,
    source_order_id VARCHAR(100),
    raw_payload JSONB NOT NULL,
    process_status VARCHAR(30) DEFAULT 'pending',
    error_message TEXT,
    ingested_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    CONSTRAINT uq_raw_orders_channel_source_id UNIQUE (source_channel, source_order_id)
);

CREATE INDEX IF NOT EXISTS idx_raw_orders_channel ON raw_orders(source_channel);
CREATE INDEX IF NOT EXISTS idx_raw_orders_status ON raw_orders(process_status);

-- Silver: deduplicated customers by phone
CREATE TABLE IF NOT EXISTS customers (
    id SERIAL PRIMARY KEY,
    phone VARCHAR(20) UNIQUE NOT NULL,
    full_name VARCHAR(150),
    shipping_address TEXT,
    shipping_city VARCHAR(100),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Cross-channel identity mapping (PSID / Zalo UID -> customer_id)
CREATE TABLE IF NOT EXISTS customer_identities (
    id SERIAL PRIMARY KEY,
    customer_id INT REFERENCES customers(id) ON DELETE CASCADE,
    channel VARCHAR(50) NOT NULL,
    identity_value VARCHAR(100) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    UNIQUE (channel, identity_value)
);

-- Silver: canonical orders
CREATE TABLE IF NOT EXISTS orders (
    id SERIAL PRIMARY KEY,
    order_code VARCHAR(50) UNIQUE NOT NULL,
    source_channel VARCHAR(50) NOT NULL,
    source_order_id VARCHAR(100),
    customer_id INT REFERENCES customers(id),
    shipping_name VARCHAR(150) NOT NULL,
    shipping_phone VARCHAR(20) NOT NULL,
    shipping_address TEXT NOT NULL,
    shipping_city VARCHAR(100) NOT NULL,
    subtotal_amount NUMERIC(12, 2),
    discount_amount NUMERIC(12, 2) NOT NULL DEFAULT 0,
    promotion_code VARCHAR(50),
    total_amount NUMERIC(12, 2) NOT NULL,
    status VARCHAR(30) DEFAULT 'draft',
    vietship_order_id VARCHAR(50),
    tracking_code VARCHAR(50),
    raw_order_id BIGINT REFERENCES raw_orders(id),
    note TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    CONSTRAINT uq_orders_channel_source_id UNIQUE (source_channel, source_order_id)
);
ALTER TABLE orders ADD COLUMN IF NOT EXISTS subtotal_amount NUMERIC(12, 2);
ALTER TABLE orders ADD COLUMN IF NOT EXISTS discount_amount NUMERIC(12, 2) NOT NULL DEFAULT 0;
ALTER TABLE orders ADD COLUMN IF NOT EXISTS promotion_code VARCHAR(50);

CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS idx_orders_customer_id ON orders(customer_id);

-- Order line items
CREATE TABLE IF NOT EXISTS order_items (
    id SERIAL PRIMARY KEY,
    order_id INT REFERENCES orders(id) ON DELETE CASCADE,
    sku VARCHAR(50) NOT NULL,
    product_name VARCHAR(255),
    quantity INT NOT NULL CHECK (quantity > 0),
    price NUMERIC(12, 2) NOT NULL
);

-- Unified inbox conversations & messages
CREATE TABLE IF NOT EXISTS conversations (
    id SERIAL PRIMARY KEY,
    channel VARCHAR(50) NOT NULL,
    channel_conversation_id VARCHAR(100) NOT NULL,
    customer_id INT REFERENCES customers(id),
    sender_name VARCHAR(255),
    sender_avatar TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS sender_name VARCHAR(255);
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS sender_avatar TEXT;

CREATE TABLE IF NOT EXISTS messages (
    id SERIAL PRIMARY KEY,
    conversation_id INT REFERENCES conversations(id) ON DELETE CASCADE,
    sender_type VARCHAR(20) NOT NULL,
    content TEXT,
    has_extracted_order BOOLEAN DEFAULT FALSE,
    external_message_id VARCHAR(100),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    CONSTRAINT uq_messages_conv_ext_id UNIQUE (conversation_id, external_message_id)
);
ALTER TABLE messages ADD COLUMN IF NOT EXISTS external_message_id VARCHAR(100);

-- SKU mappings, channel configs & sync audit logs
CREATE TABLE IF NOT EXISTS sku_mappings (
    id SERIAL PRIMARY KEY,
    source_channel VARCHAR(50) NOT NULL,
    source_sku VARCHAR(100) NOT NULL,
    standard_sku VARCHAR(100) NOT NULL,
    UNIQUE (source_channel, source_sku)
);

CREATE TABLE IF NOT EXISTS channel_configs (
    id SERIAL PRIMARY KEY,
    channel VARCHAR(50) UNIQUE NOT NULL,
    app_id VARCHAR(100),
    app_secret VARCHAR(255),
    access_token TEXT,
    webhook_verify_token VARCHAR(100),
    is_active BOOLEAN DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS sync_audit_logs (
    id SERIAL PRIMARY KEY,
    order_id INT REFERENCES orders(id),
    action VARCHAR(50) NOT NULL,
    request_payload JSONB,
    response_payload JSONB,
    http_status INT,
    status VARCHAR(30) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Silver: real DB inventory, stock ledger, 5-channel warehouse fulfillments & promotions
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
CREATE INDEX IF NOT EXISTS idx_stock_movements_sku ON stock_movements(sku);
CREATE INDEX IF NOT EXISTS idx_stock_movements_created ON stock_movements(created_at DESC);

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
CREATE INDEX IF NOT EXISTS idx_warehouse_fulfillments_status ON warehouse_fulfillments(status);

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

-- Gold Views (no extra tables)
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
