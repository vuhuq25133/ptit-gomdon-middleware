import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

from app.core.catalog import (
    BASE_PRODUCTS,
    DEFAULT_MODEL_BY_CATEGORY,
    PRODUCT_CATALOG,
    SIZES,
)
from app.services.chat_extractor.constants import (
    CATEGORY_KEYWORDS_MAP,
    PHONE_REGEX,
    is_cancel_or_negative_intent,
)


def _normalize_size_token(raw: str) -> Optional[str]:
    sz = raw.upper()
    if sz == "2XL":
        return "XXL"
    return sz if sz in SIZES else None


def _extract_size_from_clause(clause_lower: str, default_size: Optional[str] = "L") -> Optional[str]:
    """Bóc tách size S/M/L/XL/XXL; trả về default_size (có thể None ở chế độ Delta)."""
    explicit = re.search(r"\b(?:size|sz|cỡ|co)\s*[:\-]?\s*(xxl|2xl|xl|s|m|l)\b", clause_lower)
    if explicit:
        return _normalize_size_token(explicit.group(1))
    bare = re.search(r"\b(xxl|2xl|xl|s|m|l)\b", clause_lower)
    if bare:
        return _normalize_size_token(bare.group(1))
    return default_size


def _extract_quantity_from_clause(clause_lower: str, default_qty: Optional[int] = 1) -> Optional[int]:
    """Bóc tách số lượng; trả về default_qty (có thể None ở chế độ Delta)."""
    cleaned = re.sub(r"\b(?:size|sz|cỡ|co)\s*(?:xxl|2xl|xl|s|m|l|30|31|32)\b", "", clause_lower)
    cleaned = re.sub(PHONE_REGEX, "", cleaned)

    qty_match = re.search(
        r"\b(\d{1,2})\s*(?:áo|ao|cái|cai|chiếc|chiec|quần|quan|bộ|bo|hộp|sp|mẫu|mau|hoodie|shirt|tee|jersey|jacket|longsleeve|windbreaker)\b",
        cleaned,
    )
    if qty_match:
        val = int(qty_match.group(1))
        if 1 <= val <= 50:
            return val

    qty_x = re.search(r"\b[xX×]\s*(\d{1,2})\b|\b(\d{1,2})\s*[xX×]\b", cleaned)
    if qty_x:
        val = int(qty_x.group(1) or qty_x.group(2))
        if 1 <= val <= 50:
            return val

    qty_action = re.search(
        r"(?:đặt|dat|lấy|lay|mua|ship|cho|thêm|them|sửa|sua|đổi|doi|tăng|tang|giảm|giam)\s+(?:(?:mình|minh|em|anh|chị|chi|shop|thành|thanh|lên|len)\s+)?(\d{1,2})\b",
        cleaned,
    )
    if qty_action:
        return max(1, int(qty_action.group(1)))

    leading_qty = re.match(r"^\s*(\d{1,2})\s+(?!(?:size|sz|sđt|sdt|đường|phố|ngõ|quận|phường)\b)[a-zA-ZÀ-ỹ\"]", cleaned)
    if leading_qty:
        val = int(leading_qty.group(1))
        if 1 <= val <= 50:
            return val
    return default_qty


def _strip_vn_accents(text: str) -> str:
    """Bỏ dấu tiếng Việt (giữ đúng chiều dài chuỗi NFC) để khớp từ khóa không dấu trong catalog."""
    nfc = unicodedata.normalize("NFC", text)
    if nfc.isascii():
        return nfc
    out: List[str] = []
    for ch in nfc:
        if ch == "đ":
            out.append("d")
        elif ch == "Đ":
            out.append("D")
        elif ord(ch) < 128:
            out.append(ch)
        else:
            decomp = unicodedata.normalize("NFD", ch)
            base_ch = "".join(c for c in decomp if unicodedata.category(c) != "Mn")
            out.append(base_ch or ch)
    return "".join(out)


def _find_keyword_span(kw_folded: str, text_folded: str) -> Optional[Tuple[int, int]]:
    """Khớp từ khóa theo ranh giới chữ/số không dùng regex (nhanh và tránh 'giao 97' khớp 'ao 97')."""
    if not kw_folded:
        return None
    kw_len = len(kw_folded)
    text_len = len(text_folded)
    start = text_folded.find(kw_folded)
    while start != -1:
        end = start + kw_len
        left_ok = start == 0 or not text_folded[start - 1].isalnum()
        right_ok = end == text_len or not text_folded[end].isalnum()
        if left_ok and right_ok:
            return start, end
        start = text_folded.find(kw_folded, start + 1)
    return None


def _build_folded_product_keywords() -> List[Tuple[Dict[str, Any], str]]:
    """Tiền xử lý toàn bộ từ khóa sản phẩm không dấu và sắp xếp giảm dần theo độ dài."""
    pairs: List[Tuple[Dict[str, Any], str]] = []
    for base in BASE_PRODUCTS:
        all_kws = [base["name"].lower().replace('"', "")] + [k.lower() for k in base.get("keywords", [])]
        seen: set[str] = set()
        for kw in all_kws:
            kw_folded = _strip_vn_accents(kw)
            if kw_folded and kw_folded not in seen:
                seen.add(kw_folded)
                pairs.append((base, kw_folded))
    pairs.sort(key=lambda item: len(item[1]), reverse=True)
    return pairs


_FOLDED_PRODUCT_KEYWORDS: List[Tuple[Dict[str, Any], str]] = _build_folded_product_keywords()


def _has_product_mention(text_lower: str) -> bool:
    if re.search(r"\bAW-[A-Z0-9]+-[A-Z0-9]+\b", text_lower.upper()):
        return True
    text_folded = _strip_vn_accents(text_lower)
    for _, kw_folded in _FOLDED_PRODUCT_KEYWORDS:
        if _find_keyword_span(kw_folded, text_folded) is not None:
            return True
    for _, kw_list in CATEGORY_KEYWORDS_MAP:
        if any(re.search(r"\b" + re.escape(k) + r"\b", text_lower) for k in kw_list):
            return True
    return bool(re.search(r"\b(?:áo|ao)\b", text_lower))


def _build_item(
    sku: str,
    quantity: int,
    base_code: Optional[str] = None,
    size: Optional[str] = None,
    qty_explicit: bool = True,
    is_generic: bool = False,
) -> Dict[str, Any]:
    meta = PRODUCT_CATALOG[sku]
    return {
        "base_code": base_code or sku.rsplit("-", 1)[0],
        "sku": sku,
        "size": size if size is not None else meta.get("size"),
        "name": meta["name"],
        "quantity": quantity,
        "qty_explicit": qty_explicit,
        "is_generic": is_generic,
        "price": meta["price"],
        "unit_price": meta["price"],
    }


def _build_unsized_item(base: Dict[str, Any], quantity: int, qty_explicit: bool, is_generic: bool = False) -> Dict[str, Any]:
    """Tạo item chưa chọn size (sku=None, giữ giá mẫu để hiện preview trên Cột 3)."""
    return {
        "base_code": base["code"],
        "sku": None,
        "size": None,
        "name": f"{base['name']} (Chưa chọn size)",
        "quantity": quantity,
        "qty_explicit": qty_explicit,
        "is_generic": is_generic,
        "price": base["price"],
        "unit_price": base["price"],
    }


def _find_base_by_code(code: str) -> Optional[Dict[str, Any]]:
    return next((b for b in BASE_PRODUCTS if b["code"] == code), None)


def _match_product_base(clause: str, clause_lower: str) -> Tuple[Optional[str], Optional[str], bool, Optional[str]]:
    """Trả về (base_code, explicit_sku_with_size, is_generic, matched_keyword) nếu khớp sản phẩm."""
    sku_direct = re.search(r"\b(AW-[A-Z0-9]+-[A-Z0-9]+(?:-(?:XXL|XL|S|M|L))?)\b", clause.upper())
    if sku_direct:
        raw_code = sku_direct.group(1)
        if raw_code in PRODUCT_CATALOG:
            return raw_code.rsplit("-", 1)[0], raw_code, False, raw_code.lower()
        if _find_base_by_code(raw_code):
            return raw_code, None, False, raw_code.lower()

    clause_folded = _strip_vn_accents(clause_lower)
    for base, kw_folded in _FOLDED_PRODUCT_KEYWORDS:
        if _find_keyword_span(kw_folded, clause_folded) is not None:
            return str(base["code"]), None, False, kw_folded

    for cat_key, kw_list in CATEGORY_KEYWORDS_MAP:
        if any(re.search(r"\b" + re.escape(k) + r"\b", clause_lower) for k in kw_list):
            return DEFAULT_MODEL_BY_CATEGORY[cat_key], None, False, None

    if re.search(r"\b(?:áo|ao)\b", clause_lower):
        return DEFAULT_MODEL_BY_CATEGORY["shirt"], None, True, None
    return None, None, False, None


def _mask_matched_keyword(text_lower: str, matched_kw: Optional[str]) -> str:
    """Che đoạn tên mẫu sản phẩm đã khớp (kể cả khi khớp không dấu) trước khi tách số lượng."""
    if not matched_kw:
        return text_lower
    nfc_lower = unicodedata.normalize("NFC", text_lower)
    folded = _strip_vn_accents(nfc_lower)
    span = _find_keyword_span(_strip_vn_accents(matched_kw), folded)
    if span is not None:
        return nfc_lower[: span[0]] + " sản_phẩm " + nfc_lower[span[1] :]
    return nfc_lower.replace(matched_kw, " sản_phẩm ")


def _extract_single_clause_item(clause: str, require_explicit_size: bool = False) -> Optional[Dict[str, Any]]:
    """Bóc tách 1 dòng sản phẩm từ 1 mệnh đề con."""
    clause_lower = clause.lower().strip()
    if not clause_lower or is_cancel_or_negative_intent(clause_lower):
        return None
    if re.match(r"^(?:đ/c|đc|dc|địa chỉ|dia chi|sđt|sdt)\b", clause_lower) and not _has_product_mention(clause_lower):
        return None

    product_part = re.split(
        r"\b(?:đ/c|đc|dc|địa chỉ|dia chi|giao\s+(?:đến|về|qua|den|ve)?|ship\s+(?:đến|về|qua|den|ve)|về\s+\d|ve\s+\d)\b|,\s*ship\s+\d",
        clause, maxsplit=1, flags=re.IGNORECASE,
    )[0]
    product_lower = product_part.lower().strip() or clause_lower

    base_code, direct_sku, is_generic, matched_kw = _match_product_base(product_part, product_lower)
    if not base_code:
        return None

    # Loại tên mẫu sản phẩm (VD: "wow 97 jersey", "walker 8 hockey", "áo 97") trước khi tách số lượng để tránh nhầm số hiệu mẫu thành SL
    qty_scope = _mask_matched_keyword(product_lower, matched_kw)
    raw_qty = _extract_quantity_from_clause(qty_scope, default_qty=None)
    qty = raw_qty if raw_qty is not None else 1
    qty_explicit = raw_qty is not None

    if direct_sku:
        return _build_item(direct_sku, qty, base_code=base_code, qty_explicit=qty_explicit, is_generic=False)

    size = _extract_size_from_clause(product_lower, default_size=None if require_explicit_size else "L")
    if size and f"{base_code}-{size}" in PRODUCT_CATALOG:
        return _build_item(f"{base_code}-{size}", qty, base_code=base_code, size=size, qty_explicit=qty_explicit, is_generic=is_generic)

    base = _find_base_by_code(base_code)
    return _build_unsized_item(base, qty, qty_explicit=qty_explicit, is_generic=is_generic) if base else None


def extract_items(text: str, require_explicit_size: bool = False) -> List[Dict[str, Any]]:
    """Bóc tách danh sách sản phẩm (hỗ trợ nhiều mặt hàng trong 1 câu chat)."""
    if not text or is_cancel_or_negative_intent(text):
        return []

    clauses = re.split(r"\s+(?:và|va|với|voi|kèm|kem|\+)\s+|;|\n", text)
    extracted_list: List[Dict[str, Any]] = []
    for clause in clauses:
        item = _extract_single_clause_item(clause, require_explicit_size=require_explicit_size)
        if not item:
            continue
        existing = next(
            (x for x in extracted_list if x["base_code"] == item["base_code"] and x["size"] == item["size"]),
            None,
        )
        if existing:
            existing["quantity"] += item["quantity"]
        else:
            extracted_list.append(item)
    return extracted_list


def _extract_standalone_size(text: str, has_address: bool = False) -> Optional[str]:
    """Bóc tách size rời (VD: 'size XL', 'sz M nha', 'XL')."""
    t = text.lower().strip()
    if "?" in t:
        return None
    explicit = re.search(r"\b(?:size|sz|cỡ|co)\s*[:\-]?\s*(xxl|2xl|xl|s|m|l)\b", t)
    if explicit:
        return _normalize_size_token(explicit.group(1))
    if not has_address and len(re.findall(r"[a-zA-Z0-9À-ỹ]+", t)) <= 4:
        bare = re.search(r"\b(xxl|2xl|xl|s|m|l)\b", t)
        if bare:
            return _normalize_size_token(bare.group(1))
    return None


def _extract_standalone_qty(text: str, has_phone: bool, has_address: bool) -> Optional[int]:
    """Bóc tách số lượng rời (VD: '2 cái', 'x2', '2')."""
    if has_phone or has_address or "?" in text:
        return None
    t = text.lower().strip()
    qty = _extract_quantity_from_clause(t, default_qty=None)
    if qty is not None:
        return qty
    bare = re.match(r"^\s*(\d{1,2})\s*(?:nhé|nha|nhe|ạ|a)?\s*$", t)
    if bare and 1 <= int(bare.group(1)) <= 50:
        return int(bare.group(1))
    return None
