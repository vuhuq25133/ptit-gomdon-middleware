import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

from app.core.config import settings

MARKETPLACE_CHANNELS = ("shopee", "tiktok")


def get_batch_tz():
    try:
        return ZoneInfo(settings.BATCH_TIMEZONE)
    except Exception:
        return timezone(timedelta(hours=7))


def normalize_text(text: Optional[str]) -> str:
    raw = (text or "").replace("đ", "d").replace("Đ", "D")
    no_acc = "".join(ch for ch in unicodedata.normalize("NFD", raw) if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", no_acc.lower()).strip()


def normalize_address_key(address: Optional[str], city: Optional[str]) -> str:
    """Chuẩn hóa địa chỉ (bỏ dấu, gọn dấu câu, bỏ trùng tên tỉnh cuối) để gom kiện (G4)."""
    addr_norm = normalize_text(address)
    city_norm = normalize_text(city)
    if city_norm and addr_norm.endswith(f" {city_norm}"):
        addr_norm = addr_norm[: -(len(city_norm) + 1)].strip()
    return addr_norm


def get_next_cutoff_info(now: Optional[datetime] = None) -> Dict[str, Any]:
    """Tính khung giờ cắt đợt tiếp theo (11:30 / 16:30 / 21:00 VN hoặc chu kỳ demo)."""
    tz = get_batch_tz()
    current = now.astimezone(tz) if now else datetime.now(tz)
    demo_sec = settings.BATCH_DEMO_INTERVAL_SECONDS

    if demo_sec > 0:
        next_epoch = ((int(current.timestamp()) // demo_sec) + 1) * demo_sec
        next_dt = datetime.fromtimestamp(next_epoch, tz=tz)
        mode = "demo_interval"
    else:
        parsed_slots = []
        for slot in settings.BATCH_CUTOFF_TIMES:
            try:
                hh, mm = [int(p) for p in slot.split(":")]
                parsed_slots.append((hh, mm))
            except Exception:
                continue
        parsed_slots = sorted(set(parsed_slots)) or [(11, 30), (16, 30), (21, 0)]
        next_dt = next(
            (current.replace(hour=hh, minute=mm, second=0, microsecond=0)
             for hh, mm in parsed_slots
             if current.replace(hour=hh, minute=mm, second=0, microsecond=0) > current),
            None,
        )
        if next_dt is None:
            hh, mm = parsed_slots[0]
            next_dt = (current + timedelta(days=1)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        mode = "cutoff_schedule"

    return {
        "mode": mode,
        "timezone": settings.BATCH_TIMEZONE,
        "cutoff_times": list(settings.BATCH_CUTOFF_TIMES),
        "demo_interval_seconds": demo_sec,
        "batch_channels": list(settings.BATCH_CHANNELS),
        "next_cutoff_iso": next_dt.isoformat(),
        "next_cutoff_label": next_dt.strftime("%H:%M"),
        "seconds_until_cutoff": max(0, int((next_dt - current).total_seconds())),
    }


def build_consolidation_parcels(
    orders: Sequence[Dict[str, Any]],
    items_by_order_id: Dict[int, List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Nhóm đơn thành kiện theo (customer_id, địa chỉ chuẩn hóa, city) giữ thứ tự FIFO."""
    grouped: Dict[Any, List[Dict[str, Any]]] = {}
    ordered_keys: List[Any] = []

    for ord_row in orders:
        ch = (ord_row.get("source_channel") or "").lower()
        if ch in MARKETPLACE_CHANNELS or not ord_row.get("customer_id"):
            key: Any = ("single", ord_row["id"])
        else:
            key = (
                "group",
                int(ord_row["customer_id"]),
                normalize_address_key(ord_row.get("shipping_address"), ord_row.get("shipping_city")),
                normalize_text(ord_row.get("shipping_city")),
            )
        if key not in grouped:
            grouped[key] = []
            ordered_keys.append(key)
        grouped[key].append(ord_row)

    parcels: List[Dict[str, Any]] = []
    for key in ordered_keys:
        members = grouped[key]
        first = members[0]
        order_ids = [int(m["id"]) for m in members]
        order_codes = [str(m["order_code"]) for m in members]
        channels = list(dict.fromkeys(str(m["source_channel"]).lower() for m in members))
        combined_items = [
            {"sku": it["sku"], "quantity": int(it["quantity"]), "price": float(it["price"])}
            for m in members
            for it in items_by_order_id.get(int(m["id"]), [])
        ]
        notes = [str(m["note"]).strip() for m in members if m.get("note") and str(m["note"]).strip()]
        parcels.append({
            "parcel_key": f"P_{order_ids[0]}_{len(order_ids)}",
            "order_ids": order_ids,
            "order_codes": order_codes,
            "customer_id": first.get("customer_id"),
            "channels": channels,
            "source_channel": channels[0] if len(channels) == 1 else "consolidated",
            "source_order_id": "+".join(order_codes)[:100],
            "customer_name": first["shipping_name"],
            "customer_phone": first["shipping_phone"],
            "shipping_address": first["shipping_address"],
            "shipping_city": first["shipping_city"],
            "note": " | ".join(notes)[:500] if notes else None,
            "items": combined_items,
            "total_amount": sum(float(m.get("total_amount") or 0) for m in members),
        })
    return parcels
