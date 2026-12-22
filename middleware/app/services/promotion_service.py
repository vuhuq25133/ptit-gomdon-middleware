from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.core.database import get_db


class PromotionError(Exception):
    """Ném ra khi mã khuyến mãi không tồn tại, hết hạn, hết lượt hoặc không đủ điều kiện áp dụng."""


DEFAULT_AUTO_BULK_FALLBACK: List[Dict[str, Any]] = [
    {
        "code": "AUTO_BULK_4",
        "name": "Mua từ 4 sản phẩm giảm 18%",
        "description": "Tự động giảm 18% (tối đa 400.000đ) khi đặt từ 4 sản phẩm trở lên.",
        "promo_type": "bulk_tier",
        "discount_value": 18.0,
        "min_order_amount": 0.0,
        "min_total_qty": 4,
        "max_discount": 400000.0,
        "usage_limit": None,
        "used_count": 0,
        "is_auto": True,
        "is_active": True,
    },
    {
        "code": "AUTO_BULK_2",
        "name": "Mua từ 2 sản phẩm giảm 10%",
        "description": "Tự động giảm 10% (tối đa 150.000đ) khi đặt từ 2 sản phẩm trở lên.",
        "promo_type": "bulk_tier",
        "discount_value": 10.0,
        "min_order_amount": 0.0,
        "min_total_qty": 2,
        "max_discount": 150000.0,
        "usage_limit": None,
        "used_count": 0,
        "is_auto": True,
        "is_active": True,
    },
]


def _is_within_schedule(promo: Dict[str, Any], now: datetime) -> bool:
    starts_at = promo.get("starts_at")
    ends_at = promo.get("ends_at")
    if starts_at is not None and starts_at > now:
        return False
    if ends_at is not None and ends_at < now:
        return False
    return True


def _compute_single_discount(promo: Dict[str, Any], base_amount: float) -> float:
    ptype = str(promo.get("promo_type") or "").lower()
    val = float(promo.get("discount_value") or 0.0)
    max_disc = promo.get("max_discount")
    if ptype in ("percent", "bulk_tier"):
        disc = round(base_amount * val / 100.0)
    elif ptype == "fixed":
        disc = round(val)
    else:
        disc = 0.0
    if max_disc is not None:
        disc = min(disc, float(max_disc))
    return float(max(0.0, min(disc, base_amount)))


def _fetch_active_promotions_in_cur(cur) -> List[Dict[str, Any]]:
    cur.execute(
        """
        SELECT id, code, name, description, promo_type, discount_value,
               min_order_amount, min_total_qty, max_discount,
               usage_limit, used_count, is_auto, is_active, starts_at, ends_at
        FROM promotions
        WHERE is_active = TRUE
        ORDER BY is_auto DESC, min_total_qty DESC, discount_value DESC;
        """
    )
    return [dict(r) for r in cur.fetchall()]


def list_active_promotions() -> Dict[str, Any]:
    """Liệt kê các chương trình mua nhiều giảm giá tự động và mã giảm giá công khai còn lượt."""
    now = datetime.now(timezone.utc)
    try:
        with get_db() as cur:
            rows = _fetch_active_promotions_in_cur(cur)
    except Exception:
        rows = list(DEFAULT_AUTO_BULK_FALLBACK)

    auto_tiers: List[Dict[str, Any]] = []
    vouchers: List[Dict[str, Any]] = []
    for row in rows:
        if not _is_within_schedule(row, now):
            continue
        limit = row.get("usage_limit")
        used = int(row.get("used_count") or 0)
        remaining = None if limit is None else max(0, int(limit) - used)
        max_disc = row.get("max_discount")
        item: Dict[str, Any] = {
            "code": str(row["code"]),
            "name": str(row["name"]),
            "description": str(row.get("description") or ""),
            "promo_type": str(row["promo_type"]),
            "discount_value": float(row["discount_value"]),
            "min_order_amount": float(row.get("min_order_amount") or 0),
            "min_total_qty": int(row.get("min_total_qty") or 1),
            "max_discount": float(max_disc) if max_disc is not None else None,
            "usage_limit": int(limit) if limit is not None else None,
            "used_count": used,
            "remaining_uses": remaining,
            "is_auto": bool(row.get("is_auto")),
        }
        if item["is_auto"]:
            auto_tiers.append(item)
        elif remaining is None or remaining > 0:
            vouchers.append(item)

    auto_tiers.sort(key=lambda x: x["min_total_qty"])
    return {"auto_tiers": auto_tiers, "vouchers": vouchers}


def calculate_order_pricing(
    validated_items: List[Dict[str, Any]],
    promotion_code: Optional[str] = None,
    cur=None,
) -> Dict[str, Any]:
    """Tính toán giá trị đơn hàng 100% phía server: tạm tính, giảm mua nhiều tự động và mã voucher."""
    subtotal = float(
        sum(float(it.get("price") or it.get("unit_price") or 0.0) * int(it.get("quantity") or 1) for it in validated_items)
    )
    total_qty = sum(int(it.get("quantity") or 1) for it in validated_items)
    now = datetime.now(timezone.utc)
    clean_code = (promotion_code or "").strip().upper()

    rows: List[Dict[str, Any]] = []
    loaded_from_db = False
    if cur is not None:
        try:
            rows = _fetch_active_promotions_in_cur(cur)
            loaded_from_db = len(rows) > 0
        except Exception:
            rows = []
    else:
        try:
            with get_db() as db_cur:
                rows = _fetch_active_promotions_in_cur(db_cur)
                loaded_from_db = len(rows) > 0
        except Exception:
            rows = []

    if not loaded_from_db and not clean_code:
        rows = list(DEFAULT_AUTO_BULK_FALLBACK)

    # 1. Chọn bậc mua nhiều giảm giá tự động tốt nhất đủ điều kiện
    best_bulk: Optional[Dict[str, Any]] = None
    bulk_discount = 0.0
    for p in rows:
        if not p.get("is_auto"):
            continue
        if not _is_within_schedule(p, now):
            continue
        if total_qty < int(p.get("min_total_qty") or 1):
            continue
        if subtotal < float(p.get("min_order_amount") or 0.0):
            continue
        cand_disc = _compute_single_discount(p, subtotal)
        if cand_disc > bulk_discount:
            bulk_discount = cand_disc
            best_bulk = p

    # 2. Kiểm tra mã voucher thủ công (nếu khách / nhân viên nhập)
    applied_voucher: Optional[Dict[str, Any]] = None
    voucher_discount = 0.0
    if clean_code:
        matched = next((p for p in rows if str(p.get("code") or "").upper() == clean_code), None)
        if not matched:
            raise PromotionError(f"Mã giảm giá '{clean_code}' không tồn tại hoặc đã ngừng áp dụng.")
        if matched.get("is_auto"):
            raise PromotionError(f"Chương trình '{clean_code}' được áp dụng tự động theo số lượng, không cần nhập tay.")
        if not _is_within_schedule(matched, now):
            raise PromotionError(f"Mã giảm giá '{clean_code}' chưa đến hạn hoặc đã hết hạn sử dụng.")
        limit = matched.get("usage_limit")
        used = int(matched.get("used_count") or 0)
        if limit is not None and used >= int(limit):
            raise PromotionError(f"Mã giảm giá '{clean_code}' đã hết lượt sử dụng ({used}/{limit}).")
        min_amt = float(matched.get("min_order_amount") or 0.0)
        if subtotal < min_amt:
            raise PromotionError(
                f"Mã '{clean_code}' yêu cầu giá trị đơn tối thiểu {int(min_amt):,}đ (hiện tại {int(subtotal):,}đ).".replace(",", ".")
            )
        min_qty = int(matched.get("min_total_qty") or 1)
        if total_qty < min_qty:
            raise PromotionError(f"Mã '{clean_code}' yêu cầu tối thiểu {min_qty} sản phẩm (hiện tại {total_qty}).")

        after_bulk = max(0.0, subtotal - bulk_discount)
        voucher_discount = _compute_single_discount(matched, after_bulk)
        applied_voucher = matched

    # Gộp tổng giảm (trần an toàn tối đa 50% tổng đơn và không âm)
    raw_total_discount = bulk_discount + voucher_discount
    max_allowed_discount = round(subtotal * 0.5) if subtotal > 0 else 0.0
    total_discount = float(min(raw_total_discount, max_allowed_discount, subtotal))
    final_total = float(max(0.0, subtotal - total_discount))

    applied_codes: List[str] = []
    if best_bulk and bulk_discount > 0:
        applied_codes.append(str(best_bulk["code"]))
    if applied_voucher and voucher_discount > 0:
        applied_codes.append(str(applied_voucher["code"]))

    # Gợi ý bậc mua nhiều kế tiếp để hiển thị thanh tiến trình trên Giỏ hàng
    next_bulk_tier = None
    auto_candidates = sorted(
        [p for p in rows if p.get("is_auto") and _is_within_schedule(p, now)],
        key=lambda x: int(x.get("min_total_qty") or 1),
    )
    for cand in auto_candidates:
        req_qty = int(cand.get("min_total_qty") or 1)
        if total_qty < req_qty:
            next_bulk_tier = {
                "code": cand["code"],
                "name": cand["name"],
                "min_total_qty": req_qty,
                "remaining_qty": req_qty - total_qty,
                "discount_value": float(cand["discount_value"]),
            }
            break

    return {
        "subtotal_amount": subtotal,
        "total_qty": total_qty,
        "bulk_promo_code": str(best_bulk["code"]) if (best_bulk and bulk_discount > 0) else None,
        "bulk_promo_name": str(best_bulk["name"]) if (best_bulk and bulk_discount > 0) else None,
        "bulk_discount_amount": bulk_discount,
        "voucher_code": str(applied_voucher["code"]) if applied_voucher else None,
        "voucher_name": str(applied_voucher["name"]) if applied_voucher else None,
        "voucher_discount_amount": voucher_discount,
        "discount_amount": total_discount,
        "total_amount": final_total,
        "promotion_code": "+".join(applied_codes)[:50] if applied_codes else None,
        "applied_codes": applied_codes,
        "next_bulk_tier": next_bulk_tier,
    }


def consume_promotion_usage_in_cur(cur, voucher_code: Optional[str]) -> Optional[Dict[str, Any]]:
    """Tăng nguyên tử used_count cho mã voucher trong cùng transaction đặt/chốt đơn (chống vượt usage_limit)."""
    clean_code = (voucher_code or "").strip().upper()
    if not clean_code:
        return None
    cur.execute(
        """
        UPDATE promotions
        SET used_count = used_count + 1,
            updated_at = NOW()
        WHERE UPPER(code) = %s
          AND is_active = TRUE
          AND is_auto = FALSE
          AND (usage_limit IS NULL OR used_count < usage_limit)
        RETURNING id, code, used_count, usage_limit;
        """,
        (clean_code,),
    )
    row = cur.fetchone()
    if not row:
        raise PromotionError(f"Mã giảm giá '{clean_code}' đã hết lượt sử dụng hoặc không còn hiệu lực.")
    return dict(row)
