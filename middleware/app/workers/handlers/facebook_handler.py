from typing import Optional

from app.core.database import db_transaction
from app.services.bronze_service import update_bronze_status
from app.services.chat_extractor import extract_message_delta, is_pure_inquiry
from app.services.draft_context_service import (
    empty_context,
    load_draft_context,
    materialize_items_for_silver,
    merge_delta_into_context,
    save_draft_context,
    seed_context_from_silver_draft,
)
from app.services.facebook_service import fetch_facebook_user_profile
from app.services.silver_service import (
    create_silver_order,
    get_customer_by_id,
    get_customer_id_by_identity,
    get_existing_draft_order,
    get_last_closed_order_time,
    get_or_create_conversation,
    get_or_create_customer,
    get_order_items,
    get_recent_customer_messages,
    link_customer_identity,
    save_chat_message,
    update_silver_draft_order,
)


def _has_context_payload(ctx: dict) -> bool:
    return bool(
        ctx.get("phone")
        or ctx.get("shipping_address")
        or ctx.get("items")
        or ctx.get("pending_size")
        or ctx.get("pending_qty")
        or ctx.get("inquired_items")
        or ctx.get("conflicts")
    )


def _hydrate_context(
    channel: str,
    sender_id: str,
    sender_name: Optional[str],
    conv_id: int,
    existing_cust: Optional[dict],
    existing_draft: Optional[dict],
) -> dict:
    """Nạp phiên nháp từ Redis; tự khởi tạo lại khi qua chu kỳ đơn mới hoặc fallback PostgreSQL."""
    ctx, redis_ok = load_draft_context(channel, sender_id)

    # Đơn trong Redis đã đóng/hủy -> làm sạch ngữ cảnh sang chu kỳ đơn mới
    if ctx and ctx.get("order_id") and (not existing_draft or ctx["order_id"] != existing_draft["id"]):
        ctx = None

    if ctx is None:
        if existing_draft:
            draft_items = get_order_items(existing_draft["id"]) if existing_draft.get("id") else []
            ctx = seed_context_from_silver_draft(channel, sender_id, sender_name, existing_draft, draft_items)
        else:
            ctx = empty_context(channel, sender_id, sender_name)
            # Fallback đọc lại lịch sử tin nhắn khi Redis tắt (F4)
            if not redis_ok:
                since = get_last_closed_order_time(existing_cust["id"], channel) if existing_cust else None
                for prev_text in get_recent_customer_messages(conv_id, limit=6, since=since):
                    merge_delta_into_context(ctx, extract_message_delta(prev_text), prev_text)

    if sender_name:
        ctx["sender_name"] = sender_name
    if existing_cust and existing_cust.get("phone") and not ctx.get("phone"):
        ctx["phone"] = existing_cust["phone"]
    return ctx


def _format_conflict_note(conflicts: list) -> str:
    parts = []
    for c in conflicts:
        if c["field"] == "phone":
            parts.append(f"Khách nhắn SĐT mới: {c['incoming']} — vui lòng xác nhận lại với khách trước khi chốt đơn.")
        elif c["field"] == "address":
            parts.append(f"Khách nhắn địa chỉ mới: {c['incoming']} — vui lòng xác nhận lại với khách trước khi chốt đơn.")
    return " | ".join(parts)


def process_social_chat_message(data: dict, default_channel: str = "facebook"):
    """Xử lý hội thoại Social Chat (Facebook / Zalo) theo mô hình Stateful Slot-Filling."""
    channel = (data.get("source_channel") or default_channel).strip().lower()
    channel_title = "Zalo" if channel == "zalo" else "Facebook"
    raw_order_id = data["raw_order_id"]
    source_order_id = data["source_order_id"]
    sender_id = str(data["sender_id"])
    text = data.get("text", "")

    delta = extract_message_delta(text)
    # Gọi Graph API bên ngoài transaction DB để không giữ kết nối / khóa khi chờ mạng
    if channel == "facebook":
        fb_profile = fetch_facebook_user_profile(sender_id)
        sender_name = data.get("sender_name") or fb_profile.get("name")
        sender_avatar = data.get("sender_avatar") or fb_profile.get("avatar")
    else:
        sender_name = data.get("sender_name") or f"Khách Zalo ({sender_id[-4:]})"
        sender_avatar = data.get("sender_avatar")

    # Gộp toàn bộ bước đọc/ghi hội thoại, khách hàng, đơn nháp, tin nhắn & Bronze vào 1 transaction nguyên tử
    # kèm pg_advisory_xact_lock theo hội thoại để tránh tranh chấp khi khách nhắn nhiều tin sát nhau
    with db_transaction(advisory_lock_key=f"conv:{channel}:{sender_id}"):
        existing_cust_id = get_customer_id_by_identity(channel, sender_id)
        existing_cust = get_customer_by_id(existing_cust_id) if existing_cust_id else None
        existing_draft = get_existing_draft_order(existing_cust_id, channel=channel) if existing_cust_id else None

        # Luôn giữ hộp thư conversations + messages toàn vẹn kể cả khi chưa có SĐT
        conv_id = get_or_create_conversation(
            channel=channel,
            channel_conversation_id=sender_id,
            customer_id=existing_cust_id,
            sender_name=sender_name,
            sender_avatar=sender_avatar,
        )

        ctx = _hydrate_context(channel, sender_id, sender_name, conv_id, existing_cust, existing_draft)
        ctx, new_conflicts = merge_delta_into_context(ctx, delta, text)

        intent = delta["intent"]
        has_order_mutation = bool(
            delta["items"]
            or delta["standalone_size"]
            or delta["standalone_qty"]
            or delta["phone"]
            or (existing_draft and delta["shipping_address"] and not new_conflicts)
        )
        has_extracted = False

        if intent in ("cancel", "inquiry") or is_pure_inquiry(text):
            pass
        elif existing_draft and new_conflicts and not delta["items"]:
            # PA 2 trung lập: giữ giá trị cũ trên Silver draft, ghi cảnh báo & hiện chip [Áp dụng]
            update_silver_draft_order(
                order_id=existing_draft["id"],
                raw_order_id=raw_order_id,
                note=_format_conflict_note(new_conflicts),
            )
        elif not ctx.get("phone"):
            # Chưa có SĐT -> giữ tạm trên Redis draft_ctx (không tạo rác Silver orders)
            pass
        elif not existing_draft and new_conflicts and not delta["items"]:
            # Đơn cũ đã chốt + khách chỉ nhắn đổi SĐT/địa chỉ không mua món mới -> không đẻ đơn
            pass
        elif has_order_mutation and (ctx.get("items") or delta["phone"] or existing_draft):
            phone = ctx["phone"]
            default_name = sender_name or (existing_cust.get("full_name") if existing_cust else None) or f"Khách {channel_title} ({sender_id[-6:]})"
            final_addr = (
                ctx.get("shipping_address")
                or (existing_cust.get("shipping_address") if existing_cust else None)
                or "Chưa rõ địa chỉ (Cần nhân viên bổ sung)"
            )
            final_city = (
                ctx.get("shipping_city")
                or (existing_cust.get("shipping_city") if existing_cust else None)
                or "Chưa rõ"
            )

            # Gộp khách theo SĐT (nếu đang xung đột SĐT với khách cũ thì giữ nguyên existing_cust_id)
            if existing_cust_id and any(c["field"] == "phone" for c in new_conflicts):
                customer_id = existing_cust_id
            else:
                customer_id = get_or_create_customer(phone=phone, full_name=default_name, address=final_addr, city=final_city)
                link_customer_identity(customer_id=customer_id, channel=channel, identity_value=sender_id)
                get_or_create_conversation(
                    channel=channel,
                    channel_conversation_id=sender_id,
                    customer_id=customer_id,
                    sender_name=sender_name,
                    sender_avatar=sender_avatar,
                )

            silver_items, used_fallback = materialize_items_for_silver(ctx)
            total_amount = sum(it["unit_price"] * it["quantity"] for it in silver_items)
            conflict_note = _format_conflict_note(new_conflicts) if new_conflicts else None

            existing_draft = existing_draft or get_existing_draft_order(customer_id, channel=channel)
            if existing_draft:
                order_code = update_silver_draft_order(
                    order_id=existing_draft["id"],
                    raw_order_id=raw_order_id,
                    shipping_name=default_name,
                    shipping_phone=phone,
                    shipping_address=final_addr,
                    shipping_city=final_city,
                    items=None if used_fallback else silver_items,
                    total_amount=total_amount,
                    note=conflict_note or f"Đơn nháp {channel_title} cập nhật từ hội thoại",
                )
                ctx["order_id"] = existing_draft["id"]
                ctx["order_code"] = order_code
            else:
                order_code = create_silver_order(
                    raw_order_id=raw_order_id,
                    source_channel=channel,
                    source_order_id=source_order_id,
                    customer_id=customer_id,
                    shipping_name=default_name,
                    shipping_phone=phone,
                    shipping_address=final_addr,
                    shipping_city=final_city,
                    items=silver_items,
                    total_amount=total_amount,
                    status="draft",
                    note=conflict_note or f"Đơn nháp {channel_title} sinh tự động từ hội thoại",
                )
                created = get_existing_draft_order(customer_id, channel=channel)
                ctx["order_id"] = created["id"] if created else None
                ctx["order_code"] = order_code

            has_extracted = True

        save_chat_message(
            conversation_id=conv_id,
            sender_type="customer",
            content=text,
            has_extracted_order=has_extracted,
            external_message_id=source_order_id,
        )
        update_bronze_status(raw_order_id, "processed")

    # Chỉ ghi phiên nháp lên Redis sau khi transaction PostgreSQL đã commit thành công
    if _has_context_payload(ctx):
        save_draft_context(channel, sender_id, ctx)

    print(f"[WORKER {channel_title.upper()}] raw#{raw_order_id} | intent={intent} | extracted={has_extracted} | slots={ctx.get('slots', {}).get('completed', 0)}/4")


def handle_facebook_message(data: dict):
    """Handler xử lý tin nhắn Facebook Messenger."""
    process_social_chat_message(data, default_channel="facebook")
