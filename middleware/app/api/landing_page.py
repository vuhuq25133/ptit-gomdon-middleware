import time
import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.catalog import get_catalog_summary, get_product_by_sku
from app.core.config import settings
from app.core.database import get_db
from app.core.rabbitmq_client import publish_order_event
from app.core.redis_client import check_and_set_dedup
from app.core.security import (
    compute_order_track_token,
    enforce_landing_rate_limit,
    mask_phone,
    verify_order_track_token,
)
from app.schemas.order import InboundResponse, LandingPageOrderIn, PricingPreviewIn
from app.services.chat_extractor import extract_phone
from app.services.inventory_service import (
    InsufficientStockError,
    get_authoritative_product,
    get_db_inventory_map,
    get_live_sold_map,
    save_landing_order_with_stock_guard,
)
from app.services.promotion_service import (
    PromotionError,
    calculate_order_pricing,
    list_active_promotions,
)

router = APIRouter(prefix="/landing-page", tags=["Landing Page Ingestion"])


def _validate_and_merge_items(raw_items: list[tuple[str, int]]) -> list[dict[str, Any]]:
    validated_items_map: dict[str, dict[str, Any]] = {}
    for sku_code, qty in raw_items:
        product_meta = get_authoritative_product(sku_code)
        if not product_meta:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Mã sản phẩm (SKU) không tồn tại trong hệ thống: {sku_code}",
            )
        norm_sku = product_meta["sku"]
        if norm_sku in validated_items_map:
            validated_items_map[norm_sku]["quantity"] += qty
        else:
            validated_items_map[norm_sku] = {
                "sku": norm_sku,
                "name": product_meta["name"],
                "product_name": product_meta["name"],
                "quantity": qty,
                "price": float(product_meta["price"]),
                "unit_price": float(product_meta["price"]),
                "image_url": product_meta.get("image_url", ""),
            }
    return list(validated_items_map.values())


def _mask_address(address: str | None, city: str | None) -> str:
    addr = (address or "").strip()
    city_clean = (city or "").strip()
    if len(addr) > 18:
        addr = addr[:12].rstrip(" ,") + "***" + addr[-5:]
    if city_clean and city_clean.lower() not in addr.lower():
        return f"{addr}, {city_clean}" if addr else city_clean
    return addr or city_clean


def _build_6step_timeline(order_status: str, warehouse_status: Optional[str]) -> list[dict[str, Any]]:
    """Tạo thanh tiến trình 6 bước trực quan cho trang Tra cứu đơn AW Storefront."""
    st = (order_status or "received").lower()
    wh = (warehouse_status or "pending_pick").lower()
    is_terminal_fail = st in ("cancelled", "returned")

    # Mức hoàn thành từ 0 -> 5
    if st == "received":
        stage = 0
    elif st == "draft":
        stage = 0
    elif st in ("processing", "dispatching"):
        stage = 2 if wh in ("picking", "packed_ready", "handed_over") else 1
    elif st == "pushed_to_vietship":
        stage = 3
    elif st == "packed":
        stage = 3
    elif st == "shipping":
        stage = 4
    elif st == "delivered":
        stage = 5
    elif st == "returned":
        stage = 5
    elif st == "cancelled":
        stage = 1
    else:
        stage = 1

    wh_label = {
        "pending_pick": "Chờ kho soạn hàng",
        "picking": "Kho đang soạn hàng",
        "packed_ready": "Đã đóng gói sẵn sàng bàn giao",
        "handed_over": "Kho đã bàn giao ĐVVC",
    }.get(wh, "Đóng gói tại kho")

    final_label = "Giao hàng thành công"
    if st == "returned":
        final_label = "Hoàn hàng (Đã hoàn tồn kho)"
    elif st == "cancelled":
        final_label = "Đơn hàng đã hủy"

    steps = [
        {"key": "received", "label": "Đã tiếp nhận đơn", "sub": "Lưu hệ thống & giữ tồn kho"},
        {"key": "processing", "label": "Xác nhận & chờ điều phối", "sub": "Sẵn sàng xử lý đơn hàng"},
        {"key": "warehouse", "label": "Kho soạn & đóng gói", "sub": wh_label},
        {"key": "vietship", "label": "Đã bàn giao VietShip", "sub": "Đã cấp mã vận đơn"},
        {"key": "shipping", "label": "Đang vận chuyển", "sub": "Bưu tá đang giao hàng"},
        {"key": "final", "label": final_label, "sub": "Hoàn tất vòng đời đơn"},
    ]

    result = []
    for idx, step in enumerate(steps):
        if st == "cancelled":
            state = "done" if idx == 0 else ("failed" if idx == 5 else "skipped")
        elif st == "returned":
            state = "failed" if idx == 5 else "done"
        elif idx < stage:
            state = "done"
        elif idx == stage:
            state = "done" if (stage == 5 and not is_terminal_fail) else "current"
        else:
            state = "pending"
        result.append({**step, "state": state})
    return result


@router.get(
    "/catalog",
    summary="Lấy danh mục sản phẩm AW Store (58 mẫu x 5 size = 290 SKU) kèm ảnh offline, mô tả và tồn kho live từ DB",
)
def get_landing_catalog():
    sold_map, stock_live = get_live_sold_map(include_pending_bronze=True)
    db_inv_map = get_db_inventory_map()
    return get_catalog_summary(
        sold_map=sold_map,
        stock_live=stock_live,
        db_inventory_map=db_inv_map,
    )


@router.get(
    "/promotions",
    summary="Danh sách ưu đãi mua nhiều giảm giá tự động và mã giảm giá công khai đang áp dụng",
)
def get_landing_promotions():
    return {"success": True, **list_active_promotions()}


@router.post(
    "/preview-pricing",
    summary="Tính trước tạm tính, ưu đãi mua nhiều giảm giá và kiểm tra mã voucher phía máy chủ",
)
def preview_landing_pricing(payload: PricingPreviewIn):
    raw_items = [(it.sku.strip().upper(), it.quantity) for it in payload.items]
    validated_items = _validate_and_merge_items(raw_items)
    try:
        pricing = calculate_order_pricing(validated_items, promotion_code=payload.promotion_code)
    except PromotionError as promo_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(promo_err))
    return {"success": True, "items": validated_items, **pricing}


@router.get(
    "/track",
    summary="Tra cứu tiến độ 6 bước của đơn hàng (bắt buộc khớp Mã đơn + SĐT hoặc token HMAC 1 chạm chống lộ PII)",
)
def track_landing_order(
    order_code: str = Query(..., min_length=3, max_length=60, description="Mã đơn hàng (ORD_... / LP_...) hoặc Mã vận đơn (VNPOST_...)"),
    phone: Optional[str] = Query(default=None, max_length=25, description="Số điện thoại đặt hàng (10 số VN)"),
    token: Optional[str] = Query(default=None, max_length=64, description="Token HMAC xác thực từ link theo dõi 1 chạm"),
):
    code_clean = order_code.strip()
    phone_clean = extract_phone(phone) if phone else None
    token_clean = (token or "").strip()

    if not phone_clean and not token_clean:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Vui lòng cung cấp Số điện thoại nhận hàng hoặc đường dẫn có mã xác thực để tra cứu đơn.",
        )

    not_found_err = HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Không tìm thấy đơn hàng khớp với mã đơn và thông tin xác thực.",
    )

    with get_db() as cur:
        cur.execute(
            """
            SELECT
                o.id, o.order_code, o.source_channel, o.source_order_id,
                o.shipping_name, o.shipping_phone, o.shipping_address, o.shipping_city,
                o.subtotal_amount, o.discount_amount, o.promotion_code, o.total_amount,
                o.status, o.vietship_order_id, o.tracking_code, o.note,
                o.created_at, o.updated_at,
                wf.status AS warehouse_status, wf.warehouse_code, wf.packed_at, wf.handed_over_at
            FROM orders o
            LEFT JOIN warehouse_fulfillments wf ON wf.order_id = o.id
            WHERE UPPER(o.order_code) = UPPER(%s)
               OR UPPER(COALESCE(o.source_order_id, '')) = UPPER(%s)
               OR UPPER(COALESCE(o.tracking_code, '')) = UPPER(%s)
            ORDER BY o.created_at DESC
            LIMIT 1;
            """,
            (code_clean, code_clean, code_clean),
        )
        ord_row = cur.fetchone()

        if ord_row:
            order_phone = extract_phone(ord_row["shipping_phone"]) or ord_row["shipping_phone"]
            matched_phone = bool(phone_clean and order_phone == phone_clean)
            matched_token = False
            if token_clean:
                for candidate_code in (ord_row["order_code"], ord_row.get("source_order_id"), ord_row.get("tracking_code")):
                    if candidate_code and verify_order_track_token(candidate_code, order_phone, token_clean):
                        matched_token = True
                        break
            if not matched_phone and not matched_token:
                raise not_found_err

            cur.execute(
                "SELECT sku, product_name, quantity, price FROM order_items WHERE order_id = %s ORDER BY id ASC;",
                (ord_row["id"],),
            )
            items: list[dict[str, Any]] = []
            for it in cur.fetchall():
                meta = get_product_by_sku(it["sku"])
                items.append(
                    {
                        "sku": it["sku"],
                        "product_name": it["product_name"],
                        "quantity": int(it["quantity"]),
                        "price": float(it["price"]),
                        "size": meta["size"] if meta else "",
                        "image_url": meta.get("image_url", "") if meta else "",
                    }
                )

            subtotal = float(ord_row["subtotal_amount"]) if ord_row.get("subtotal_amount") is not None else float(
                sum(float(i["price"]) * int(i["quantity"]) for i in items)
            )
            discount = float(ord_row.get("discount_amount") or 0.0)
            total = float(ord_row["total_amount"])
            display_code = ord_row["order_code"]
            share_token = compute_order_track_token(display_code, order_phone)

            return {
                "success": True,
                "order": {
                    "order_code": display_code,
                    "source_order_id": ord_row.get("source_order_id"),
                    "source_channel": ord_row["source_channel"],
                    "status": ord_row["status"],
                    "warehouse_status": ord_row.get("warehouse_status") or "pending_pick",
                    "warehouse_code": ord_row.get("warehouse_code") or "WH-HN-01",
                    "tracking_code": ord_row.get("tracking_code"),
                    "vietship_order_id": ord_row.get("vietship_order_id"),
                    "customer_name": ord_row["shipping_name"],
                    "phone_masked": mask_phone(order_phone),
                    "address_masked": _mask_address(ord_row.get("shipping_address"), ord_row.get("shipping_city")),
                    "shipping_city": ord_row.get("shipping_city"),
                    "subtotal_amount": subtotal,
                    "discount_amount": discount,
                    "promotion_code": ord_row.get("promotion_code"),
                    "total_amount": total,
                    "note": ord_row.get("note"),
                    "created_at": ord_row["created_at"].isoformat() if ord_row.get("created_at") else None,
                    "updated_at": ord_row["updated_at"].isoformat() if ord_row.get("updated_at") else None,
                    "items": items,
                    "timeline": _build_6step_timeline(ord_row["status"], ord_row.get("warehouse_status")),
                    "track_token": share_token,
                    "track_url": f"/?track={display_code}&token={share_token}",
                },
            }

        # Fallback: Đơn vừa đặt xong đang chờ Worker xử lý trong tầng Bronze (< 1 giây)
        cur.execute(
            """
            SELECT id, source_order_id, raw_payload, process_status, ingested_at
            FROM raw_orders
            WHERE source_channel = 'landing_page'
              AND UPPER(source_order_id) = UPPER(%s)
            ORDER BY id DESC
            LIMIT 1;
            """,
            (code_clean,),
        )
        raw_row = cur.fetchone()
        if not raw_row:
            raise not_found_err

        payload = raw_row.get("raw_payload") or {}
        raw_phone = extract_phone(payload.get("phone") or "") or ""
        matched_phone = bool(phone_clean and raw_phone == phone_clean)
        matched_token = bool(token_clean and verify_order_track_token(raw_row["source_order_id"], raw_phone, token_clean))
        if not matched_phone and not matched_token:
            raise not_found_err

        v_items = payload.get("validated_items") or []
        raw_items_out: list[dict[str, Any]] = []
        for it in v_items:
            meta = get_product_by_sku(it.get("sku", ""))
            raw_items_out.append(
                {
                    "sku": it.get("sku", ""),
                    "product_name": it.get("product_name") or it.get("name") or "",
                    "quantity": int(it.get("quantity") or 1),
                    "price": float(it.get("price") or it.get("unit_price") or 0),
                    "size": meta["size"] if meta else "",
                    "image_url": meta.get("image_url", "") if meta else "",
                }
            )
        subtotal = float(
            payload.get("subtotal_amount")
            or sum(float(i["price"]) * int(i["quantity"]) for i in raw_items_out)
        )
        discount = float(payload.get("discount_amount") or 0.0)
        total = float(payload.get("validated_total_amount") or max(0.0, subtotal - discount))
        share_token = compute_order_track_token(raw_row["source_order_id"], raw_phone)

        return {
            "success": True,
            "order": {
                "order_code": raw_row["source_order_id"],
                "source_order_id": raw_row["source_order_id"],
                "source_channel": "landing_page",
                "status": "received",
                "warehouse_status": "pending_pick",
                "warehouse_code": "WH-HN-01",
                "tracking_code": None,
                "vietship_order_id": None,
                "customer_name": payload.get("full_name") or "",
                "phone_masked": mask_phone(raw_phone),
                "address_masked": _mask_address(payload.get("address"), payload.get("city")),
                "shipping_city": payload.get("city"),
                "subtotal_amount": subtotal,
                "discount_amount": discount,
                "promotion_code": payload.get("promotion_code"),
                "total_amount": total,
                "note": payload.get("note"),
                "created_at": raw_row["ingested_at"].isoformat() if raw_row.get("ingested_at") else None,
                "updated_at": raw_row["ingested_at"].isoformat() if raw_row.get("ingested_at") else None,
                "items": raw_items_out,
                "timeline": _build_6step_timeline("received", "pending_pick"),
                "track_token": share_token,
                "track_url": f"/?track={raw_row['source_order_id']}&token={share_token}",
            },
        }


@router.post(
    "",
    response_model=InboundResponse,
    summary="Tiếp nhận đơn hàng Checkout từ AW Storefront / Landing Page",
    dependencies=[Depends(enforce_landing_rate_limit)],
)
def receive_landing_page_order(order: LandingPageOrderIn):
    start_time = time.time()

    # Chuẩn hóa danh sách sản phẩm (1 món hoặc giỏ nhiều món)
    raw_items: list[tuple[str, int]] = []
    if order.items and len(order.items) > 0:
        for it in order.items:
            raw_items.append((it.sku.strip().upper(), it.quantity))
    elif order.sku:
        raw_items.append((order.sku.strip().upper(), order.quantity))
    else:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Vui lòng chọn ít nhất 1 sản phẩm để đặt hàng!",
        )

    # Đối chiếu SKU và giá chuẩn từ bảng inventory_items (fallback catalog.py - chống giả mạo giá F12)
    validated_items = _validate_and_merge_items(raw_items)

    # Tính khuyến mãi & tổng tiền 100% phía máy chủ
    try:
        pricing = calculate_order_pricing(validated_items, promotion_code=order.promotion_code)
    except PromotionError as promo_err:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(promo_err))

    subtotal_amount = float(pricing["subtotal_amount"])
    discount_amount = float(pricing["discount_amount"])
    total_amount = float(pricing["total_amount"])
    effective_promo_code = pricing["promotion_code"]
    manual_voucher_code = pricing["voucher_code"]
    shipping_mode = order.shipping_mode or "instant"

    # Khóa chống spam / click đúp 30 giây bằng Redis SETNX
    sku_signature = "_".join(sorted(f"{i['sku']}x{i['quantity']}" for i in validated_items))
    dedup_key = f"{order.phone}_{sku_signature}"
    is_allowed = check_and_set_dedup(dedup_key, expire_seconds=30)
    if not is_allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Bạn vừa gửi đơn hàng tương tự cách đây ít giây. Vui lòng đợi 30 giây trước khi đặt lại!",
        )

    # Sinh mã nguồn đơn Landing Page & token theo dõi HMAC 1 chạm
    source_order_id = f"LP_{uuid.uuid4().hex[:8].upper()}"
    track_token = compute_order_track_token(source_order_id, order.phone)
    track_url = f"/?track={source_order_id}&token={track_token}"

    raw_dict = {
        **order.model_dump(),
        "shipping_mode": shipping_mode,
        "promotion_code": effective_promo_code,
        "subtotal_amount": subtotal_amount,
        "discount_amount": discount_amount,
        "validated_items": validated_items,
        "validated_total_amount": total_amount,
    }

    # Kiểm tra tồn kho có khóa SKU, tăng nguyên tử lượt dùng voucher (nếu có) và lưu Bronze nguyên tử
    try:
        raw_order_id = save_landing_order_with_stock_guard(
            source_order_id=source_order_id,
            raw_payload=raw_dict,
            validated_items=validated_items,
            voucher_code=manual_voucher_code,
        )
    except InsufficientStockError as stock_err:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "INSUFFICIENT_STOCK",
                "message": str(stock_err),
                "shortages": stock_err.shortages,
            },
        )
    except PromotionError as promo_err:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "PROMOTION_EXHAUSTED", "message": str(promo_err)},
        )
    except Exception as e:
        print(f"[-] [LOI LUU BRONZE]: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Không thể lưu đơn hàng vào tầng Bronze.",
        )

    # Đẩy sự kiện vào RabbitMQ (order.landing)
    message_payload = {
        "raw_order_id": raw_order_id,
        "source_channel": "landing_page",
        "source_order_id": source_order_id,
        "customer": {
            "name": order.full_name,
            "phone": order.phone,
            "address": order.address,
            "city": order.city,
        },
        "items": validated_items,
        "subtotal_amount": subtotal_amount,
        "discount_amount": discount_amount,
        "promotion_code": effective_promo_code,
        "total_amount": total_amount,
        "shipping_mode": shipping_mode,
        "note": order.note,
        "ingested_at": time.time(),
    }

    try:
        publish_order_event(
            routing_key=settings.ROUTING_KEY_LANDING,
            message_dict=message_payload,
        )
    except Exception as e:
        print(f"[-] [LOI BAN RABBITMQ]: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Đơn đã lưu tầng Bronze nhưng tạm thời chưa đẩy được vào hàng đợi xử lý.",
        )

    duration_ms = round((time.time() - start_time) * 1000, 2)
    items_summary = ", ".join(f"{i['sku']} x{i['quantity']}" for i in validated_items)

    print(
        f"[GATEWAY INGESTION] OK ({duration_ms}ms) | {source_order_id} | mode={shipping_mode} | Bronze #{raw_order_id} | "
        f"{order.full_name} ({mask_phone(order.phone)}) | {items_summary} | "
        f"sub={subtotal_amount:,.0f} - disc={discount_amount:,.0f} = {total_amount:,.0f} VND"
    )

    return InboundResponse(
        status="success",
        message="Đơn hàng đã được lưu tầng Bronze và đưa vào hàng đợi xử lý ngầm",
        source_order_id=source_order_id,
        raw_order_id=raw_order_id,
        subtotal_amount=subtotal_amount,
        discount_amount=discount_amount,
        promotion_code=effective_promo_code,
        shipping_mode=shipping_mode,
        total_amount=total_amount,
        items_count=sum(i["quantity"] for i in validated_items),
        track_token=track_token,
        track_url=track_url,
        duration_ms=duration_ms,
    )
