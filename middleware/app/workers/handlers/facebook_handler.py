"""
Facebook Messenger Message & Draft Order Handler
================================================
Xử lý tin nhắn Facebook Messenger (Task 2.4):
1. Bóc tách Regex thông tin (SĐT, địa chỉ, sản phẩm).
2. Nếu CÓ SĐT: Đối chiếu khách hàng, map PSID, sinh hoặc cập nhật ĐƠN NHÁP (status = 'draft').
3. Nếu CHƯA CÓ SĐT: Chỉ lưu câu chat vào hội thoại, TUYỆT ĐỐI KHÔNG sinh khách/đơn.
"""
from app.services.bronze_service import update_bronze_status
from app.services.silver_service import (
    get_or_create_customer,
    create_silver_order,
    link_customer_identity,
    get_customer_id_by_identity,
    get_customer_by_id,
    get_last_closed_order_time,
    get_or_create_conversation,
    save_chat_message,
    get_recent_customer_messages,
    get_existing_draft_order,
    update_silver_draft_order
)
from app.services.chat_extractor import extract_order_from_text
from app.services.facebook_service import fetch_facebook_user_profile


def _is_pure_inquiry(text: str) -> bool:
    """Nhận diện câu hỏi tư vấn thuần túy (hỏi giá/size/còn hàng) để không tạo nhầm đơn mới khi khách quen chỉ hỏi"""
    if not text:
        return False
    t = text.lower().strip()
    if "?" in t:
        return True
    inquiry_markers = (
        "bao nhiêu", "bao nhieu", "mấy tiền", "may tien",
        "còn không", "con khong", "còn hàng", "con hang",
        "form rộng", "form rong", "mặc vừa", "mac vua"
    )
    buy_markers = (
        "lấy ", "lay ", "đặt ", "dat ", "mua ", "ship ",
        "gửi ", "gui ", "giao ", "chốt ", "chot ", "thêm ", "them "
    )
    return any(m in t for m in inquiry_markers) and not any(b in t for b in buy_markers)


def process_social_chat_message(data: dict, default_channel: str = "facebook"):
    """
    Hàm lõi dùng chung cho toàn bộ các kênh Social Chat (Facebook Messenger & Zalo - Task 2.4 & Zalo-2):
    1. Bóc tách Regex thông tin (SĐT, địa chỉ, sản phẩm, ý định hủy/hỏi giá).
    2. Khử trùng khách hàng đa kênh theo SĐT ('Một khách - Một hồ sơ': Khách từng mua FB sang Zalo vẫn chung customer_id).
    3. Hỗ trợ hội thoại nhiều tin nhắn (Multi-turn) và sinh/cập nhật ĐƠN NHÁP (status = 'draft').
    """
    channel = (data.get("source_channel") or default_channel).strip().lower()
    channel_label = "ZALO" if channel == "zalo" else "FACEBOOK"
    channel_title = "Zalo" if channel == "zalo" else "Facebook"

    raw_order_id = data["raw_order_id"]
    source_order_id = data["source_order_id"]
    sender_id = str(data["sender_id"])
    page_id = data.get("page_id", "ZALO_OA" if channel == "zalo" else "PAGE_DEFAULT")
    text = data.get("text", "")

    print("\n" + "=" * 70)
    print(f"💬 [WORKER {channel_label}] TIẾP NHẬN TIN NHẮN {channel_label} TỪ RABBITMQ")
    print(f"   * Sender ID:  {sender_id}")
    print(f"   * Kênh/Page:  {page_id}")
    print(f"   * Nội dung:   {text}")

    # 1. Gọi module bóc tách tự động Regex (Task 2.3)
    extracted = extract_order_from_text(text)
    print(f"   * Kết quả bóc tách:")
    print(f"     - Ý định:     {extracted.get('intent', 'order')}")
    print(f"     - Có SĐT:     {extracted['has_phone']} ({extracted.get('phone')})")
    print(f"     - Địa chỉ:    {extracted.get('shipping_address')} ({extracted.get('shipping_city')})")
    print(f"     - Sản phẩm:   {len(extracted.get('items', []))} items")
    print(f"     - Độ tin cậy: {extracted.get('confidence_score') * 100:.0f}%")

    customer_id = None

    # Lấy thông tin Nickname & Avatar theo kênh
    if channel == "facebook":
        fb_profile = fetch_facebook_user_profile(sender_id)
        sender_name = data.get("sender_name") or fb_profile.get("name")
        sender_avatar = data.get("sender_avatar") or fb_profile.get("avatar")
    else:
        sender_name = data.get("sender_name") or f"Khách Zalo ({sender_id[-4:]})"
        sender_avatar = data.get("sender_avatar")
    print(f"   [+] Hồ sơ {channel_title}: {sender_name} | UID: {sender_id}")

    # NHÁNH 1: Khách CÓ để lại SĐT và KHÔNG phải tin nhắn hủy -> Sinh/Cập nhật ĐƠN NHÁP (status = 'draft')
    if extracted["has_phone"] and extracted.get("intent") != "cancel":
        phone = extracted["phone"]
        default_name = sender_name or f"Khách {channel_title} ({sender_id[-6:]})"
        address = extracted["shipping_address"] or "Chưa rõ địa chỉ (Cần nhân viên bổ sung)"
        city = extracted["shipping_city"] or "Chưa rõ"

        # 1.0. KIỂM TRA XUNG ĐỘT ĐỔI SĐT TRONG CÙNG 1 KHUNG CHAT 
        # Nếu nick FB/Zalo này đã định danh với 1 hồ sơ khách hàng trước đó nhưng nhắn SĐT khác
        # -> TUYỆT ĐỐI KHÔNG tự tạo khách mới / không đẻ "đơn ma" / không dán nhãn "Đã trích xuất đơn" sai sự thật!
        existing_cust_id = get_customer_id_by_identity(channel, sender_id)
        existing_cust = get_customer_by_id(existing_cust_id) if existing_cust_id else None
        if existing_cust and existing_cust.get("phone") and existing_cust["phone"] != phone:
            conv_id = get_or_create_conversation(
                channel=channel,
                channel_conversation_id=sender_id,
                customer_id=existing_cust_id,
                sender_name=sender_name,
                sender_avatar=sender_avatar
            )
            existing_draft = get_existing_draft_order(existing_cust_id, channel=channel)

            if existing_draft:
                # Đang có đơn nháp mở -> Giữ nguyên SĐT cũ, KHÔNG gắn nhãn "Đã trích xuất đơn", chỉ ghi chú cảnh báo để nhân viên xác nhận & tự sửa
                save_chat_message(
                    conversation_id=conv_id,
                    sender_type="customer",
                    content=text,
                    has_extracted_order=False,
                    external_message_id=source_order_id
                )
                warn_note = f"Khách nhắn SĐT mới: {phone} — vui lòng xác nhận lại với khách trước khi chốt đơn."
                update_silver_draft_order(
                    order_id=existing_draft["id"],
                    raw_order_id=raw_order_id,
                    note=warn_note
                )
                print(
                    f"   [!] Khách đổi SĐT ({existing_cust['phone']} -> {phone}): "
                    f"Đã ghi chú lên Đơn nháp #{existing_draft['id']} để nhân viên xác nhận."
                )
            elif extracted.get("items") and not _is_pure_inquiry(text):
                # Đơn cũ đã chốt + khách đặt ĐƠN MỚI có sản phẩm kèm SĐT khác -> Tạo đơn nháp mới gắn vào chính hội thoại này + ghi chú SĐT mới
                save_chat_message(
                    conversation_id=conv_id,
                    sender_type="customer",
                    content=text,
                    has_extracted_order=True,
                    external_message_id=source_order_id
                )
                new_items = extracted["items"]
                final_addr = extracted.get("shipping_address") or existing_cust.get("shipping_address") or "Chưa rõ địa chỉ (Cần nhân viên bổ sung)"
                final_city = extracted.get("shipping_city") or existing_cust.get("shipping_city") or "Chưa rõ"
                new_total = sum(
                    item.get("unit_price", item.get("price", 0.0)) * item.get("quantity", 1) for item in new_items
                )
                order_code = create_silver_order(
                    raw_order_id=raw_order_id,
                    source_channel=channel,
                    source_order_id=source_order_id,
                    customer_id=existing_cust_id,
                    shipping_name=default_name,
                    shipping_phone=existing_cust["phone"],
                    shipping_address=final_addr,
                    shipping_city=final_city,
                    items=new_items,
                    total_amount=new_total,
                    status="draft",
                    note=f"Đơn nháp mới — Khách nhắn SĐT mới: {phone}, vui lòng xác nhận lại trước khi chốt."
                )
                print(f"   🟡 [SINH ĐƠN NHÁP MỚI] Mã đơn: {order_code} (Ghi chú khách nhắn SĐT mới: {phone})")
            else:
                # Đơn cũ đã chốt + khách chỉ nhắn đổi SĐT (không có sản phẩm) -> Chỉ lưu tin nhắn, KHÔNG tạo đơn mới & KHÔNG dán nhãn!
                save_chat_message(
                    conversation_id=conv_id,
                    sender_type="customer",
                    content=text,
                    has_extracted_order=False,
                    external_message_id=source_order_id
                )
                print(
                    f"   [!] Khách nhắn SĐT mới ({phone}) trong Conversation #{conv_id} — "
                    f"Đã lưu tin nhắn chờ nhân viên xác nhận."
                )

            update_bronze_status(raw_order_id, "processed")
            print(f"   [+] Đã cập nhật Tầng Bronze (raw_orders #{raw_order_id}) -> 'processed'")
            print("=" * 70 + "\n")
            return

        # 1.1. Đối chiếu SĐT trước ("Một khách - Một hồ sơ" xuyên kênh FB + Zalo + Landing Page)
        customer_id = get_or_create_customer(
            phone=phone,
            full_name=default_name,
            address=address,
            city=city
        )
        print(f"   [+] Đối chiếu khách hàng thành công -> Customer ID #{customer_id}")

        # 1.2. Map định danh (Facebook PSID hoặc Zalo UID) vào customer_identities
        link_customer_identity(
            customer_id=customer_id,
            channel=channel,
            identity_value=sender_id
        )
        print(f"   [+] Đã map định danh {channel}:{sender_id} với Customer #{customer_id}")

        # 1.3. Quản lý hội thoại & lưu tin nhắn
        conv_id = get_or_create_conversation(
            channel=channel,
            channel_conversation_id=sender_id,
            customer_id=customer_id,
            sender_name=sender_name,
            sender_avatar=sender_avatar
        )
        save_chat_message(
            conversation_id=conv_id,
            sender_type="customer",
            content=text,
            has_extracted_order=True,
            external_message_id=source_order_id
        )

        # 1.4. Tổng hợp ngữ cảnh từ các tin nhắn trước trong cùng hội thoại (nếu tin hiện tại chỉ có SĐT)
        # Task A.2: Chỉ quét các tin nhắn phát sinh SAU thời điểm chốt đơn gần nhất để chống rò rỉ sản phẩm đơn cũ!
        items = list(extracted["items"])
        if not items or "Chưa rõ" in address:
            last_closed_at = get_last_closed_order_time(customer_id, channel=channel)
            recent_msgs = get_recent_customer_messages(conv_id, limit=6, since=last_closed_at)
            for prev_text in recent_msgs:
                if prev_text == text:
                    continue
                prev_ext = extract_order_from_text(prev_text)
                if prev_ext.get("intent") == "cancel":
                    continue
                if not items and prev_ext.get("items"):
                    items = prev_ext["items"]
                    print(f"   [+] Đã khôi phục {len(items)} sản phẩm từ tin nhắn trước trong chu kỳ đơn hiện tại!")
                if "Chưa rõ" in address and prev_ext.get("shipping_address"):
                    address = prev_ext["shipping_address"]
                    city = prev_ext.get("shipping_city") or city
                    print(f"   [+] Đã khôi phục địa chỉ '{address}' từ tin nhắn trước trong chu kỳ đơn hiện tại!")

        if not items:
            # ⚠️ Không bóc tách được sản phẩm: điền sản phẩm GỢI Ý MẶC ĐỊNH
            items = [{
                "sku": "AW-HOOD-WWLH-L",
                "name": "Walkerworld Logo Hoodie - Size L (⚠ Gợi ý mặc định - Cần nhân viên xác nhận)",
                "quantity": 1,
                "price": 250000.0,
                "unit_price": 250000.0
            }]

        total_amount = sum(
            item.get("unit_price", item.get("price", 0.0)) * item.get("quantity", 1) for item in items
        )

        # 1.5. Sinh hoặc Cập nhật ĐƠN NHÁP (status = 'draft')
        existing_draft = get_existing_draft_order(customer_id, channel=channel)
        if existing_draft:
            order_code = update_silver_draft_order(
                order_id=existing_draft["id"],
                raw_order_id=raw_order_id,
                shipping_name=default_name,
                shipping_phone=phone,
                shipping_address=address,
                shipping_city=city,
                items=items,
                total_amount=total_amount,
                note=f"Đơn nháp {channel_title} cập nhật từ tin nhắn mới (Độ tin cậy: {extracted['confidence_score']*100:.0f}%)"
            )
            print(f"   🔄 [CẬP NHẬT ĐƠN NHÁP THÀNH CÔNG] Đã cập nhật vào Đơn ID #{existing_draft['id']} (Mã: {order_code})")
        else:
            order_code = create_silver_order(
                raw_order_id=raw_order_id,
                source_channel=channel,
                source_order_id=source_order_id,
                customer_id=customer_id,
                shipping_name=default_name,
                shipping_phone=phone,
                shipping_address=address,
                shipping_city=city,
                items=items,
                total_amount=total_amount,
                status="draft",
                note=f"Đơn nháp {channel_title} sinh tự động từ tin nhắn chat (Độ tin cậy: {extracted['confidence_score']*100:.0f}%)"
            )
            print(f"   🟡 [SINH ĐƠN NHÁP THÀNH CÔNG] Mã đơn: {order_code} (Status: 'draft')")

    # NHÁNH 2: Tin nhắn KHÔNG chứa SĐT (hoặc tin nhắn báo hủy)
    else:
        customer_id = get_customer_id_by_identity(channel, sender_id)
        existing_draft = get_existing_draft_order(customer_id, channel=channel) if customer_id else None

        new_items = extracted.get("items") or None
        new_addr = extracted.get("shipping_address")
        new_city = extracted.get("shipping_city")

        # Kiểm tra  khi khách ĐỔI ĐỊA CHỈ trên đơn nháp đã có sẵn địa chỉ thật
        old_addr = (existing_draft.get("shipping_address") or "") if existing_draft else ""
        is_address_conflict = bool(
            existing_draft
            and new_addr
            and old_addr
            and "Chưa rõ" not in old_addr
            and new_addr.strip().lower() != old_addr.strip().lower()
            and not new_items
        )

        has_enrichment = bool(
            customer_id
            and extracted.get("intent") != "cancel"
            and not _is_pure_inquiry(text)
            and not is_address_conflict
            and (new_items or new_addr)
        )

        conv_id = get_or_create_conversation(
            channel=channel,
            channel_conversation_id=sender_id,
            customer_id=customer_id,
            sender_name=sender_name,
            sender_avatar=sender_avatar
        )
        save_chat_message(
            conversation_id=conv_id,
            sender_type="customer",
            content=text,
            has_extracted_order=has_enrichment,
            external_message_id=source_order_id
        )

        # Trường hợp khách nhắn địa chỉ mới trên đơn nháp đã có sẵn địa chỉ -> Giữ nguyên địa chỉ cũ, ghi chú để nhân viên xác nhận
        if is_address_conflict and existing_draft:
            warn_note = f"Khách nhắn địa chỉ mới: {new_addr} — vui lòng xác nhận lại với khách trước khi chốt đơn."
            update_silver_draft_order(
                order_id=existing_draft["id"],
                raw_order_id=raw_order_id,
                note=warn_note
            )
            print(
                f"   [!] Khách đổi địa chỉ ('{new_addr}'): "
                f"Đã ghi chú lên Đơn nháp #{existing_draft['id']} để nhân viên xác nhận."
            )

        # Nếu khách ĐÃ định danh từ tin trước và nhắn bổ sung sản phẩm / địa chỉ thiếu -> Cập nhật draft hoặc tạo draft mới (Task A.1)
        elif has_enrichment:
            if existing_draft:
                if new_addr:
                    get_or_create_customer(
                        phone=existing_draft["shipping_phone"],
                        full_name=sender_name or existing_draft["shipping_name"],
                        address=new_addr,
                        city=new_city or existing_draft["shipping_city"]
                    )
                order_code = update_silver_draft_order(
                    order_id=existing_draft["id"],
                    raw_order_id=raw_order_id,
                    shipping_name=sender_name,
                    shipping_phone=existing_draft["shipping_phone"],
                    shipping_address=new_addr,
                    shipping_city=new_city,
                    items=new_items,
                    note=f"Đơn nháp {channel_title} bổ sung thông tin từ hội thoại nhiều tin nhắn"
                )
                print(f"   🔄 [BỔ SUNG ĐƠN NHÁP MULTI-TURN] Đã cập nhật Đơn #{existing_draft['id']} ({order_code}) từ tin nhắn không lặp lại SĐT!")
            elif new_items and not _is_pure_inquiry(text):
                # Task A.1: Khách quen đã từng chốt đơn cũ, nay nhắn mua tiếp không lặp lại SĐT -> Tự tạo đơn nháp MỚI!
                cust_profile = get_customer_by_id(customer_id)
                if cust_profile and cust_profile.get("phone"):
                    saved_phone = cust_profile["phone"]
                    final_name = sender_name or cust_profile.get("full_name") or f"Khách {channel_title} ({sender_id[-6:]})"
                    final_addr = new_addr or cust_profile.get("shipping_address") or "Chưa rõ địa chỉ (Cần nhân viên bổ sung)"
                    final_city = new_city or cust_profile.get("shipping_city") or "Chưa rõ"
                    if new_addr:
                        get_or_create_customer(
                            phone=saved_phone,
                            full_name=final_name,
                            address=final_addr,
                            city=final_city
                        )
                    new_total = sum(
                        item.get("unit_price", item.get("price", 0.0)) * item.get("quantity", 1) for item in new_items
                    )
                    order_code = create_silver_order(
                        raw_order_id=raw_order_id,
                        source_channel=channel,
                        source_order_id=source_order_id,
                        customer_id=customer_id,
                        shipping_name=final_name,
                        shipping_phone=saved_phone,
                        shipping_address=final_addr,
                        shipping_city=final_city,
                        items=new_items,
                        total_amount=new_total,
                        status="draft",
                        note=f"Đơn nháp mới (khách quen {channel_title} đặt mua tiếp không cần lặp lại SĐT)"
                    )
                    print(f"   🟡 [SINH ĐƠN NHÁP MỚI - KHÁCH QUEN] Mã đơn: {order_code} (SĐT lưu sẵn: {saved_phone})")
                else:
                    print(f"   [+] Đã lưu tin nhắn vào Conversation #{conv_id} (Không tìm thấy SĐT lưu sẵn của khách #{customer_id}).")
            else:
                print(f"   [+] Đã lưu tin nhắn vào Conversation #{conv_id} (Khách #{customer_id} hỏi tư vấn / chưa có đơn nháp đang mở).")
        else:
            print(f"   ℹ️  Đã lưu tin nhắn vào Conversation #{conv_id} chờ nhân viên tư vấn.")

    # Cập nhật Tầng Bronze -> 'processed'
    update_bronze_status(raw_order_id, "processed")
    print(f"   [+] Đã cập nhật Tầng Bronze (raw_orders #{raw_order_id}) -> 'processed'")
    print("=" * 70 + "\n")


def handle_facebook_message(data: dict):
    """Handler xử lý tin nhắn Facebook Messenger"""
    process_social_chat_message(data, default_channel="facebook")
