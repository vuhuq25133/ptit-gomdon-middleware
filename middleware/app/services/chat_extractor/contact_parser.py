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
        r"\b(?:nhé|nha|ạ|nhe|nhé shop|nha shop|nhe shop|nha bạn|nhé bạn|nhe bạn)\b.*$",
    ):
        cleaned = re.sub(cp, "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip(" ,.-:;").strip()


def extract_address(text: str, detected_phone: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    """Bóc tách địa chỉ nhận hàng (hỗ trợ cả tiền tố lẫn câu địa chỉ độc lập)."""
    if not text:
        return None, None

    extracted = None
    for prefix in (
        r"(?:đ/c|đc|địa chỉ|dia chi)\s*[:：\-]?\s*",
        r"(?:ship\s*(?:đến|về|qua)|gửi\s*(?:đến|về|qua)|giao\s*(?:đến|về|qua)?)\s*[:：\-]?\s*",
    ):
        m = re.search(prefix + r"([^.;\n]+)", text, re.IGNORECASE)
        if m:
            extracted = m.group(1).strip()
            break

    if not extracted:
        m = re.search(r"\b(?:về|ve)\s+([A-Za-z0-9]+[\w\s,/-]+?)(?=(?:sđt|sdt|phone|nhé|nhe|nha|ạ|$))", text, re.IGNORECASE)
        if m:
            extracted = m.group(1).strip()

    if not extracted and "?" not in text:
        candidate = _clean_address_text(text, detected_phone)
        if extract_city(candidate) and re.search(STREET_HINT_REGEX, candidate, re.IGNORECASE):
            if not _has_product_mention(candidate.lower()):
                extracted = candidate

    if not extracted:
        return None, None

    extracted = _clean_address_text(extracted, detected_phone)
    return (extracted, extract_city(extracted)) if len(extracted) >= 5 else (None, None)
