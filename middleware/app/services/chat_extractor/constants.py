import re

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
STREET_HINT_REGEX = r"(?:^\s*\d+[A-Za-z0-9/]*\s+[A-Za-zÀ-ỹ]|\b(?:đường|duong|phố|pho|ngõ|ngo|ngách|ngach|hẻm|hem|kiệt|kiet|quận|quan|phường|phuong|huyện|huyen|xã|xa|tổ|chung cư|chung cu|cc|kđt|kdt|tòa|toa|tầng|tang|lô|lo|số nhà|so nha|khu|ấp|thôn)\b|\b(?:q|p|tp|tx|tt)\.\s*[A-Za-z0-9À-ỹ])"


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
