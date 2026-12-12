import time
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status

from app.core.config import settings
from app.core.catalog import get_product_by_sku, get_catalog_summary
from app.core.redis_client import check_and_set_dedup
from app.core.rabbitmq_client import publish_order_event
from app.core.security import enforce_landing_rate_limit, mask_phone
from app.services.inventory_service import (
    InsufficientStockError,
    get_live_sold_map,
    save_landing_order_with_stock_guard,
)
from app.schemas.order import LandingPageOrderIn, InboundResponse

router = APIRouter(prefix="/landing-page", tags=["Landing Page Ingestion"])


@router.get(
    "/catalog",
    summary="Lấy danh mục sản phẩm AW Store (58 mẫu x 5 size = 290 SKU) kèm tồn kho live"
)
def get_landing_catalog():
    sold_map, stock_live = get_live_sold_map(include_pending_bronze=True)
    return get_catalog_summary(sold_map=sold_map, stock_live=stock_live)


@router.post(
    "",
    response_model=InboundResponse,
    summary="Tiếp nhận đơn hàng Checkout từ Landing Page",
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
            detail="Vui lòng chọn ít nhất 1 sản phẩm để đặt hàng!"
        )

    # Đối chiếu SKU và giá chuẩn từ Catalog (chống giả mạo giá)
    validated_items_map: dict[str, dict[str, Any]] = {}
    for sku_code, qty in raw_items:
        product_meta = get_product_by_sku(sku_code)
        if not product_meta:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Mã sản phẩm (SKU) không tồn tại trong hệ thống: {sku_code}"
            )
        if sku_code in validated_items_map:
            validated_items_map[sku_code]["quantity"] += qty
        else:
            validated_items_map[sku_code] = {
                "sku": sku_code,
                "name": product_meta["name"],
                "product_name": product_meta["name"],
                "quantity": qty,
                "price": product_meta["price"],
                "unit_price": product_meta["price"],
            }

    validated_items = list(validated_items_map.values())
    total_amount = sum(i["price"] * i["quantity"] for i in validated_items)

    # Khóa chống spam / click đúp 30 giây bằng Redis SETNX
    sku_signature = "_".join(sorted(f"{i['sku']}x{i['quantity']}" for i in validated_items))
    dedup_key = f"{order.phone}_{sku_signature}"
    is_allowed = check_and_set_dedup(dedup_key, expire_seconds=30)
    if not is_allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Bạn vừa gửi đơn hàng tương tự cách đây ít giây. Vui lòng đợi 30 giây trước khi đặt lại!"
        )

    # Sinh mã nguồn đơn Landing Page
    source_order_id = f"LP_{uuid.uuid4().hex[:8].upper()}"
    raw_dict = {
        **order.model_dump(),
        "validated_items": validated_items,
        "validated_total_amount": total_amount,
    }

    # Kiểm tra tồn kho có khóa SKU (chống âm kho đồng thời) và lưu Bronze nguyên tử
    try:
        raw_order_id = save_landing_order_with_stock_guard(
            source_order_id=source_order_id,
            raw_payload=raw_dict,
            validated_items=validated_items,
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
    except Exception as e:
        print(f"[-] [LOI LUU BRONZE]: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Không thể lưu đơn hàng vào tầng Bronze."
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
            "city": order.city
        },
        "items": validated_items,
        "total_amount": total_amount,
        "note": order.note,
        "ingested_at": time.time()
    }

    try:
        publish_order_event(
            routing_key=settings.ROUTING_KEY_LANDING,
            message_dict=message_payload
        )
    except Exception as e:
        print(f"[-] [LOI BAN RABBITMQ]: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Đơn đã lưu tầng Bronze nhưng tạm thời chưa đẩy được vào hàng đợi xử lý."
        )

    duration_ms = round((time.time() - start_time) * 1000, 2)
    items_summary = ", ".join(f"{i['sku']} x{i['quantity']}" for i in validated_items)

    print(
        f"[GATEWAY INGESTION] OK ({duration_ms}ms) | {source_order_id} | Bronze #{raw_order_id} | "
        f"{order.full_name} ({mask_phone(order.phone)}) | {items_summary} | {total_amount:,.0f} VND"
    )

    return InboundResponse(
        status="success",
        message="Đơn hàng đã được lưu tầng Bronze và đưa vào hàng đợi xử lý ngầm",
        source_order_id=source_order_id,
        raw_order_id=raw_order_id,
        total_amount=total_amount,
        items_count=sum(i["quantity"] for i in validated_items),
        duration_ms=duration_ms
    )
