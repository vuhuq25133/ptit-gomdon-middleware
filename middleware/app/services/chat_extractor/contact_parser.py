import re
from typing import Optional, Tuple

from app.services.chat_extractor.constants import PHONE_REGEX, PROVINCES, STREET_HINT_REGEX
from app.services.chat_extractor.item_parser import _has_product_mention


def extract_phone(text: str) -> Optional[str]:
    """Bóc tách và chuẩn hóa SĐT di động Việt Nam về 10 chữ số."""
    if not text:
        return None
    matches = re.findall(PHONE_REGEX, text)
    if not matches:
        return None
    digits = re.sub(r"\D", "", matches[0])
    if digits.startswith("84") and len(digits) == 11:
        digits = "0" + digits[2:]
    return digits if (len(digits) == 10 and digits.startswith(("03", "05", "07", "08", "09"))) else None


def extract_city(address_text: str) -> Optional[str]:
    """Nhận diện Tỉnh/Thành phố theo danh mục 34 đơn vị hành chính."""
    if not address_text:
        return None
    text_lower = address_text.lower()
    for standard_name, aliases in PROVINCES:
        for alias in aliases:
            if re.search(r"\b" + re.escape(alias) + r"\b", text_lower):
                return standard_name
    return None


def _clean_address_text(raw: str, detected_phone: Optional[str] = None) -> str:
    cleaned = raw.replace(detected_phone, "") if detected_phone else raw
    cleaned = re.sub(PHONE_REGEX, "", cleaned)
    for cp in (
        r"(?:sđt|sdt|số|phone|đt|tel)\s*[:：\-]?\s*\d*",
        r"(?:,\s*|\s+)\b(?:giúp|giup|hộ|ho|cho)\s+(?:mình|minh|em|anh|chị|chi)(?:\s+(?:nhé|nha|nhe|ạ|với|voi))?\s*[!.?]*$",
        r"(?:,\s*|\s+)\b(?:nhé|nha|ạ|nhe)(?:\s+(?:shop|bạn|ban|em|anh|chị|chi|ad|ơi|oi))?\s*[!.?]*$",
    ):
        cleaned = re.sub(cp, "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip(" ,.-:;").strip()


def _strip_city_from_address(address: str, city: Optional[str]) -> str:
    """Xóa tên Tỉnh/Thành phố lặp ở cuối Địa chỉ chi tiết khi đã nhận diện sang trường Tỉnh/Thành phố."""
    if not address or not city:
        return address
    aliases = next((als for name, als in PROVINCES if name == city), None)
    if not aliases:
        return address

    for alias in sorted(aliases, key=len, reverse=True):
        pattern = (
            r"(?:[\s,\-]+(?:tp\.?|thành phố|thanh pho|tỉnh|tinh)\s*|\s*,\s*|\s+)"
            + re.escape(alias)
            + r"\s*$"
        )
        updated, count = re.subn(pattern, "", address, count=1, flags=re.IGNORECASE)
        if count > 0:
            cleaned = updated.strip(" ,.-:;").strip()
            return cleaned if len(cleaned) >= 3 else address
    return address


def extract_address(text: str, detected_phone: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    """Bóc tách địa chỉ nhận hàng, nhận diện Tỉnh/TP và bỏ phần tỉnh/thành lặp khỏi địa chỉ chi tiết."""
    if not text:
        return None, None
    if "?" in text and not detected_phone:
        return None, None

    extracted = None
    for prefix in (
        r"\b(?:đ/c|đc|dc|địa chỉ|dia chi)\s*[:：\-]?\s*",
        r"\b(?:ship\s+(?:đến|về|qua|den|ve)|gửi\s+(?:đến|về|qua|den|ve)|giao\s*(?:đến|về|qua|den|ve)?)\s*[:：\-]?\s*",
        r"\b(?:mình|minh|em|anh|chị|chi|nhà|nha)\s+(?:ở|o)\s+",
    ):
        m = re.search(prefix + r"([^;\n]+)", text, re.IGNORECASE)
        if m:
            extracted = m.group(1).strip()
            break

    if not extracted:
        m = re.search(
            r"\b(?:về|ve)\s+([A-Za-z0-9À-ỹ]+[\w\s,./-]+?)(?=(?:\b(?:sđt|sdt|phone|nhé|nhe|nha|ạ)\b|$))",
            text,
            re.IGNORECASE,
        )
        if m:
            extracted = m.group(1).strip()

    if not extracted:
        m = re.search(r"\bship\s+(\d+[A-Za-z0-9/]*\s+[^;\n]+)", text, re.IGNORECASE)
        if m:
            cand = _clean_address_text(m.group(1), detected_phone)
            if not _has_product_mention(cand.lower()):
                extracted = cand

    if not extracted and "?" not in text:
        candidate = _clean_address_text(text, detected_phone)
        if extract_city(candidate):
            has_hint = bool(re.search(STREET_HINT_REGEX, candidate, re.IGNORECASE))
            # Chấp nhận cả địa chỉ trần dạng "thiên lôi, hải phòng" (có dấu phẩy + tỉnh/TP, không dính sản phẩm)
            is_plain_city_addr = ("," in candidate) and not _has_product_mention(candidate.lower())
            if (has_hint or is_plain_city_addr) and not _has_product_mention(candidate.lower()):
                extracted = candidate
            elif has_hint:
                # Hỗ trợ câu gộp đặt hàng + địa chỉ ngăn bằng dấu phẩy: "1 áo X size L, 55 Cách Mạng Tháng 8, Q3, TPHCM"
                parts = [p.strip() for p in text.split(",") if p.strip()]
                for idx, part in enumerate(parts):
                    if re.search(STREET_HINT_REGEX, part, re.IGNORECASE) and not _has_product_mention(part.lower()):
                        joined = _clean_address_text(", ".join(parts[idx:]), detected_phone)
                        if extract_city(joined):
                            extracted = joined
                            break

    if not extracted:
        return None, None

    extracted = _clean_address_text(extracted, detected_phone)
    if len(extracted) < 5:
        return None, None
    city = extract_city(extracted)
    detail_address = _strip_city_from_address(extracted, city)
    return (detail_address, city) if len(detail_address) >= 3 else (None, None)
