import os
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.inbound import router as inbound_router
from app.api.internal import router as internal_router
from app.core.catalog import PRODUCT_CATALOG
from app.core.config import settings
from app.core.database import check_db_health, ensure_schema_and_catalog, get_db_pool
from app.core.rabbitmq_client import init_rabbitmq_topology
from app.core.security import mask_phones_in_text

# Đảm bảo UTF-8 trên Windows console
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    print("[*] Đang kiểm tra và khởi tạo hạ tầng PostgreSQL Pool & RabbitMQ...")
    try:
        get_db_pool()
        ensure_schema_and_catalog()
        print(f"[+] Hồ chứa PostgreSQL & Danh mục {len(PRODUCT_CATALOG)} SKU AW Store đã sẵn sàng!")
    except Exception as e:
        print(f"[-] Cảnh báo: Chưa thể khởi tạo PostgreSQL Pool ({e})")

    try:
        init_rabbitmq_topology()
        print("[+] Hạ tầng RabbitMQ (Exchange & Queue) đã sẵn sàng!")
    except Exception as e:
        print(f"[-] Cảnh báo: Chưa thể khởi tạo RabbitMQ topology ({e})")
    yield


app = FastAPI(
    title=settings.APP_NAME,
    description="Gateway Thu thập và Chuẩn hóa dữ liệu Đơn hàng Đa nền tảng",
    version="2.0.0",
    lifespan=lifespan,
)

# Mount thư mục static phục vụ giao diện Web Landing Page
static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

# Đăng ký các router tiếp nhận dữ liệu & điều khiển nội bộ
app.include_router(inbound_router)
app.include_router(internal_router)

SCHEMA_GROUPS = [
    ("[1. Landing Page]", ("LandingPageOrderIn", "CheckoutItemIn", "InboundResponse")),
    ("[2. Facebook]", (
        "FacebookWebhookPayload", "FacebookEntry", "FacebookMessagingEvent",
        "FacebookSender", "FacebookRecipient", "FacebookMessageContent", "FacebookWebhookResponse",
    )),
    ("[3. Zalo]", ("ZaloWebhookPayload", "ZaloWebhookResponse")),
    ("[4. Shopee]", (
        "ShopeeReadyOrder", "ShopeeBuyer", "ShopeeAddress", "ShopeeOrderItem", "ShopeeWebhookResponse",
    )),
    ("[5. TikTok]", (
        "TikTokReadyOrder", "TikTokRecipientAddress", "TikTokLineItem", "TikTokPayment", "TikTokWebhookResponse",
    )),
    ("[6. VietShip Callback]", (
        "VietShipStatusCallbackPayload", "VietShipStatusWebhookResponse",
    )),
    ("[Internal]", ("BatchDispatchPayload", "ResolveConflictPayload")),
    ("[System]", ("HTTPValidationError", "ValidationError")),
]


def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    raw_schemas = schema.get("components", {}).get("schemas", {})
    if raw_schemas:
        ordered = {}
        for prefix, names in SCHEMA_GROUPS:
            for name in names:
                if name in raw_schemas:
                    entry = dict(raw_schemas[name])
                    entry["title"] = f"{prefix} {name}"
                    ordered[name] = entry
        for name, entry in raw_schemas.items():
            if name not in ordered:
                ordered[name] = entry
        schema["components"]["schemas"] = ordered
    app.openapi_schema = schema
    return app.openapi_schema


app.openapi = custom_openapi


@app.exception_handler(Exception)
async def global_exception_handler(_request: Request, exc: Exception):
    """Bắt lỗi 500 toàn cục: ghi log đã che SĐT phía server và ẩn chi tiết lỗi khi production."""
    safe_msg = mask_phones_in_text(str(exc))
    print(f"[-] [UNHANDLED 500] {type(exc).__name__}: {safe_msg}")
    expose_detail = settings.DEBUG and settings.APP_ENV != "production"
    return JSONResponse(
        status_code=500,
        content={
            "status": "error",
            "detail": safe_msg if expose_detail else "Internal Server Error",
        },
    )


@app.get("/")
def index():
    """Tự động chuyển hướng về trang đặt hàng Landing Page."""
    return RedirectResponse(url="/static/landing_page.html")


@app.get("/health")
def health_check():
    """Kiểm tra sức khỏe dịch vụ bằng truy vấn SELECT 1 thực tế tới PostgreSQL."""
    db_ok, latency_ms, db_err = check_db_health()
    if db_ok:
        return {
            "status": "healthy",
            "service": settings.APP_NAME,
            "version": "2.0.0",
            "db_status": "connected",
            "db_latency_ms": latency_ms,
        }
    expose_detail = settings.DEBUG and settings.APP_ENV != "production"
    return JSONResponse(
        status_code=503,
        content={
            "status": "degraded",
            "service": settings.APP_NAME,
            "version": "2.0.0",
            "db_status": "disconnected",
            "db_latency_ms": latency_ms,
            "detail": mask_phones_in_text(db_err) if (expose_detail and db_err) else "Database unavailable",
        },
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="127.0.0.1", port=settings.APP_PORT, reload=True)
