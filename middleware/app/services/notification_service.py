import json
import re
import unicodedata
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Sequence
from app.core.config import settings
from app.core.database import get_db
from app.core.rabbitmq_client import publish_notification_event


def _strip_accents(text: str) -> str:
    s = (text or "").replace("đ", "d").replace("Đ", "D")
    return "".join(ch for ch in unicodedata.normalize("NFD", s) if unicodedata.category(ch) != "Mn")


def format_address_line(shipping_address: Optional[str], shipping_city: Optional[str]) -> str:
    """Ghép địa chỉ giao hàng và tránh lặp tên tỉnh/thành phố (VD: Đà Nẵng, Đà Nẵng)."""
    addr = (shipping_address or "").strip()
    city = (shipping_city or "").strip()
    if addr.lower().startswith("chưa rõ"):
        addr = ""
    if city.lower().startswith("chưa rõ"):
        city = ""
    if not addr:
        return city
    if not city:
        return addr
    if _strip_accents(city).lower() in _strip_accents(addr).lower():
        return addr
    return f"{addr}, {city}"


def build_tracking_message(
    order_codes: Sequence[str],
    total_amount: float,
    tracking_code: str,
    shipping_address: Optional[str] = None,
    shipping_city: Optional[str] = None,
) -> str:
    """Soạn tin nhắn báo bàn giao VietShip kèm mã vận đơn (hỗ trợ đơn lẻ hoặc kiện gộp nhiều đơn)."""
    codes = [c for c in order_codes if c]
    formatted_total = f"{round(float(total_amount or 0)):,}".replace(",", ".")
    addr_line = format_address_line(shipping_address, shipping_city)

    if len(codes) > 1:
        header = (
            f"Shop đã gộp {len(codes)} đơn hàng ({', '.join(codes)}) chung 1 kiện vận chuyển "
            f"(Tổng: {formatted_total}đ) và bàn giao VietShip."
        )
        track_line = f"Mã vận đơn chung: {tracking_code}"
    else:
        code_str = codes[0] if codes else ""
        header = f"Shop đã xác nhận đơn hàng {code_str} ({formatted_total}đ) và bàn giao đơn vị vận chuyển."
        track_line = f"Mã vận đơn: {tracking_code}"

    lines = [header, track_line]
    if addr_line:
        lines.append(f"Giao đến: {addr_line}")
    lines.append("Cảm ơn bạn đã ủng hộ shop!")
    return "\n".join(lines)


def build_status_update_message(
    order_codes: Sequence[str],
    tracking_code: str,
    new_status: str,
    note: Optional[str] = None,
) -> str:
    """Soạn tin nhắn cập nhật trạng thái vận chuyển từ VietShip (hỗ trợ đơn lẻ và kiện gộp)."""
    codes = [c for c in order_codes if c]
    if len(codes) > 1:
        subject = f"Kiện gộp {len(codes)} đơn hàng ({', '.join(codes)})"
    elif len(codes) == 1:
        subject = f"Đơn hàng {codes[0]}"
    else:
        subject = "Đơn hàng của bạn"

    status_key = (new_status or "").strip().lower()
    if status_key == "packed":
        body = f"{subject} đã được VietShip đóng gói xong và sẵn sàng bàn giao giao hàng."
    elif status_key == "shipping":
        body = f"{subject} đang trên đường giao đến bạn. Vui lòng chú ý điện thoại nhận hàng."
    elif status_key == "delivered":
        body = f"{subject} đã giao thành công. Cảm ơn bạn đã mua sắm tại AW Store!"
    elif status_key == "returned":
        body = f"{subject} đã được hoàn về kho theo cập nhật từ VietShip. Nếu cần hỗ trợ giao lại, vui lòng nhắn cho shop."
    else:
        body = f"{subject} vừa được VietShip cập nhật trạng thái: {status_key}."

    lines = [body, f"Mã vận đơn: {tracking_code}"]
    clean_note = (note or "").strip()
    if clean_note:
        lines.append(f"Ghi chú: {clean_note}")
    return "\n".join(lines)


def dispatch_channel_message(channel: str, recipient_id: str, text: str) -> Dict[str, Any]:
    """Gửi tin nhắn thật ra Facebook Send API hoặc Zalo Bridge (bỏ qua gọi ngoài nếu là mã demo)."""
    clean_text = (text or "").strip()
    clean_recipient = str(recipient_id or "").strip()
    if not clean_recipient or not clean_text:
        return {"delivered": False, "retryable": False, "reason": "missing_recipient_or_text"}

    # Mã định danh demo/giả lập (VD: FB_HDA_DEMO05, ZALO_HDA_DEMO06, PSID_...) không phải UID số thật -> lưu thẳng DB, không đẩy DLQ
    if not re.fullmatch(r"\d+", clean_recipient):
        return {"delivered": False, "retryable": False, "reason": "demo_recipient_id"}

    if channel == "facebook":
        token = settings.FB_PAGE_ACCESS_TOKEN
        if not token or token == "your_fb_page_access_token":
            return {"delivered": False, "retryable": False, "reason": "missing_fb_token"}
        url = f"https://graph.facebook.com/v20.0/me/messages?access_token={token}"
        body = json.dumps({"recipient": {"id": recipient_id}, "message": {"text": clean_text}}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                data = json.loads(resp.read().decode("utf-8") or "{}")
                return {"delivered": 200 <= resp.getcode() < 300 and not data.get("error"), "retryable": False, "provider": "facebook", "response": data}
        except urllib.error.HTTPError as err:
            return {"delivered": False, "retryable": err.code in (429, 500, 502, 503, 504), "provider": "facebook", "http_status": err.code, "error": str(err)}
        except Exception as exc:
            return {"delivered": False, "retryable": True, "provider": "facebook", "error": str(exc)}

    if channel == "zalo":
        url = settings.ZALO_BRIDGE_URL
        body = json.dumps({"recipient_id": recipient_id, "text": clean_text}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                data = json.loads(resp.read().decode("utf-8") or "{}")
                return {"delivered": bool(data.get("success")), "retryable": False, "provider": "zalo", "response": data}
        except urllib.error.HTTPError as err:
            return {"delivered": False, "retryable": err.code in (429, 500, 502, 503, 504), "provider": "zalo", "http_status": err.code, "error": str(err)}
        except Exception as exc:
            return {"delivered": False, "retryable": False, "provider": "zalo", "error": str(exc)}

    return {"delivered": False, "retryable": False, "reason": f"unsupported_channel_{channel}"}


def find_target_conversation(customer_id: int, channels: Sequence[str] = ("facebook", "zalo")) -> Optional[Dict[str, Any]]:
    """Chọn hội thoại FB/Zalo tương tác gần nhất của khách để gửi 1 tin báo mã vận đơn duy nhất."""
    ch_list = [c for c in channels if c in ("facebook", "zalo")]
    if not customer_id or not ch_list:
        return None
    with get_db() as cur:
        cur.execute(
            """
            SELECT c.id, c.channel, c.channel_conversation_id
            FROM conversations c
            LEFT JOIN LATERAL (
                SELECT MAX(m.created_at) AS last_at
                FROM messages m
                WHERE m.conversation_id = c.id
            ) lm ON true
            WHERE c.customer_id = %s AND c.channel = ANY(%s)
            ORDER BY COALESCE(lm.last_at, c.created_at) DESC, c.id DESC
            LIMIT 1;
            """,
            (customer_id, ch_list),
        )
        row = cur.fetchone()
        return dict(row) if row else None


def send_tracking_notification(payload: Dict[str, Any], raise_on_retryable: bool = False) -> Dict[str, Any]:
    """Lưu tin báo mã vận đơn (idempotent theo tracking_code) và gửi về kênh chat khách."""
    customer_id = payload.get("customer_id")
    tracking_code = (payload.get("tracking_code") or "").strip()
    order_codes: List[str] = list(payload.get("order_codes") or [])
    channels = [c for c in (payload.get("channels") or ["facebook", "zalo"]) if c in ("facebook", "zalo")]
    if not customer_id or not tracking_code or not channels:
        return {"notified": False, "reason": "no_chat_channel_or_missing_params"}

    conv = find_target_conversation(int(customer_id), channels)
    if not conv:
        return {"notified": False, "reason": "conversation_not_found"}

    dedup_key = payload.get("dedup_key") or f"NOTIFY_TRACK_{tracking_code}"
    text = payload.get("content") or build_tracking_message(
        order_codes=order_codes,
        total_amount=float(payload.get("total_amount") or 0),
        tracking_code=tracking_code,
        shipping_address=payload.get("shipping_address"),
        shipping_city=payload.get("shipping_city"),
    )

    # Kiểm tra trùng khóa idempotent trước khi gọi kênh ngoài
    with get_db() as cur:
        cur.execute(
            "SELECT id FROM messages WHERE conversation_id = %s AND external_message_id = %s LIMIT 1;",
            (conv["id"], dedup_key),
        )
        if cur.fetchone():
            return {"notified": False, "duplicate_prevented": True, "conversation_id": conv["id"]}

    dispatch = dispatch_channel_message(conv["channel"], conv["channel_conversation_id"], text)
    if raise_on_retryable and dispatch.get("retryable"):
        raise RuntimeError(f"Lỗi tạm thời khi gửi báo vận đơn {tracking_code}: {dispatch.get('error')}")

    with get_db() as cur:
        cur.execute(
            """
            INSERT INTO messages (conversation_id, sender_type, content, has_extracted_order, external_message_id, created_at)
            VALUES (%s, 'shop', %s, FALSE, %s, NOW())
            ON CONFLICT (conversation_id, external_message_id) DO NOTHING
            RETURNING id;
            """,
            (conv["id"], text, dedup_key),
        )
        inserted = cur.fetchone()
        if not inserted:
            return {"notified": False, "duplicate_prevented": True, "conversation_id": conv["id"]}

    print(
        f"   [NOTIFY FIFO] {conv['channel'].upper()} conv #{conv['id']} | "
        f"{tracking_code} ({','.join(order_codes)}) | delivered={dispatch.get('delivered')}"
    )
    return {
        "notified": True,
        "delivered": bool(dispatch.get("delivered")),
        "conversation_id": conv["id"],
        "channel": conv["channel"],
        "message_id": inserted["id"],
        "dispatch": dispatch,
    }


def enqueue_tracking_notification(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Đẩy sự kiện báo vận đơn vào hàng đợi FIFO RabbitMQ (fallback gửi trực tiếp nếu mất RabbitMQ)."""
    try:
        publish_notification_event(payload)
        return {"queued": True, "mode": "rabbitmq_fifo", "tracking_code": payload.get("tracking_code")}
    except Exception as exc:
        print(f"   [NOTIFY FALLBACK] Khong the day RabbitMQ ({exc}), gui truc tiep...")
        res = send_tracking_notification(payload, raise_on_retryable=False)
        return {"queued": False, "mode": "direct_fallback", **res}
