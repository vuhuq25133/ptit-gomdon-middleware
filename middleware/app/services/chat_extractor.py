import re
from typing import Dict, Any, List, Optional, Tuple
from app.core.catalog import (
    PRODUCT_CATALOG,
    BASE_PRODUCTS,
    DEFAULT_MODEL_BY_CATEGORY,
    SIZES,
)

# Danh mục 34 tỉnh/thành phố Việt Nam sau sáp nhập
PROVINCES = [
    ("Hà Nội", ["hà nội", "ha noi", "hn"]),
    ("Hồ Chí Minh", ["hồ chí minh", "hcm", "tp hcm", "tp.hcm", "tphcm", "sài gòn", "sai gon", "bình dương", "binh duong", "bà rịa", "ba ria", "vũng tàu", "vung tau"]),
    ("Hải Phòng", ["hải phòng", "hai phong", "hp", "hải dương", "hai duong"]),
    ("Đà Nẵng", ["đà nẵng", "da nang", "đn", "dn", "quảng nam", "quang nam"]),
    ("Cần Thơ", ["cần thơ", "can tho", "sóc trăng", "soc trang", "hậu giang", "hau giang"]),
    ("Huế", ["thừa thiên huế", "thua thien hue", "huế", "hue"]),
    ("An Giang", ["an giang", "kiên giang", "kien giang", "phú quốc", "phu quoc"]),
    ("Bắc Ninh", ["bắc ninh", "bac ninh", "bắc giang", "bac giang"]),
    ("Cà Mau", ["cà mau", "ca mau", "bạc liêu", "bac lieu"]),
    ("Cao Bằng", ["cao bằng", "cao bang"]),
    ("Điện Biên", ["điện biên", "dien bien"]),
    ("Đắk Lắk", ["đắk lắk", "dak lak", "đắc lắc", "dac lac", "phú yên", "phu yen"]),
    ("Đồng Nai", ["đồng nai", "dong nai", "bình phước", "binh phuoc"]),
    ("Đồng Tháp", ["đồng tháp", "dong thap", "tiền giang", "tien giang", "mỹ tho", "my tho"]),
    ("Gia Lai", ["gia lai", "bình định", "binh dinh", "quy nhơn", "quy nhon"]),
    ("Hà Tĩnh", ["hà tĩnh", "ha tinh"]),
    ("Hưng Yên", ["hưng yên", "hung yen", "thái bình", "thai binh"]),
    ("Khánh Hòa", ["khánh hòa", "khanh hoa", "nha trang", "ninh thuận", "ninh thuan", "phan rang"]),
    ("Lai Châu", ["lai châu", "lai chau"]),
    ("Lạng Sơn", ["lạng sơn", "lang son"]),
    ("Lào Cai", ["lào cai", "lao cai", "sa pa", "sapa", "yên bái", "yen bai"]),
    ("Lâm Đồng", ["lâm đồng", "lam dong", "đà lạt", "da lat", "đắk nông", "dak nong", "bình thuận", "binh thuận", "binh thuan", "phan thiết", "phan thiet"]),
    ("Nghệ An", ["nghệ an", "nghe an", "vinh"]),
    ("Ninh Bình", ["ninh bình", "ninh binh", "hà nam", "ha nam", "nam định", "nam dinh"]),
    ("Phú Thọ", ["phú thọ", "phu tho", "vĩnh phúc", "vinh phuc", "hòa bình", "hoa binh"]),
    ("Quảng Ngãi", ["quảng ngãi", "quang ngai", "kon tum", "kontum"]),
    ("Quảng Ninh", ["quảng ninh", "quang ninh", "hạ long", "ha long"]),
    ("Quảng Trị", ["quảng trị", "quang tri", "quảng bình", "quang binh", "đồng hới", "dong hoi"]),
    ("Sơn La", ["sơn la", "son la", "mộc châu", "moc chau"]),
    ("Tây Ninh", ["tây ninh", "tay ninh", "long an", "tân an", "tan an"]),
    ("Thái Nguyên", ["thái nguyên", "thai nguyen", "bắc kạn", "bac kan", "bắc cạn"]),
    ("Thanh Hóa", ["thanh hóa", "thanh hoa"]),
    ("Tuyên Quang", ["tuyên quang", "tuyen quang", "hà giang", "ha giang"]),
    ("Vĩnh Long", ["vĩnh long", "vinh long", "bến tre", "ben tre", "trà vinh", "tra vinh"]),
]

CANCEL_PATTERNS = [
    r"\b(?:không|khong|ko|k)\s+(?:mua|lấy|lay|đặt|dat|chốt|chot)\b",
    r"\b(?:hủy|huy)\s*(?:đơn|don|hàng|hang)?\b",
    r"\bthôi\s+(?:không|khong|ko)\b",
]

INQUIRY_MARKERS = (
    "bao nhiêu", "bao nhieu", "mấy tiền", "may tien", "giá sao", "gia sao",
    "còn không", "con khong", "còn hàng", "con hang", "còn size", "con size",
    "form rộng", "form rong", "mặc vừa", "mac vua", "tư vấn", "tu van",
)
BUY_MARKERS = (
    "lấy ", "lay ", "đặt ", "dat ", "mua ", "ship ",
    "gửi ", "gui ", "giao ", "chốt ", "chot ", "thêm ", "them ",
)
ADD_ITEM_PATTERNS = [
    r"\b(?:lấy|lay|mua|đặt|dat|cho|gửi|gui|ship|bỏ|bo)?\s*(?:thêm|them|kèm|kem|cộng thêm|cong them)\b",
]
MODIFY_ITEM_PATTERNS = [
    r"\b(?:đổi|doi|sửa|sua|thay|chuyển|chuyen)\b(?:\s+(?:lại|lai|sang|qua|thành|thanh|bằng|bang))?",
]

CATEGORY_KEYWORDS_MAP = [
    ("hoodie", ["hoodie", "áo nỉ", "ao ni", "áo mũ", "ao mu"]),
    ("longsleeve", ["longsleeve", "long sleeve", "dài tay", "dai tay", "tay dài", "tay dai"]),
    ("jacket", ["jacket", "windbreaker", "áo khoác", "ao khoac", "áo gió", "ao gio"]),
    ("shirt", ["t-shirt", "tshirt", "tee", "jersey", "áo thun", "ao thun", "áo phông", "ao phong", "shirt"]),
]

PHONE_REGEX = r"(?:(?:\+84|84|0)[\s.-]?[35789])(?:[\s.-]?\d){8}\b"
STREET_HINT_REGEX = r"(?:^\s*\d+[A-Za-z0-9/]*\s+[A-Za-zÀ-ỹ]|\b(?:đường|duong|phố|pho|ngõ|ngo|ngách|ngach|quận|quan|phường|phuong|huyện|huyen|xã|xa|tổ|chung cư|chung cu|tòa|toa|số nhà|so nha|khu|ấp|thôn)\b)"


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
    if len(digits) == 10 and digits.startswith(("03", "05", "07", "08", "09")):
        return digits
    return None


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

    # Hỗ trợ khách nhắn riêng địa chỉ không có tiền tố (VD: "45 Lê Duẩn, Đà Nẵng")
    if not extracted and "?" not in text:
        candidate = _clean_address_text(text, detected_phone)
        if extract_city(candidate) and re.search(STREET_HINT_REGEX, candidate, re.IGNORECASE):
            if not _has_product_mention(candidate.lower()):
                extracted = candidate

    if not extracted:
        return None, None

    extracted = _clean_address_text(extracted, detected_phone)
    if len(extracted) < 5:
        return None, None

    return extracted, extract_city(extracted)


def is_cancel_or_negative_intent(text: str) -> bool:
    """Kiểm tra ý định hủy đơn hoặc từ chối mua."""
    if not text:
        return False
    t = text.lower()
    return any(re.search(pat, t) for pat in CANCEL_PATTERNS)


def is_pure_inquiry(text: str) -> bool:
    """Nhận diện câu hỏi tư vấn thuần túy để không tạo nhầm đơn."""
    if not text:
        return False
    t = text.lower().strip()
    if "?" in t:
        return True
    return any(m in t for m in INQUIRY_MARKERS) and not any(b in t for b in BUY_MARKERS)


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
        return max(1, int(qty_match.group(1)))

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


def _has_product_mention(text_lower: str) -> bool:
    if re.search(r"\bAW-[A-Z0-9]+-[A-Z0-9]+\b", text_lower.upper()):
        return True
    for base in BASE_PRODUCTS:
        kws = [base["name"].lower().replace('"', "")] + [k.lower() for k in base.get("keywords", [])]
        if any(kw in text_lower for kw in kws):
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
    derived_base = base_code or sku.rsplit("-", 1)[0]
    derived_size = size if size is not None else meta.get("size")
    return {
        "base_code": derived_base,
        "sku": sku,
        "size": derived_size,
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


def _match_product_base(clause: str, clause_lower: str) -> Tuple[Optional[str], Optional[str], bool]:
    """Trả về (base_code, explicit_sku_with_size, is_generic) nếu khớp sản phẩm."""
    sku_direct = re.search(r"\b(AW-[A-Z0-9]+-[A-Z0-9]+(?:-(?:XXL|XL|S|M|L))?)\b", clause.upper())
    if sku_direct:
        raw_code = sku_direct.group(1)
        if raw_code in PRODUCT_CATALOG:
            return raw_code.rsplit("-", 1)[0], raw_code, False
        if _find_base_by_code(raw_code):
            return raw_code, None, False

    best_base, best_len = None, 0
    for base in BASE_PRODUCTS:
        all_kws = [base["name"].lower().replace('"', "")] + [k.lower() for k in base.get("keywords", [])]
        for kw in all_kws:
            if kw in clause_lower and len(kw) > best_len:
                best_base, best_len = base, len(kw)
    if best_base:
        return best_base["code"], None, False

    for cat_key, kw_list in CATEGORY_KEYWORDS_MAP:
        if any(re.search(r"\b" + re.escape(k) + r"\b", clause_lower) for k in kw_list):
            return DEFAULT_MODEL_BY_CATEGORY[cat_key], None, False

    if re.search(r"\b(?:áo|ao)\b", clause_lower):
        return DEFAULT_MODEL_BY_CATEGORY["shirt"], None, True

    return None, None, False


def _extract_single_clause_item(clause: str, require_explicit_size: bool = False) -> Optional[Dict[str, Any]]:
    """Bóc tách 1 dòng sản phẩm từ 1 mệnh đề con."""
    clause_lower = clause.lower().strip()
    if not clause_lower or is_cancel_or_negative_intent(clause_lower):
        return None

    # Bỏ qua mệnh đề thuần địa chỉ nếu không nhắc sản phẩm rõ ràng
    if re.match(r"^(?:đ/c|đc|địa chỉ|dia chi|sđt|sdt)\b", clause_lower):
        return None

    # Cắt bỏ đoạn địa chỉ phía sau trước khi bắt size/SL để tránh nhầm số nhà
    product_part = re.split(r"\b(?:đ/c|đc|địa chỉ|dia chi|giao\s+(?:đến|về|qua)?|ship\s+(?:đến|về|qua)|về\s+\d)\b", clause, maxsplit=1, flags=re.IGNORECASE)[0]
    product_lower = product_part.lower().strip() or clause_lower

    base_code, direct_sku, is_generic = _match_product_base(product_part, product_lower)
    if not base_code:
        return None

    raw_qty = _extract_quantity_from_clause(product_lower, default_qty=None)
    qty = raw_qty if raw_qty is not None else 1
    qty_explicit = raw_qty is not None

    if direct_sku:
        return _build_item(direct_sku, qty, base_code=base_code, qty_explicit=qty_explicit, is_generic=False)

    size = _extract_size_from_clause(product_lower, default_size=None if require_explicit_size else "L")
    if size:
        full_sku = f"{base_code}-{size}"
        if full_sku in PRODUCT_CATALOG:
            return _build_item(full_sku, qty, base_code=base_code, size=size, qty_explicit=qty_explicit, is_generic=is_generic)

    base = _find_base_by_code(base_code)
    if base:
        return _build_unsized_item(base, qty, qty_explicit=qty_explicit, is_generic=is_generic)
    return None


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
    """Bóc tách size rời khi khách chỉ nhắn riêng size (VD: 'size XL', 'sz M nha', 'XL')."""
    t = text.lower().strip()
    if "?" in t:
        return None
    explicit = re.search(r"\b(?:size|sz|cỡ|co)\s*[:\-]?\s*(xxl|2xl|xl|s|m|l)\b", t)
    if explicit:
        return _normalize_size_token(explicit.group(1))
    if not has_address:
        words = re.findall(r"[a-zA-Z0-9À-ỹ]+", t)
        if len(words) <= 4:
            bare = re.search(r"\b(xxl|2xl|xl|s|m|l)\b", t)
            if bare:
                return _normalize_size_token(bare.group(1))
    return None


def _extract_standalone_qty(text: str, has_phone: bool, has_address: bool) -> Optional[int]:
    """Bóc tách số lượng rời (VD: '2 cái', 'lấy 3 chiếc', 'x2', '2')."""
    if has_phone or has_address or "?" in text:
        return None
    t = text.lower().strip()
    qty = _extract_quantity_from_clause(t, default_qty=None)
    if qty is not None:
        return qty
    bare = re.match(r"^\s*(\d{1,2})\s*(?:nhé|nha|nhe|ạ|a)?\s*$", t)
    if bare:
        val = int(bare.group(1))
        if 1 <= val <= 50:
            return val
    return None


def _detect_delta_intent(
    text: str,
    phone: Optional[str],
    address: Optional[str],
    items: List[Dict[str, Any]],
    standalone_size: Optional[str],
    standalone_qty: Optional[int],
) -> str:
    if is_cancel_or_negative_intent(text):
        return "cancel"
    if is_pure_inquiry(text) and not phone and not address:
        return "inquiry"
    t = text.lower()
    if any(re.search(p, t) for p in MODIFY_ITEM_PATTERNS) and (items or standalone_size or standalone_qty):
        return "modify_item"
    if any(re.search(p, t) for p in ADD_ITEM_PATTERNS) and items:
        return "add_item"
    if items or standalone_size or standalone_qty:
        return "order"
    if phone or address:
        return "info_only"
    return "chat"


def extract_message_delta(text: str) -> Dict[str, Any]:
    """Bóc tách mảnh thông tin (Delta) từ 1 tin nhắn đơn lẻ cho Stateful Slot-Filling."""
    if not text or not text.strip():
        return {
            "intent": "empty",
            "phone": None,
            "shipping_address": None,
            "shipping_city": None,
            "items": [],
            "standalone_size": None,
            "standalone_qty": None,
            "has_signal": False,
        }

    if is_cancel_or_negative_intent(text):
        return {
            "intent": "cancel",
            "phone": None,
            "shipping_address": None,
            "shipping_city": None,
            "items": [],
            "standalone_size": None,
            "standalone_qty": None,
            "has_signal": True,
        }

    phone = extract_phone(text)
    address, city = extract_address(text, detected_phone=phone)
    items = extract_items(text, require_explicit_size=True)
    standalone_size = None if items else _extract_standalone_size(text, has_address=bool(address))
    standalone_qty = None if items else _extract_standalone_qty(text, bool(phone), bool(address))
    intent = _detect_delta_intent(text, phone, address, items, standalone_size, standalone_qty)

    return {
        "intent": intent,
        "phone": phone,
        "shipping_address": address,
        "shipping_city": city,
        "items": items,
        "standalone_size": standalone_size,
        "standalone_qty": standalone_qty,
        "has_signal": bool(phone or address or items or standalone_size or standalone_qty),
    }


def _empty_result(intent: str, note: str) -> Dict[str, Any]:
    return {
        "has_phone": False,
        "phone": None,
        "shipping_address": None,
        "shipping_city": None,
        "items": [],
        "total_amount": 0.0,
        "confidence_score": 0.0,
        "intent": intent,
        "note": note,
    }


def extract_order_from_text(text: str) -> Dict[str, Any]:
    """Hàm tổng hợp tương thích ngược (mặc định size L khi cần 1-shot)."""
    if not text:
        return _empty_result("empty", "Tin nhắn rỗng")
    if is_cancel_or_negative_intent(text):
        return _empty_result("cancel", "Khách báo hủy hoặc từ chối mua hàng")

    phone = extract_phone(text)
    address, city = extract_address(text, detected_phone=phone)
    items = extract_items(text, require_explicit_size=False)
    total_amount = sum(item["unit_price"] * item["quantity"] for item in items)

    confidence = (0.5 if phone else 0.0) + (0.3 if address else 0.0) + (0.2 if items else 0.0)
    return {
        "has_phone": bool(phone),
        "phone": phone,
        "shipping_address": address,
        "shipping_city": city,
        "items": items,
        "total_amount": total_amount,
        "confidence_score": round(confidence, 2),
        "intent": "order" if (phone or items) else "chat",
        "note": "Trích xuất tự động từ câu chat khách hàng",
    }
