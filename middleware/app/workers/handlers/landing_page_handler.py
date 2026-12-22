from app.core.database import db_transaction
from app.core.security import mask_phone
from app.services.bronze_service import update_bronze_status
from app.services.silver_service import (
    get_or_create_customer,
    create_silver_order
)
from app.services.vietship_service import push_order_to_vietship


def handle_landing_page_order(data: dict):
    """Xử lý đơn hàng từ AW Storefront / Landing Page (hỗ trợ cả giao Hỏa tốc đẩy ngay & giao Tiêu chuẩn chờ gom đợt)."""
    raw_order_id = data["raw_order_id"]
    source_order_id = data["source_order_id"]
    cust_data = data["customer"]
    shipping_mode = (data.get("shipping_mode") or "instant").strip().lower()
    subtotal_amount = data.get("subtotal_amount")
    discount_amount = float(data.get("discount_amount") or 0.0)
    promotion_code = data.get("promotion_code")

    print(
        f"[WORKER LANDING PAGE] {source_order_id} | Bronze #{raw_order_id} | mode={shipping_mode} | "
        f"{cust_data['name']} ({mask_phone(cust_data['phone'])}) | {data['total_amount']:,.0f} VND"
    )

    # Khử trùng khách và ghi đơn Silver + phiếu kho trong 1 transaction nguyên tử (trước khi gọi HTTP VietShip)
    with db_transaction(advisory_lock_key=f"order:landing_page:{source_order_id}"):
        customer_id = get_or_create_customer(
            phone=cust_data["phone"],
            full_name=cust_data["name"],
            address=cust_data["address"],
            city=cust_data["city"],
            external_ref=source_order_id
        )
        print(f"   [+] Khử trùng khách hàng thành công -> Customer ID #{customer_id}")

        order_code = create_silver_order(
            raw_order_id=raw_order_id,
            source_channel="landing_page",
            source_order_id=source_order_id,
            customer_id=customer_id,
            shipping_name=cust_data["name"],
            shipping_phone=cust_data["phone"],
            shipping_address=cust_data["address"],
            shipping_city=cust_data["city"],
            items=data["items"],
            total_amount=data["total_amount"],
            status="processing",
            note=data.get("note"),
            subtotal_amount=subtotal_amount,
            discount_amount=discount_amount,
            promotion_code=promotion_code,
        )
        print(f"   [+] Đã lưu vào Tầng Silver (bảng orders): Mã đơn {order_code} (Status: 'processing')")

    # Giao tiêu chuẩn (batch) dừng ở 'processing' để gom kiện xuyên kênh cùng FB/Zalo; Hỏa tốc (instant) đẩy ngay VietShip
    if shipping_mode == "batch":
        print(f"   [*] Đơn {order_code} chọn Giao tiêu chuẩn (batch) -> dừng 'processing' chờ gom đợt Cut-off.")
    else:
        push_order_to_vietship(order_code)

    # Cập nhật Tầng Bronze -> 'processed'
    update_bronze_status(raw_order_id, "processed")
    print(f"   [+] Đã cập nhật Tầng Bronze (raw_orders #{raw_order_id}) -> 'processed'")
    print("=" * 70 + "\n")
