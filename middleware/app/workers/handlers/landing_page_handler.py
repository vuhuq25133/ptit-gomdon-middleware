from app.core.database import db_transaction
from app.core.security import mask_phone
from app.services.bronze_service import update_bronze_status
from app.services.silver_service import (
    get_or_create_customer,
    create_silver_order
)
from app.services.vietship_service import push_order_to_vietship


def handle_landing_page_order(data: dict):
    """Xử lý đơn hàng trực tiếp từ Landing Page (Đơn đủ thông tin -> status: 'processing' -> Đẩy VietShip)"""
    raw_order_id = data["raw_order_id"]
    source_order_id = data["source_order_id"]
    cust_data = data["customer"]

    print(
        f"[WORKER LANDING PAGE] {source_order_id} | Bronze #{raw_order_id} | "
        f"{cust_data['name']} ({mask_phone(cust_data['phone'])}) | {data['total_amount']:,.0f} VND"
    )

    # Khử trùng khách và ghi đơn Silver trong 1 transaction nguyên tử (trước khi gọi HTTP VietShip)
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
            note=data.get("note")
        )
        print(f"   [+] Đã lưu vào Tầng Silver (bảng orders): Mã đơn {order_code} (Status: 'processing')")

    # Tự động đẩy đơn đủ thông tin sang hệ thống vận chuyển VietShip & ghi sync_audit_logs
    push_order_to_vietship(order_code)

    # Cập nhật Tầng Bronze -> 'processed'
    update_bronze_status(raw_order_id, "processed")
    print(f"   [+] Đã cập nhật Tầng Bronze (raw_orders #{raw_order_id}) -> 'processed'")
    print("=" * 70 + "\n")
