import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

from fastapi import FastAPI, Header, status
from pydantic import BaseModel
from typing import List, Optional
import uvicorn
from datetime import datetime
import secrets

mock_app = FastAPI(
    title="VietShip Partner Mock API Server",
    description="Hệ thống Mock giả lập API của đối tác vận chuyển VietShip cho đồ án tốt nghiệp PTIT",
    version="1.0.0"
)

# Lưu trữ bộ nhớ tạm mô phỏng DB của VietShip
DB_ORDERS = {}
SEEN_IDEMPOTENCY_KEYS = {}
SEEN_BATCH_KEYS = {}


class OrderItem(BaseModel):
    sku: str
    quantity: int
    price: float


class CreateOrderPayload(BaseModel):
    source_channel: str
    source_order_id: str
    customer_name: str
    customer_phone: str
    shipping_address: str
    shipping_city: str
    note: Optional[str] = None
    items: List[OrderItem]
    total_amount: float


class BatchParcelPayload(CreateOrderPayload):
    parcel_key: str
    order_codes: List[str] = []


class CreateBatchPayload(BaseModel):
    batch_id: str
    trigger: Optional[str] = "manual"
    parcels: List[BatchParcelPayload]


def _next_vietship_ids() -> tuple[str, str, str]:
    now = datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    while True:
        vs_id = f"VS_{now.strftime('%y%m%d%H%M%S')}_{secrets.token_hex(2).upper()}"
        if vs_id not in DB_ORDERS:
            return vs_id, f"VNPOST_{vs_id}", now_str


@mock_app.get("/api/health")
def health():
    return {
        "status": "ok",
        "service": "VietShip Partner Mock",
        "timestamp": datetime.now().isoformat()
    }


@mock_app.post("/api/v1/orders", status_code=status.HTTP_201_CREATED)
def create_order(
    payload: CreateOrderPayload,
    idempotency_key: Optional[str] = Header(None, alias="X-Idempotency-Key")
):
    # Idempotent: trả về mã đơn cũ nếu trùng X-Idempotency-Key
    if idempotency_key:
        if idempotency_key in SEEN_IDEMPOTENCY_KEYS:
            cached = SEEN_IDEMPOTENCY_KEYS[idempotency_key]
            return {
                "status": "duplicate_prevented",
                "message": "Đơn hàng đã được ghi nhận trước đó với khóa Idempotency này",
                "order_id": cached["order_id"],
                "tracking_code": cached["tracking_code"],
                "created_at": cached["created_at"]
            }

    # Sinh mã đơn mới theo thời gian + ngẫu nhiên (chống trùng sau restart)
    vietship_order_id, tracking_code, now_str = _next_vietship_ids()
    record = {
        "vietship_order_id": vietship_order_id,
        "tracking_code": tracking_code,
        "received_at": now_str,
        "payload": payload.model_dump()
    }
    DB_ORDERS[vietship_order_id] = record

    response_data = {
        "status": "success",
        "order_id": vietship_order_id,
        "tracking_code": tracking_code,
        "created_at": now_str
    }
    if idempotency_key:
        SEEN_IDEMPOTENCY_KEYS[idempotency_key] = response_data

    items_summary = (
        ", ".join(f"{it.sku} (x{it.quantity})" for it in payload.items)
        if payload.items
        else "Không có sản phẩm"
    )

    print(
        f"[VIETSHIP MOCK] +1 don | {vietship_order_id} ({tracking_code}) | "
        f"{payload.source_channel.upper()} {payload.source_order_id} | {items_summary} | "
        f"{payload.total_amount:,.0f} VND"
    )

    return response_data


@mock_app.post("/api/v1/orders/batch", status_code=status.HTTP_201_CREATED)
def create_order_batch(
    payload: CreateBatchPayload,
    idempotency_key: Optional[str] = Header(None, alias="X-Idempotency-Key")
):
    """Tiếp nhận lô đơn gom theo khung giờ Cut-off (Idempotent theo X-Idempotency-Key / batch_id)."""
    key = idempotency_key or payload.batch_id
    if key in SEEN_BATCH_KEYS:
        cached = SEEN_BATCH_KEYS[key]
        return {**cached, "status": "duplicate_prevented"}

    results = []
    for parcel in payload.parcels:
        vs_id, tracking_code, now_str = _next_vietship_ids()
        DB_ORDERS[vs_id] = {
            "vietship_order_id": vs_id,
            "tracking_code": tracking_code,
            "batch_id": payload.batch_id,
            "order_codes": parcel.order_codes,
            "received_at": now_str,
            "payload": parcel.model_dump(),
        }
        results.append({
            "parcel_key": parcel.parcel_key,
            "order_codes": parcel.order_codes,
            "order_id": vs_id,
            "tracking_code": tracking_code,
            "created_at": now_str,
        })

    response_data = {
        "status": "success",
        "batch_id": payload.batch_id,
        "parcel_count": len(results),
        "results": results,
    }
    SEEN_BATCH_KEYS[key] = response_data
    print(
        f"[VIETSHIP MOCK] BATCH {payload.batch_id} ({payload.trigger}) | "
        f"{len(results)} kien | ma van don: {', '.join(r['tracking_code'] for r in results)}"
    )
    return response_data


@mock_app.get("/api/v1/orders")
def list_orders():
    return {
        "total_orders": len(DB_ORDERS),
        "orders": list(DB_ORDERS.values())
    }


if __name__ == "__main__":
    print("[*] Dang khoi dong VietShip Mock Server tai cong 8001...")
    uvicorn.run(mock_app, host="127.0.0.1", port=8001)
