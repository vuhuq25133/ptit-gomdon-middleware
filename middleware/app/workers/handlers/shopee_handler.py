from app.schemas.shopee import ShopeeReadyOrder
from app.workers.handlers.marketplace_handler import process_marketplace_order


def handle_shopee_order(data: dict) -> str:
    """Xử lý đơn hàng Shopee từ RabbitMQ -> Silver -> VietShip."""
    raw_order_id = data["raw_order_id"]
    order = ShopeeReadyOrder.model_validate(data)
    source_order_id = data.get("source_order_id") or order.source_order_id
    buyer_user_id = str(order.buyer_user_id or source_order_id)

    items = [
        {
            "sku": item.source_sku,
            "name": item.item_name or f"Sản phẩm {item.source_sku}",
            "quantity": item.model_quantity_purchased,
            "price": float(item.model_discounted_price),
            "unit_price": float(item.model_discounted_price),
        }
        for item in order.item_list
    ]

    return process_marketplace_order(
        channel="shopee",
        raw_order_id=raw_order_id,
        source_order_id=source_order_id,
        buyer_user_id=buyer_user_id,
        customer_name=order.buyer_user.name,
        customer_phone=order.buyer_user.phone,
        shipping_address=order.recipient_address.full_address,
        shipping_city=order.recipient_address.city,
        items=items,
        total_amount=float(order.total_amount),
        note=order.order_note,
    )
