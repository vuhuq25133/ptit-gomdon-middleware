import hashlib
import hmac
import re
from typing import Callable

from fastapi import HTTPException, Request, Security, status
from fastapi.security import APIKeyHeader

from app.core.config import settings
from app.core.redis_client import check_rate_limit

_VN_PHONE_IN_TEXT_RE = re.compile(r"(?<!\d)((?:\+84|84|0)[35789][\d\s.\-]{7,10}\d)(?!\d)")

internal_api_key_scheme = APIKeyHeader(
    name="X-Internal-API-Key",
    auto_error=False,
    description="Khóa nội bộ dùng giữa BFF/Admin và Middleware (chặn truy cập công khai vào /admin/*, /internal/*).",
)


def mask_phone(phone: str | None) -> str:
    """Che số điện thoại khách hàng để tránh lộ PII trong log hoặc bảng danh sách (VD: 0905111222 -> 0905***222)."""
    if not phone:
        return ""
    raw = phone.strip()
    if not raw or "*" in raw or "#" in raw:
        return raw
    digits = re.sub(r"\D", "", raw)
    if len(digits) >= 7:
        return f"{digits[:4]}***{digits[-3:]}"
    if len(digits) >= 4:
        return f"{digits[:2]}***{digits[-1:]}"
    return "***"


def mask_phones_in_text(text: str | None) -> str:
    """Che toàn bộ số điện thoại Việt Nam xuất hiện trong chuỗi log hội thoại tự do."""
    if not text:
        return ""
    return _VN_PHONE_IN_TEXT_RE.sub(lambda m: mask_phone(m.group(1)), text)


def compute_hmac_sha256(secret: str, raw_body: bytes, prefix: str = "sha256=") -> str:
    """Tính chữ ký HMAC-SHA256 trên byte body thô (dùng chung cho Meta, Zalo, Shopee, TikTok, VietShip)."""
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"{prefix}{digest}" if prefix else digest


def verify_hmac_sha256(
    secret: str,
    raw_body: bytes,
    received_signature: str | None,
    *,
    accept_raw_hex: bool = True,
) -> bool:
    """So sánh chữ ký HMAC-SHA256 theo thời gian hằng (constant-time) chống timing attack."""
    if not secret or not received_signature:
        return False
    sig = received_signature.strip()
    expected_prefixed = compute_hmac_sha256(secret, raw_body, prefix="sha256=")
    if hmac.compare_digest(sig, expected_prefixed):
        return True
    if accept_raw_hex:
        expected_raw = expected_prefixed.removeprefix("sha256=")
        if hmac.compare_digest(sig, expected_raw):
            return True
    return False


def require_internal_api_key(api_key: str | None = Security(internal_api_key_scheme)) -> str:
    """Dependency bắt buộc X-Internal-API-Key hợp lệ trên toàn bộ endpoint /admin/* và /internal/*."""
    expected = settings.INTERNAL_API_KEY
    if not expected or not api_key or not hmac.compare_digest(api_key.strip(), expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Thiếu hoặc sai khóa X-Internal-API-Key.",
        )
    return api_key.strip()


async def verify_facebook_signature(request: Request) -> bytes:
    """Đọc raw body và xác thực chữ ký X-Hub-Signature-256 của Meta Graph Webhook."""
    raw_body = await request.body()
    received_sig = request.headers.get("X-Hub-Signature-256")
    if not verify_hmac_sha256(settings.FB_APP_SECRET, raw_body, received_sig, accept_raw_hex=False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Chữ ký Facebook X-Hub-Signature-256 không hợp lệ.",
        )
    return raw_body


def make_webhook_signature_verifier(secret_attr: str, channel_label: str) -> Callable:
    """Tạo dependency kiểm tra chữ ký X-Webhook-Signature trên raw body cho từng nguồn webhook."""
    async def _verify(request: Request) -> bytes:
        raw_body = await request.body()
        secret = str(getattr(settings, secret_attr, "") or "")
        received_sig = request.headers.get("X-Webhook-Signature")
        if not verify_hmac_sha256(secret, raw_body, received_sig, accept_raw_hex=True):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Forbidden: Chữ ký {channel_label} X-Webhook-Signature không hợp lệ.",
            )
        return raw_body

    return _verify


def extract_client_ip(request: Request) -> str:
    """Lấy IP thực của client (ưu tiên X-Forwarded-For khi đứng sau reverse proxy/tunnel)."""
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        first_ip = forwarded.split(",")[0].strip()
        if first_ip:
            return first_ip
    return request.client.host if request.client else "unknown"


def enforce_landing_rate_limit(request: Request) -> None:
    """Giới hạn tần suất đặt hàng Landing Page theo IP bằng Redis (không áp dụng lên Webhook)."""
    ip = extract_client_ip(request)
    allowed, _ = check_rate_limit(
        scope="landing_order",
        identifier=ip,
        max_requests=settings.LANDING_RATE_LIMIT_MAX,
        window_seconds=settings.LANDING_RATE_LIMIT_WINDOW_SECONDS,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Bạn gửi quá nhiều yêu cầu đặt hàng trong thời gian ngắn. Vui lòng thử lại sau ít phút.",
        )


def _track_secret() -> str:
    return (
        settings.ORDER_TRACK_SECRET
        or settings.INTERNAL_API_KEY
        or settings.VIETSHIP_WEBHOOK_SECRET
        or "gomdon-track-hmac-secret-2026"
    )


def compute_order_track_token(order_code: str, phone: str) -> str:
    """Sinh token HMAC-SHA256 rút gọn (16 hex) từ mã đơn + SĐT để tạo link theo dõi 1 chạm chống lộ PII."""
    code_norm = (order_code or "").strip().upper()
    phone_norm = re.sub(r"\D", "", phone or "")
    msg = f"{code_norm}|{phone_norm}".encode("utf-8")
    return hmac.new(_track_secret().encode("utf-8"), msg, hashlib.sha256).hexdigest()[:16]


def verify_order_track_token(order_code: str, phone: str, token: str | None) -> bool:
    """Kiểm tra token link theo dõi đơn theo thời gian hằng (constant-time)."""
    if not token or not order_code or not phone:
        return False
    expected = compute_order_track_token(order_code, phone)
    return hmac.compare_digest(token.strip().lower(), expected.lower())
