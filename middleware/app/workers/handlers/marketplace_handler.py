from typing import Any

from app.core.database import db_transaction
from app.services.bronze_service import update_bronze_status
from app.services.silver_service import (
    create_silver_order,
    get_or_create_customer,
    link_customer_identity,
)
from app.services.vietship_service import push_order_to_vietship


def process_marketplace_order(
    *,
    channel: str,
    raw_order_id: int,
    source_order_id: str,
    buyer_user_id: str,
    customer_name: str,
    customer_phone: str,
    shipping_address: str,
    shipping_city: str,
    items: list[dict[str, Any]],
    total_amount: float,
    note: str,
) -> str:
    """Chuẩn hóa đơn sàn TMĐT vào tầng Silver (atomic transaction), đẩy VietShip và đánh dấu Bronze."""
    with db_transaction(advisory_lock_key=f"order:{channel}:{source_order_id}"):
        customer_id = get_or_create_customer(
            phone=customer_phone,
            full_name=customer_name,
            address=shipping_address,
            city=shipping_city,
            external_ref=f"{channel}_{buyer_user_id}",
        )
        link_customer_identity(
            customer_id=customer_id,
            channel=channel,
            identity_value=buyer_user_id,
        )

        order_code = create_silver_order(
            raw_order_id=raw_order_id,
            source_channel=channel,
            source_order_id=source_order_id,
            customer_id=customer_id,
            shipping_name=customer_name,
            shipping_phone=customer_phone,
            shipping_address=shipping_address,
            shipping_city=shipping_city,
            items=items,
            total_amount=total_amount,
            status="processing",
            note=note,
        )

    push_order_to_vietship(order_code)
    update_bronze_status(raw_order_id, "processed")
    print(
        f"[WORKER {channel.upper()}] OK {source_order_id} -> {order_code} "
        f"(Customer #{customer_id}, {len(items)} items, Bronze #{raw_order_id})"
    )
    return order_code
