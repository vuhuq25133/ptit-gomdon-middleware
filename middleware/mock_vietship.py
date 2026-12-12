import hashlib
import hmac
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, status
from pydantic import BaseModel
import uvicorn

load_dotenv(dotenv_path=Path(__file__).resolve().parent / ".env")

VIETSHIP_WEBHOOK_SECRET = os.getenv("VIETSHIP_WEBHOOK_SECRET", "")
VIETSHIP_CALLBACK_URL = os.getenv(
    "VIETSHIP_CALLBACK_URL",
    f"http://127.0.0.1:{os.getenv('APP_PORT', '8000')}/inbound/vietship/status",
)

# Chuỗi chuyển tiến mặc định khi demo nút advance: pushed_to_vietship -> packed -> shipping -> delivered
ADVANCE_FLOW = {
    "pushed_to_vietship": "packed",
    "packed": "shipping",
    "shipping": "delivered",
}
ALLOWED_TARGET_STATUSES = frozenset({"packed", "shipping", "delivered", "returned"})

mock_app = FastAPI(
    title="VietShip Partner Mock API Server",
    description="Hệ thống Mock giả lập API của đối tác vận chuyển VietShip cho đồ án tốt nghiệp PTIT",
    version="2.0.0",
)

# Lưu trữ bộ nhớ tạm mô phỏng DB của VietShip
DB_ORDERS: Dict[str, Dict[str, Any]] = {}
SEEN_IDEMPOTENCY_KEYS: Dict[str, Dict[str, Any]] = {}
SEEN_BATCH_KEYS: Dict[str, Dict[str, Any]] = {}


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


class AdvanceOrderStatusPayload(BaseModel):
    target_status: Optional[str] = None
    note: Optional[str] = None
    tracking_code: Optional[str] = None


def _next_vietship_ids() -> tuple[str, str, str]:
    now = datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    while True:
        vs_id = f"VS_{now.strftime('%y%m%d%H%M%S')}_{secrets.token_hex(2).upper()}"
        if vs_id not in DB_ORDERS:
            return vs_id, f"VNPOST_{vs_id}", now_str


def _sign_callback_body(raw_body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _find_order_record(order_id_or_tracking: str) -> Optional[Dict[str, Any]]:
    key = (order_id_or_tracking or "").strip()
    if key in DB_ORDERS:
        return DB_ORDERS[key]
    for rec in DB_ORDERS.values():
        if rec.get("tracking_code") == key:
            return rec
    return None


def _post_status_callback(callback_payload: Dict[str, Any]) -> tuple[int, Dict[str, Any]]:
    secret = os.getenv("VIETSHIP_WEBHOOK_SECRET", VIETSHIP_WEBHOOK_SECRET)
    callback_url = os.getenv("VIETSHIP_CALLBACK_URL", VIETSHIP_CALLBACK_URL)
    raw_body = json.dumps(callback_payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "X-Webhook-Signature": _sign_callback_body(raw_body, secret),
    }
    req = urllib.request.Request(callback_url, data=raw_body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            body_text = resp.read().decode("utf-8")
            return resp.getcode(), (json.loads(body_text) if body_text else {})
    except urllib.error.HTTPError as http_err:
        err_text = http_err.read().decode("utf-8")
        try:
            parsed = json.loads(err_text) if err_text else {"detail": str(http_err)}
        except Exception:
            parsed = {"detail": err_text or str(http_err)}
        return http_err.code, parsed
    except Exception as exc:
        return 503, {"detail": f"Không kết nối được Middleware callback ({exc})"}


@mock_app.get("/api/health")
def health():
    return {
        "status": "ok",
        "service": "VietShip Partner Mock",
        "timestamp": datetime.now().isoformat(),
    }


@mock_app.post("/api/v1/orders", status_code=status.HTTP_201_CREATED)
def create_order(
    payload: CreateOrderPayload,
    idempotency_key: Optional[str] = Header(None, alias="X-Idempotency-Key"),
):
    # Idempotent: trả về mã đơn cũ nếu trùng X-Idempotency-Key
    if idempotency_key and idempotency_key in SEEN_IDEMPOTENCY_KEYS:
        cached = SEEN_IDEMPOTENCY_KEYS[idempotency_key]
        return {
            "status": "duplicate_prevented",
            "message": "Đơn hàng đã được ghi nhận trước đó với khóa Idempotency này",
            "order_id": cached["order_id"],
            "tracking_code": cached["tracking_code"],
            "created_at": cached["created_at"],
        }

    vietship_order_id, tracking_code, now_str = _next_vietship_ids()
    record = {
        "vietship_order_id": vietship_order_id,
        "tracking_code": tracking_code,
        "status": "pushed_to_vietship",
        "status_history": [{"status": "pushed_to_vietship", "at": now_str}],
        "received_at": now_str,
        "payload": payload.model_dump(),
    }
    DB_ORDERS[vietship_order_id] = record

    response_data = {
        "status": "success",
        "order_id": vietship_order_id,
        "tracking_code": tracking_code,
        "created_at": now_str,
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
    idempotency_key: Optional[str] = Header(None, alias="X-Idempotency-Key"),
):
    """Tiếp nhận lô đơn gom theo khung giờ Cut-off (Idempotent theo X-Idempotency-Key / batch_id)."""
    key = idempotency_key or payload.batch_id
    if key in SEEN_BATCH_KEYS:
        cached = SEEN_BATCH_KEYS[key]
        return {**cached, "status": "duplicate_prevented"}

    results: List[Dict[str, Any]] = []
    for parcel in payload.parcels:
        vs_id, tracking_code, now_str = _next_vietship_ids()
        DB_ORDERS[vs_id] = {
            "vietship_order_id": vs_id,
            "tracking_code": tracking_code,
            "status": "pushed_to_vietship",
            "status_history": [{"status": "pushed_to_vietship", "at": now_str}],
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
        f"{len(results)} kien | ma van don: {', '.join(str(r['tracking_code']) for r in results)}"
    )
    return response_data


@mock_app.post("/api/v1/orders/{order_id}/advance")
def advance_order_status(
    order_id: str,
    payload: Optional[AdvanceOrderStatusPayload] = None,
):
    """Đẩy trạng thái vận đơn tiến 1 bước (hoặc sang target_status) và bắn callback ký HMAC về Middleware (R2)."""
    body = payload or AdvanceOrderStatusPayload()
    record = _find_order_record(order_id)

    if record is None:
        # Hỗ trợ demo với đơn đã đẩy trước lần khởi động lại Mock khi người gọi truyền rõ target_status
        clean_id = order_id.strip()
        if body.target_status and (body.tracking_code or clean_id.startswith(("VS_", "VNPOST_"))):
            inferred_tracking = (body.tracking_code or (clean_id if clean_id.startswith("VNPOST_") else f"VNPOST_{clean_id}")).strip()
            inferred_vs_id = clean_id.removeprefix("VNPOST_")
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            record = {
                "vietship_order_id": inferred_vs_id,
                "tracking_code": inferred_tracking,
                "status": "pushed_to_vietship",
                "status_history": [{"status": "pushed_to_vietship", "at": now_str}],
                "received_at": now_str,
                "payload": {},
            }
            DB_ORDERS[inferred_vs_id] = record
        else:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Không tìm thấy đơn VietShip '{order_id}'. Truyền kèm target_status nếu đơn tạo trước khi khởi động lại Mock.",
            )

    prev_status = str(record.get("status") or "pushed_to_vietship")
    if body.target_status:
        next_status = body.target_status.strip().lower()
        if next_status not in ALLOWED_TARGET_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"target_status '{body.target_status}' không hợp lệ (chỉ nhận: packed, shipping, delivered, returned).",
            )
    else:
        next_status = ADVANCE_FLOW.get(prev_status)
        if not next_status:
            return {
                "status": "already_terminal",
                "vietship_order_id": record["vietship_order_id"],
                "tracking_code": record["tracking_code"],
                "previous_status": prev_status,
                "current_status": prev_status,
                "message": f"Đơn {record['vietship_order_id']} đã ở trạng thái cuối '{prev_status}'.",
            }

    event_time = datetime.now().isoformat()
    callback_payload = {
        "tracking_code": record["tracking_code"],
        "vietship_order_id": record["vietship_order_id"],
        "status": next_status,
        "note": body.note,
        "event_time": event_time,
        "event_id": f"EVT_{secrets.token_hex(4).upper()}",
    }

    cb_status, cb_resp = _post_status_callback(callback_payload)
    if 200 <= cb_status < 300:
        record["status"] = next_status
        history = record.setdefault("status_history", [])
        if isinstance(history, list):
            history.append({"status": next_status, "at": event_time})

    print(
        f"[VIETSHIP MOCK] ADVANCE {record['vietship_order_id']} ({record['tracking_code']}) | "
        f"{prev_status} -> {next_status} | callback HTTP {cb_status}"
    )
    return {
        "status": "advanced" if 200 <= cb_status < 300 else "callback_failed",
        "vietship_order_id": record["vietship_order_id"],
        "tracking_code": record["tracking_code"],
        "previous_status": prev_status,
        "current_status": record["status"],
        "callback_http_status": cb_status,
        "callback_response": cb_resp,
    }


@mock_app.get("/api/v1/orders")
def list_orders():
    return {
        "total_orders": len(DB_ORDERS),
        "orders": list(DB_ORDERS.values()),
    }


if __name__ == "__main__":
    print("[*] Dang khoi dong VietShip Mock Server tai cong 8001...")
    uvicorn.run(mock_app, host="127.0.0.1", port=8001)
