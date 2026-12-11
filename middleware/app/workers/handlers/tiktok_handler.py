from app.schemas.tiktok import TikTokReadyOrder
from app.workers.handlers.marketplace_handler import process_marketplace_order


def handle_tiktok_order(data: dict) -> str:
    """Xử lý đơn hàng TikTok Shop từ RabbitMQ -> Silver -> VietShip."""
    raw_order_id = data["raw_order_id"]
    order = TikTokReadyOrder.model_validate(data)
    source_order_id = data.get("source_order_id") or order.source_order_id
    buyer_user_id = str(order.buyer_user_id or source_order_id)

    items = [
        {
            "sku": item.source_sku,
            "name": item.product_name or f"Sản phẩm {item.source_sku}",
            "quantity": item.quantity,
            "price": float(item.sale_price),
            "unit_price": float(item.sale_price),
        }
        for item in order.line_items
    ]

    return process_marketplace_order(
        channel="tiktok",
        raw_order_id=raw_order_id,
        source_order_id=source_order_id,
        buyer_user_id=buyer_user_id,
        customer_name=order.recipient_address.name,
        customer_phone=order.recipient_address.phone_number,
        shipping_address=order.recipient_address.full_address,
        shipping_city=order.recipient_address.region,
        items=items,
        total_amount=order.resolved_total_amount,
        note=order.order_note,
    )
