from app.schemas.tiktok import TikTokReadyOrder
from app.services.bronze_service import update_bronze_status
from app.services.silver_service import (
    get_or_create_customer,
    link_customer_identity,
    create_silver_order,
)
from app.services.vietship_service import push_order_to_vietship


def handle_tiktok_order(data: dict):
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

    print("\n" + "=" * 70)
    print("🎵 [WORKER TIKTOK] BAT DAU XU LY DON SAN TIKTOK SHOP")
    print(f"   * Mã đơn TikTok:  {source_order_id} (Bronze #{raw_order_id})")
    print(f"   * Khách hàng:     {order.recipient_address.name} - SĐT: {order.recipient_address.phone_number}")
    print(f"   * Địa chỉ:        {order.recipient_address.full_address}, {order.recipient_address.region}")
    print(f"   * Số mặt hàng:    {len(items)} items")

    # 1. Khử trùng khách hàng theo SĐT (Một khách - Một hồ sơ)
    customer_id = get_or_create_customer(
        phone=order.recipient_address.phone_number,
        full_name=order.recipient_address.name,
        address=order.recipient_address.full_address,
        city=order.recipient_address.region,
        external_ref=f"tiktok_{buyer_user_id}",
    )
    link_customer_identity(
        customer_id=customer_id,
        channel="tiktok",
        identity_value=buyer_user_id,
    )
    print(f"   [+] Định danh khách hàng thành công -> Customer ID #{customer_id}")

    # 2. Chuẩn hóa tầng Silver (tự động map SKU qua sku_mappings)
    order_code = create_silver_order(
        raw_order_id=raw_order_id,
        source_channel="tiktok",
        source_order_id=source_order_id,
        customer_id=customer_id,
        shipping_name=order.recipient_address.name,
        shipping_phone=order.recipient_address.phone_number,
        shipping_address=order.recipient_address.full_address,
        shipping_city=order.recipient_address.region,
        items=items,
        total_amount=order.resolved_total_amount,
        status="processing",
        note=order.order_note,
    )
    print(f"   [+] Đã chuẩn hóa Tầng Silver: Mã đơn {order_code} (Status: 'processing')")

    # 3. Tự động đẩy đơn sang VietShip & ghi sync_audit_logs
    push_order_to_vietship(order_code)

    # 4. Cập nhật Tầng Bronze -> 'processed'
    update_bronze_status(raw_order_id, "processed")
    print(f"   [+] Đã cập nhật Tầng Bronze (raw_orders #{raw_order_id}) -> 'processed'")
    print("=" * 70 + "\n")
