# Multi-channel Order Consolidation Middleware

Hệ thống trung gian gom đơn đa nền tảng hướng sự kiện (**Event-Driven Order Consolidation Middleware**) tích hợp đối tác vận chuyển **VietShip** — thuộc Đồ án Tốt nghiệp PTIT.

## Tổng quan

Hệ thống thu thập dữ liệu đơn hàng và hội thoại real-time từ nhiều kênh bán hàng (**Landing Page**, **Facebook Messenger**, **Zalo**, **Shopee**, **TikTok Shop**), chuẩn hóa dữ liệu qua kiến trúc **Medallion (Bronze -> Silver -> Gold Views)** trên PostgreSQL, tách biệt việc tiếp nhận Webhook (<100ms) với xử lý bất đồng bộ qua RabbitMQ, sau đó đồng bộ sang đối tác vận chuyển **VietShip** và phục vụ giao diện vận hành **GOMDON HUB** (`ptit-gomdon-web`).

### 4 nguyên tắc dữ liệu cốt lõi

1. **Một khách, một hồ sơ**: Khử trùng khách hàng xuyên kênh theo số điện thoại (`customers.phone`) và ánh xạ định danh kênh (`customer_identities`).
2. **Một sản phẩm, một mã SKU**: Ánh xạ mã sản phẩm riêng của từng kênh về mã SKU chuẩn qua bảng `sku_mappings`.
3. **Một đơn, một lần đẩy**: Đảm bảo Idempotency theo khóa `(source_channel, source_order_id)` và khóa chống bấm đúp Redis `SETNX`.
4. **Lỗi giữ lại & phục hồi**: Cơ chế Retry (Exponential Backoff), hàng đợi lỗi Dead Letter Queue (`orders.dlq.queue`) và API phục hồi hàng loạt (`/admin/dlq/replay`).

### Kiến trúc & luồng dữ liệu

```text
[Landing Page / Meta Webhook / Zalo Bridge / Sàn TMĐT]
                          │
                          ▼
         FastAPI Gateway (:8000, ACK <100ms)
         ├── Redis (:6379)          Chống trùng request (SETNX)
         ├── PostgreSQL Bronze      Lưu nguyên bản JSON (raw_orders)
         └── RabbitMQ (:5672)       orders.inbound.queue ──(lỗi)──▶ orders.dlq.queue
                          │
                          ▼
         Async Worker (app.workers.order_consumer)
         ├── Regex Extractor        Bóc tách SĐT, địa chỉ, SKU, SL từ chat tiếng Việt
         ├── Dedup & SKU Mapping    Chuẩn hóa vào 10 bảng Silver + 3 Gold Views
         └── Phân nhánh trạng thái:
               • FB / Zalo         ──▶ draft (NV kiểm duyệt trên GOMDON HUB rồi chốt)
               • LP / Sàn TMĐT     ──▶ processing ──▶ đồng bộ VietShip (:8001)
```

## Công nghệ sử dụng

- **Backend Gateway & Worker**: Python, FastAPI, Uvicorn, Pydantic, `psycopg2`, `pika`, `redis-py`
- **Zalo Bridge**: Node.js, Express, `zca-js`
- **Hạ tầng (Docker Compose)**: PostgreSQL 16 (10 bảng Silver/Bronze + 3 Gold Views), Redis 7, RabbitMQ 3 (Management UI), `pgweb`
- **Tunnel Webhook**: `ngrok` static domain (nhận Webhook từ Meta Developer)

## Cấu trúc thư mục

```text
ptit-gomdon-middleware/
├── middleware/
│   ├── app/
│   │   ├── api/            # Router tiếp nhận /inbound (landing-page, facebook, zalo)
│   │   ├── core/           # Cấu hình, kết nối PostgreSQL/Redis/RabbitMQ, catalog 290 SKU
│   │   ├── schemas/        # Pydantic schemas chuẩn hóa payload
│   │   ├── services/       # Bronze, Silver, Regex Extractor, Facebook Graph, VietShip
│   │   └── workers/        # Consumer RabbitMQ và handler theo từng kênh
│   ├── static/             # Giao diện đặt hàng Landing Page
│   ├── docker-compose.yml  # Postgres, Redis, RabbitMQ, pgweb
│   ├── init_db.sql         # Schema 10 bảng + 3 Gold Views
│   ├── init_db.py          # Script khởi tạo schema & seed dữ liệu mẫu
│   ├── mock_vietship.py    # Mock Server đối tác vận chuyển VietShip (:8001)
│   ├── requirements.txt
│   └── .env.example
├── bin/
│   ├── start-all.ps1       # Khởi chạy toàn bộ stack (kể cả repo ptit-gomdon-web)
│   └── stop-all.ps1        # Dừng sạch toàn bộ dịch vụ
└── zalo-bridge/            # Cầu nối nhận/gửi tin nhắn Zalo (:5000)
```

## Cài đặt nhanh

### 1. Yêu cầu

- Docker Desktop
- Python 3.10+
- Node.js 18+
- `ngrok` CLI (chỉ cần khi nhận Webhook live từ Facebook Meta)

### 2. Cấu hình biến môi trường & thư viện

```powershell
# Tạo file .env từ mẫu và điền thông tin kết nối / token thật
Copy-Item middleware\.env.example middleware\.env

# Cài môi trường Python cho middleware
cd middleware
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# Cài phụ thuộc cho Zalo Bridge
cd ..\zalo-bridge
npm install
```

## Khởi chạy hệ thống

### Cách 1: Khởi chạy 1 lệnh (Khuyên dùng)

Từ thư mục gốc `ptit-gomdon-middleware`:

```powershell
.\bin\start-all.ps1                 # Bật Docker + 7 tab dịch vụ (Middleware, Zalo, Web Hub, ngrok)
.\bin\start-all.ps1 -NoTunnel       # Bỏ qua ngrok
.\bin\start-all.ps1 -NoZalo         # Bỏ qua Zalo Bridge
.\bin\stop-all.ps1                  # Dừng toàn bộ tiến trình dịch vụ
.\bin\stop-all.ps1 -StopDocker      # Dừng cả container Docker
```

### Cách 2: Khởi chạy thủ công từng thành phần

```powershell
# 1. Hạ tầng Docker & khởi tạo DB (chỉ chạy init_db.py lần đầu)
cd middleware
docker compose up -d
.\.venv\Scripts\python.exe init_db.py

# 2. FastAPI Gateway (:8000)
.\.venv\Scripts\uvicorn.exe app.main:app --port 8000 --reload

# 3. Async Worker (RabbitMQ Consumer)
.\.venv\Scripts\python.exe -m app.workers.order_consumer

# 4. Mock VietShip API (:8001)
.\.venv\Scripts\python.exe mock_vietship.py

# 5. Zalo Bridge (:5000) — lần đầu chạy sẽ xuất qr.png để quét đăng nhập
cd ..\zalo-bridge
npm start

# 6. Tunnel ngrok (nhận Webhook Meta)
ngrok http --domain=<your-static-domain> 8000
```

## Danh mục cổng dịch vụ & API chính

| Dịch vụ | Địa chỉ | Ghi chú |
| :--- | :--- | :--- |
| Landing Page | `http://localhost:8000` | Trang đặt hàng thử nghiệm |
| Gateway Swagger Docs | `http://localhost:8000/docs` | Tài liệu OpenAPI & test endpoint |
| Mock VietShip API | `http://localhost:8001/docs` | Giả lập tiếp nhận đơn & cấp mã vận đơn |
| Zalo Bridge | `http://localhost:5000` | Cầu nối sự kiện tin nhắn Zalo |
| pgweb (PostgreSQL UI) | `http://localhost:8081` | Xem bảng DB (thông số kết nối trong `.env`) |
| RabbitMQ Management | `http://localhost:15672` | Theo dõi `orders.inbound.queue` & `orders.dlq.queue` |
| PostgreSQL / Redis / AMQP | `5432` / `6379` / `5672` | Dịch vụ hạ tầng nội bộ (Docker) |

### Các endpoint chính của Gateway (`:8000`)

- `GET /health` — Kiểm tra trạng thái dịch vụ
- `GET /inbound/landing-page/catalog` — Lấy danh mục sản phẩm chuẩn
- `POST /inbound/landing-page` — Tiếp nhận đơn từ Landing Page
- `GET|POST /inbound/facebook/webhook` — Xác thực và tiếp nhận sự kiện Meta Messenger
- `POST /inbound/zalo/webhook` — Tiếp nhận sự kiện tin nhắn từ Zalo Bridge
- `POST /internal/orders/{order_code}/push-vietship` — Đồng bộ đơn đã chốt sang VietShip
- `POST /admin/dlq/replay` — Đẩy lại toàn bộ message lỗi từ DLQ về hàng đợi chính
