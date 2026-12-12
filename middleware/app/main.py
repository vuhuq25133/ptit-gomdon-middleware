import sys
import os
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, Query, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from app.core.config import settings
from app.core.security import mask_phones_in_text, require_internal_api_key
from app.core.database import get_db_pool, ensure_schema_and_catalog
from app.core.catalog import PRODUCT_CATALOG
from app.core.rabbitmq_client import init_rabbitmq_topology, replay_dlq_messages
from app.services.batch_dispatcher import (
    dispatch_pending_batch,
    express_push_order,
    get_pending_batch_summary,
)
from app.services.draft_context_service import (
    clear_draft_context,
    load_draft_context,
    resolve_draft_conflict,
)
from app.api.inbound import router as inbound_router
# Đảm bảo UTF-8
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

# Đăng ký các router tiếp nhận dữ liệu
app.include_router(inbound_router)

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
    """Tự động chuyển hướng về trang đặt hàng Landing Page"""
    return RedirectResponse(url="/static/landing_page.html")

@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "service": settings.APP_NAME,
        "version": "2.0.0",
        "db_status": "connected"
    }


@app.post(
    "/admin/dlq/replay",
    tags=["Admin - Quản trị Hàng đợi Lỗi (DLQ)"],
    dependencies=[Depends(require_internal_api_key)],
)
def admin_replay_dlq():
    """Phục hồi hàng loạt (Batch Replay) toàn bộ các đơn/tin nhắn đang nằm trong hàng đợi lỗi (DLQ)"""
    result = replay_dlq_messages()
    return {
        "status": "success",
        "message": f"Đã đẩy thành công {result['replayed_count']} gói tin từ DLQ về lại hàng đợi chính!",
        "data": result
    }


class BatchDispatchPayload(BaseModel):
    trigger: str = "manual"


@app.get(
    "/internal/batches/pending-summary",
    tags=["Internal - Gom đợt VietShip"],
    dependencies=[Depends(require_internal_api_key)],
)
def internal_get_pending_batch_summary():
    """Thống kê đơn MXH chờ gom đợt, dự kiến gộp kiện cùng khách và đếm ngược Cut-off."""
    return get_pending_batch_summary()


@app.post(
    "/internal/batches/dispatch",
    tags=["Internal - Gom đợt VietShip"],
    dependencies=[Depends(require_internal_api_key)],
)
def internal_dispatch_batch(payload: BatchDispatchPayload = BatchDispatchPayload()):
    """Gom các đơn processing cùng khách + địa chỉ và đẩy theo lô sang VietShip."""
    return dispatch_pending_batch(trigger=payload.trigger)


@app.post(
    "/internal/orders/{order_code}/express-push",
    tags=["Internal - Đồng bộ VietShip"],
    dependencies=[Depends(require_internal_api_key)],
)
def internal_express_push_order(order_code: str):
    """Đẩy Hỏa tốc 1 đơn ngoài khung giờ Cut-off (khóa SKIP LOCKED + báo vận đơn FIFO)."""
    return express_push_order(order_code)


@app.post(
    "/internal/orders/{order_code}/push-vietship",
    tags=["Internal - Đồng bộ VietShip"],
    dependencies=[Depends(require_internal_api_key)],
)
def internal_push_order_to_vietship(order_code: str):
    """Alias tương thích cũ — trỏ về cùng cửa đẩy Hỏa tốc an toàn."""
    return express_push_order(order_code)


class ResolveConflictPayload(BaseModel):
    channel: str
    sender_id: str
    field: str
    apply_value: bool = False


@app.get(
    "/internal/draft-context",
    tags=["Internal - Draft Context Redis"],
    dependencies=[Depends(require_internal_api_key)],
)
def internal_get_draft_context(channel: str = Query(...), sender_id: str = Query(...)):
    """Đọc ngữ cảnh phiên nháp tư vấn từ Redis cho Cột 3 Web Hub."""
    ctx, ok = load_draft_context(channel, sender_id)
    return {"success": True, "redis_ok": ok, "data": ctx}


@app.delete(
    "/internal/draft-context",
    tags=["Internal - Draft Context Redis"],
    dependencies=[Depends(require_internal_api_key)],
)
def internal_delete_draft_context(channel: str = Query(...), sender_id: str = Query(...)):
    """Xóa phiên nháp Redis sau khi nhân viên chốt hoặc hủy đơn."""
    cleared = clear_draft_context(channel, sender_id)
    return {"success": True, "cleared": cleared}


@app.post(
    "/internal/draft-context/resolve-conflict",
    tags=["Internal - Draft Context Redis"],
    dependencies=[Depends(require_internal_api_key)],
)
def internal_resolve_draft_conflict(payload: ResolveConflictPayload):
    """Gỡ hoặc áp dụng một mục xung đột SĐT/địa chỉ trên Redis."""
    ctx = resolve_draft_conflict(payload.channel, payload.sender_id, payload.field, payload.apply_value)
    return {"success": True, "data": ctx}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="127.0.0.1", port=settings.APP_PORT, reload=True)
