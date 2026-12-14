"""Gộp đặc tả OpenAPI của FastAPI Middleware (:8000) và Web Hub BFF (:4000) theo bố cục 11 nhóm chuẩn."""

import json
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from app.core.config import settings

# Ánh xạ tên tag gốc của 6 cổng Inbound sang bộ đánh số 1..6 nhất quán
INBOUND_TAG_RENAME = {
    "Landing Page Ingestion": "1. Landing Page",
    "Facebook Messenger Webhook": "2. Facebook Messenger",
    "Zalo Webhook (zca-js / Zalo OA)": "3. Zalo",
    "Shopee Open API": "4. Shopee",
    "TikTok Shop Partner API": "5. TikTok Shop",
    "VietShip Status Callback": "6. VietShip Callback",
}

# Thứ tự hiển thị cố định từ Thu thập 5 kênh -> VietShip -> Web Hub BFF -> Nội bộ -> Hệ thống
OPENAPI_TAGS: List[Dict[str, str]] = [
    {"name": "1. Landing Page", "description": "Cổng đặt hàng trực tiếp & tồn kho live 290 SKU (Middleware :8000)"},
    {"name": "2. Facebook Messenger", "description": "Webhook Meta nhận tin nhắn khách hàng ký HMAC X-Hub-Signature-256 (:8000)"},
    {"name": "3. Zalo", "description": "Webhook nhận tin nhắn Zalo thời gian thực ký HMAC X-Webhook-Signature (:8000)"},
    {"name": "4. Shopee", "description": "Webhook đơn hàng Shopee Open API ký HMAC X-Webhook-Signature (:8000)"},
    {"name": "5. TikTok Shop", "description": "Webhook đơn hàng TikTok Shop Partner API ký HMAC X-Webhook-Signature (:8000)"},
    {"name": "6. VietShip Callback", "description": "Luồng ngược ⑦ nhận trạng thái đóng gói/giao/hoàn từ VietShip (:8000)"},
    {"name": "7. Web Hub - Xác thực (Auth)", "description": "Đăng nhập JWT Cookie HttpOnly & kiểm tra vai trò admin/staff (Web BFF :4000)"},
    {"name": "8. Web Hub - Hộp thư Chat 2 chiều", "description": "Danh sách hội thoại & gửi/nhận tin nhắn Facebook/Zalo (Web BFF :4000)"},
    {"name": "9. Web Hub - Đơn hàng, Phân trang & KPI", "description": "Tìm kiếm substring (ngày-giờ/mã/SĐT/SKU), sắp xếp, phân trang, chốt/hủy, gom đợt & Gold KPI (Web BFF :4000)"},
    {"name": "10. Nội bộ & Quản trị (Admin / Internal)", "description": "Điều phối Gom đợt, Hỏa tốc, Redis Draft Context & Replay DLQ (yêu cầu admin hoặc X-Internal-API-Key)"},
    {"name": "11. Hệ thống (Health)", "description": "Kiểm tra tình trạng kết nối của Middleware (:8000) và Web Hub BFF (:4000)"},
]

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
    ("[6. VietShip Callback]", ("VietShipStatusCallbackPayload", "VietShipStatusWebhookResponse")),
    ("[7. Web Hub BFF]", ("BffLoginPayload", "BffSendMessagePayload", "BffUpdateOrderPayload")),
    ("[8. Internal]", ("BatchDispatchPayload", "ResolveConflictPayload")),
    ("[9. System]", ("HTTPValidationError", "ValidationError")),
]


def _fetch_bff_openapi(timeout: float = 1.2) -> Optional[Dict[str, Any]]:
    url = (settings.BFF_OPENAPI_URL or "").strip()
    if not url:
        return None
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if 200 <= resp.getcode() < 300:
                return json.loads(resp.read().decode("utf-8") or "{}")
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None
    return None


def _normalize_inbound_tags(paths: Dict[str, Any]) -> None:
    for path_item in paths.values():
        if not isinstance(path_item, dict):
            continue
        for method_obj in path_item.values():
            if isinstance(method_obj, dict) and isinstance(method_obj.get("tags"), list):
                method_obj["tags"] = [INBOUND_TAG_RENAME.get(t, t) for t in method_obj["tags"]]


def _order_component_schemas(components: Dict[str, Any]) -> None:
    raw_schemas = components.get("schemas") or {}
    if not raw_schemas:
        return
    ordered: Dict[str, Any] = {}
    for prefix, names in SCHEMA_GROUPS:
        for name in names:
            if name in raw_schemas:
                entry = dict(raw_schemas[name])
                entry["title"] = f"{prefix} {name}"
                ordered[name] = entry
    for name, entry in raw_schemas.items():
        if name not in ordered:
            ordered[name] = entry
    components["schemas"] = ordered


def build_unified_openapi(app: FastAPI) -> Dict[str, Any]:
    """Tạo OpenAPI schema hợp nhất: Middleware (:8000) + tự động gộp Web Hub BFF (:4000) theo 11 nhóm chuẩn."""
    if app.openapi_schema and app.openapi_schema.get("x-bff-merged"):
        return app.openapi_schema

    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    paths = schema.setdefault("paths", {})
    _normalize_inbound_tags(paths)

    bff_spec = _fetch_bff_openapi()
    if bff_spec and isinstance(bff_spec.get("paths"), dict):
        bff_servers = bff_spec.get("servers") or [
            {"url": "http://127.0.0.1:4000", "description": "Web Hub BFF (127.0.0.1:4000)"},
            {"url": settings.BFF_PUBLIC_URL, "description": "Web Hub BFF (localhost:4000)"},
        ]
        for path_key, path_item in bff_spec["paths"].items():
            if path_key not in paths and isinstance(path_item, dict):
                paths[path_key] = {**path_item, "servers": bff_servers}

        bff_schemas = (bff_spec.get("components") or {}).get("schemas") or {}
        if bff_schemas:
            comp_schemas = schema.setdefault("components", {}).setdefault("schemas", {})
            for s_name, s_def in bff_schemas.items():
                if s_name not in comp_schemas:
                    comp_schemas[s_name] = s_def

        schema["x-bff-merged"] = True
        app.openapi_schema = schema

    _order_component_schemas(schema.setdefault("components", {}))
    schema["tags"] = list(OPENAPI_TAGS)
    return schema
