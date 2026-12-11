import hashlib
import re
import sys
import uuid
from typing import Optional

from app.core.catalog import PRODUCT_CATALOG
from app.core.database import get_db as _default_get_db
from app.services.chat_extractor import extract_phone


def _get_db():
    pkg = sys.modules.get("app.services.silver_service")
    return getattr(pkg, "get_db", _default_get_db)()


def normalize_or_isolate_phone(
    phone: str,
    external_ref: Optional[str] = None,
    full_name: Optional[str] = None,
) -> str:
    """Chuẩn hóa SĐT về 10 số VN hoặc cách ly SĐT che '*' bằng SHA-1."""
    raw = (phone or "").strip()
    if "*" not in raw:
        clean_vn = extract_phone(raw)
        if clean_vn:
            return clean_vn

    ref_clean = (external_ref or uuid.uuid4().hex).strip().lower()
    ch_tag = "SP" if ref_clean.startswith("shopee") else ("TT" if ref_clean.startswith("tiktok") else "MK")
    name_clean = (full_name or "").strip().lower()
    hash_hex = hashlib.sha1(f"{ref_clean}|{name_clean}|{raw}".encode("utf-8")).hexdigest()[:9].upper()
    digits_tail = re.sub(r"\D", "", raw)[-3:] or "000"
    return f"{ch_tag}*{digits_tail}#{hash_hex}"[:20]


def validate_marketplace_phone(raw_phone: str) -> str:
    """Chuẩn hóa SĐT sàn TMĐT: cho qua SĐT bị che '*' (<=20 ký tự) hoặc 10 số VN."""
    cleaned = (raw_phone or "").strip()
    if not cleaned:
        raise ValueError("Thiếu số điện thoại giao hàng hợp lệ")
    if "*" in cleaned:
        if len(cleaned) > 20 or not re.search(r"\d", cleaned):
            raise ValueError("Số điện thoại bị che không hợp lệ (tối đa 20 ký tự và có chứa chữ số)")
        return cleaned
    phone = extract_phone(cleaned)
    if phone is None:
        raise ValueError("Thiếu số điện thoại giao hàng hợp lệ")
    return phone


def resolve_standard_sku(source_channel: str, source_sku: str, cur=None) -> str:
    """Quy tắc #2: 'Một sản phẩm - Một mã SKU chuẩn duy nhất'."""
    raw_sku = (source_sku or "").strip()
    if not raw_sku:
        return "AW-HOOD-WWLH-L"
    channel_clean = (source_channel or "landing_page").strip().lower()

    def _lookup_db(db_cur) -> Optional[str]:
        db_cur.execute(
            "SELECT standard_sku FROM sku_mappings WHERE source_channel = %s AND UPPER(source_sku) = UPPER(%s) LIMIT 1;",
            (channel_clean, raw_sku),
        )
        row = db_cur.fetchone()
        return row["standard_sku"] if row else None

    try:
        if cur is not None:
            mapped = _lookup_db(cur)
            if mapped:
                return mapped
        else:
            with _get_db() as new_cur:
                mapped = _lookup_db(new_cur)
                if mapped:
                    return mapped
    except Exception:
        pass

    upper_sku = raw_sku.upper().replace("_", "-")
    for prefix in ("SHOPEE-", "TIKTOK-", "SP-", "TT-"):
        if upper_sku.startswith(prefix):
            candidate = upper_sku[len(prefix):]
            if candidate in PRODUCT_CATALOG:
                return candidate
    return upper_sku if upper_sku in PRODUCT_CATALOG else raw_sku.upper()
