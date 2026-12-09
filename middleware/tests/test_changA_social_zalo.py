"""
BỘ KIỂM THỬ TỰ ĐỘNG CHẶNG A (TASK A.1, A.2, A.3 & LUỒNG ZALO)
=============================================================
Kiểm chứng toàn bộ 3 bản vá ở Mắt xích ⑤ và luồng Zalo (không phụ thuộc DB đang bật):
  1. [A.1] Khách quen sau khi chốt đơn nhắn mua tiếp KHÔNG lặp SĐT -> Tự tạo đơn nháp mới.
  2. [A.1 Guard] Khách quen nhắn hỏi giá / hỏi còn hàng -> KHÔNG tạo nhầm đơn nháp mới.
  3. [A.2] Chặn rò rỉ ngữ cảnh từ đơn đã chốt cũ sang đơn mới (lọc theo mốc `since = closed_at`).
  4. [A.2 Positive] Multi-turn chat trong cùng chu kỳ đơn mới (Tin 1 chọn áo -> Tin 2 nhắn SĐT) vẫn khôi phục chuẩn.
  5. [Zalo-2] Webhook Zalo chặn `is_self=True` (Self-Echo Loop) & Worker Zalo gộp khách xuyên kênh theo SĐT.
"""
import os
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

# Đảm bảo import được package `app`
MIDDLEWARE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if MIDDLEWARE_DIR not in sys.path:
    sys.path.insert(0, MIDDLEWARE_DIR)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from app.workers.handlers import facebook_handler as fh
from app.workers.handlers.zalo_handler import handle_zalo_message
from app.api.zalo import receive_zalo_webhook
from app.schemas.zalo import ZaloWebhookPayload


class FakeSocialStore:
    """Kho giả lập in-memory mô phỏng 100% hành vi PostgreSQL cho 5 bảng Social Chat"""

    def __init__(self):
        self.customers = {}          # id -> dict
        self.identities = {}         # (channel, uid) -> customer_id
        self.conversations = {}      # (channel, uid) -> id
        self.messages = []           # list of dicts {conv_id, sender_type, content, has_extracted_order, created_at}
        self.orders = []             # list of dicts {id, order_code, source_channel, customer_id, status, items, updated_at, ...}
        self.bronze_statuses = {}    # raw_order_id -> status
        self._now = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)

    def tick(self, minutes: int = 1):
        self._now += timedelta(minutes=minutes)
        return self._now

    def get_or_create_customer(self, phone, full_name, address, city, external_ref=None):
        for cid, c in self.customers.items():
            if c["phone"] == phone:
                if address and "Chưa rõ" not in address:
                    c["shipping_address"] = address
                if city and "Chưa rõ" not in city:
                    c["shipping_city"] = city
                return cid
        cid = len(self.customers) + 1
        self.customers[cid] = {
            "id": cid,
            "phone": phone,
            "full_name": full_name,
            "shipping_address": address,
            "shipping_city": city,
        }
        return cid

    def link_customer_identity(self, customer_id, channel, identity_value):
        self.identities[(channel, identity_value)] = customer_id

    def get_customer_id_by_identity(self, channel, identity_value):
        return self.identities.get((channel, identity_value))

    def get_customer_by_id(self, customer_id):
        return self.customers.get(customer_id)

    def get_or_create_conversation(self, channel, channel_conversation_id, customer_id=None, sender_name=None, sender_avatar=None):
        key = (channel, channel_conversation_id)
        if key not in self.conversations:
            self.conversations[key] = len(self.conversations) + 1
        return self.conversations[key]

    def save_chat_message(self, conversation_id, sender_type, content, has_extracted_order=False, external_message_id=None):
        self.messages.append({
            "conversation_id": conversation_id,
            "sender_type": sender_type,
            "content": content,
            "has_extracted_order": has_extracted_order,
            "external_message_id": external_message_id,
            "created_at": self._now,
        })
        return len(self.messages)

    def get_last_closed_order_time(self, customer_id, channel):
        closed = [
            o["updated_at"] for o in self.orders
            if o["customer_id"] == customer_id and o["source_channel"] == channel and o["status"] != "draft"
        ]
        return max(closed) if closed else None

    def get_recent_customer_messages(self, conversation_id, limit=6, since=None):
        filtered = [
            m for m in self.messages
            if m["conversation_id"] == conversation_id
            and m["sender_type"] == "customer"
            and (since is None or m["created_at"] > since)
        ]
        return [m["content"] for m in filtered[-limit:]]

    def get_existing_draft_order(self, customer_id, channel="facebook"):
        drafts = [
            o for o in self.orders
            if o["customer_id"] == customer_id and o["source_channel"] == channel and o["status"] == "draft"
        ]
        return drafts[-1] if drafts else None

    def create_silver_order(self, **kwargs):
        oid = len(self.orders) + 1
        code = f"ORD_TEST_{oid:04d}"
        self.orders.append({
            "id": oid,
            "order_code": code,
            "updated_at": self._now,
            **kwargs,
        })
        return code

    def update_silver_draft_order(self, order_id, **kwargs):
        for o in self.orders:
            if o["id"] == order_id:
                if kwargs.get("items"):
                    o["items"] = kwargs["items"]
                if kwargs.get("shipping_address"):
                    o["shipping_address"] = kwargs["shipping_address"]
                if kwargs.get("shipping_city"):
                    o["shipping_city"] = kwargs["shipping_city"]
                if kwargs.get("note"):
                    o["note"] = kwargs["note"]
                o["updated_at"] = self._now
                return o["order_code"]
        return ""

    def close_order(self, order_id, status="processing"):
        self.tick(2)
        for o in self.orders:
            if o["id"] == order_id:
                o["status"] = status
                o["updated_at"] = self._now

    def update_bronze_status(self, raw_order_id, status, error_message=None):
        self.bronze_statuses[raw_order_id] = status


def run_with_store(store: FakeSocialStore, fn, *args, **kwargs):
    with (
        patch.object(fh, "get_or_create_customer", side_effect=store.get_or_create_customer),
        patch.object(fh, "link_customer_identity", side_effect=store.link_customer_identity),
        patch.object(fh, "get_customer_id_by_identity", side_effect=store.get_customer_id_by_identity),
        patch.object(fh, "get_customer_by_id", side_effect=store.get_customer_by_id),
        patch.object(fh, "get_last_closed_order_time", side_effect=store.get_last_closed_order_time),
        patch.object(fh, "get_or_create_conversation", side_effect=store.get_or_create_conversation),
        patch.object(fh, "save_chat_message", side_effect=store.save_chat_message),
        patch.object(fh, "get_recent_customer_messages", side_effect=store.get_recent_customer_messages),
        patch.object(fh, "get_existing_draft_order", side_effect=store.get_existing_draft_order),
        patch.object(fh, "create_silver_order", side_effect=store.create_silver_order),
        patch.object(fh, "update_silver_draft_order", side_effect=store.update_silver_draft_order),
        patch.object(fh, "update_bronze_status", side_effect=store.update_bronze_status),
        patch.object(fh, "fetch_facebook_user_profile", return_value={"name": "Án Đồ", "avatar": None}),
    ):
        return fn(*args, **kwargs)


def test_1_repeat_buyer_without_phone_creates_new_draft():
    store = FakeSocialStore()
    # Đơn 1: Án Đồ đặt 1 áo Walkers United Team Jersey size L kèm SĐT
    run_with_store(store, fh.handle_facebook_message, {
        "raw_order_id": 1,
        "source_channel": "facebook",
        "source_order_id": "FB_MSG_1",
        "sender_id": "PSID_ANDO",
        "text": "Cho mình 1 áo Walkers United Team Jersey size L về 45 Lê Duẩn, Đà Nẵng, sđt 0905111222",
    })
    assert len(store.orders) == 1
    assert store.orders[0]["status"] == "draft"

    # Nhân viên bấm chốt đơn 1 -> status = 'processing'
    store.close_order(store.orders[0]["id"], status="processing")

    # Đơn 2: Hôm sau Án Đồ nhắn mua tiếp KHÔNG lặp lại SĐT
    store.tick(5)
    run_with_store(store, fh.handle_facebook_message, {
        "raw_order_id": 2,
        "source_channel": "facebook",
        "source_order_id": "FB_MSG_2",
        "sender_id": "PSID_ANDO",
        "text": "Lấy thêm 1 áo Walker Core Hoodie size M nhé shop",
    })
    assert len(store.orders) == 2, f"Kỳ vọng sinh đơn nháp mới thứ 2, thực tế chỉ có {len(store.orders)} đơn!"
    order2 = store.orders[1]
    assert order2["status"] == "draft"
    assert order2["shipping_phone"] == "0905111222"
    assert order2["items"][0]["sku"] == "AW-HOOD-WCH-M"
    assert order2["shipping_city"] == "Đà Nẵng"
    print("✅ [PASS] Kịch bản 1 (Task A.1): Khách quen nhắn mua tiếp KHÔNG lặp SĐT -> Tự tạo đơn nháp mới (AW-HOOD-WCH-M)!")


def test_2_repeat_buyer_pure_inquiry_does_not_create_draft():
    store = FakeSocialStore()
    run_with_store(store, fh.handle_facebook_message, {
        "raw_order_id": 10,
        "source_channel": "facebook",
        "source_order_id": "FB_MSG_10",
        "sender_id": "PSID_ANDO",
        "text": "Đặt 1 áo Walker Core Hoodie size L, sđt 0905111222, giao 12 Chùa Bộc, Hà Nội",
    })
    store.close_order(store.orders[0]["id"], status="processing")

    # Khách quen chỉ hỏi giá / hỏi còn hàng -> KHÔNG được tự sinh đơn nháp rác
    store.tick(5)
    run_with_store(store, fh.handle_facebook_message, {
        "raw_order_id": 11,
        "source_channel": "facebook",
        "source_order_id": "FB_MSG_11",
        "sender_id": "PSID_ANDO",
        "text": "Shop ơi áo Walker Core Hoodie size M giá bao nhiêu?",
    })
    assert len(store.orders) == 1, "Câu hỏi giá KHÔNG được tạo nhầm đơn nháp mới!"
    assert store.messages[-1]["has_extracted_order"] is False
    print("✅ [PASS] Kịch bản 2 (Task A.1 Guard): Khách quen hỏi giá/còn hàng -> Không tạo nhầm đơn nháp mới!")


def test_3_no_context_leak_from_previous_closed_order():
    store = FakeSocialStore()
    # Chu kỳ Đơn 1: Khách đặt áo Walkers United Team Jersey size L
    run_with_store(store, fh.handle_facebook_message, {
        "raw_order_id": 20,
        "source_channel": "facebook",
        "source_order_id": "FB_MSG_20",
        "sender_id": "PSID_ANDO",
        "text": "Đặt 1 áo Walkers United Team Jersey size L về 45 Lê Duẩn, Đà Nẵng, sđt 0905111222",
    })
    assert store.orders[0]["items"][0]["sku"] == "AW-SHIRT-WUTJ-L"

    # Chốt Đơn 1 lúc T1
    store.close_order(store.orders[0]["id"], status="processing")

    # Chu kỳ Đơn 2 (sau T1): Khách nhắn mỗi SĐT mà chưa nói sản phẩm -> KHÔNG được bốc lại AW-SHIRT-WUTJ-L của đơn cũ!
    store.tick(5)
    run_with_store(store, fh.handle_facebook_message, {
        "raw_order_id": 21,
        "source_channel": "facebook",
        "source_order_id": "FB_MSG_21",
        "sender_id": "PSID_ANDO",
        "text": "SĐT mình vẫn là 0905111222 nhé shop",
    })
    assert len(store.orders) == 2
    leaked_sku = store.orders[1]["items"][0]["sku"]
    assert leaked_sku != "AW-SHIRT-WUTJ-L", f"Bị rò rỉ SKU đơn cũ ({leaked_sku}) sang đơn mới!"
    assert "Gợi ý mặc định" in store.orders[1]["items"][0]["name"]
    print("✅ [PASS] Kịch bản 3 (Task A.2): Chặn triệt để rò rỉ sản phẩm từ đơn đã chốt cũ sang đơn mới!")


def test_4_multiturn_within_new_cycle_still_works():
    store = FakeSocialStore()
    # Đơn 1 đã chốt
    run_with_store(store, fh.handle_facebook_message, {
        "raw_order_id": 30,
        "source_channel": "facebook",
        "source_order_id": "FB_MSG_30",
        "sender_id": "PSID_NEW",
        "text": "Đặt 1 áo Walkers United Team Jersey size L, sđt 0911222333, giao Hà Nội",
    })
    store.close_order(store.orders[0]["id"], status="processing")

    # Đơn 2 (sau khi chốt đơn 1): Khách mới (chưa định danh trên kênh Zalo) nhắn 2 tin liên tiếp
    store.tick(5)
    run_with_store(store, handle_zalo_message, {
        "raw_order_id": 31,
        "source_channel": "zalo",
        "source_order_id": "ZL_MSG_31",
        "sender_id": "ZALO_UID_01",
        "sender_name": "Minh Zalo",
        "text": "Cho mình lấy 2 áo Walker Core Hoodie size XL nha",
    })
    assert len(store.orders) == 1  # Chưa có SĐT trên Zalo -> chưa sinh đơn

    store.tick(1)
    run_with_store(store, handle_zalo_message, {
        "raw_order_id": 32,
        "source_channel": "zalo",
        "source_order_id": "ZL_MSG_32",
        "sender_id": "ZALO_UID_01",
        "sender_name": "Minh Zalo",
        "text": "SĐT 0911222333 giao 122 Hoàng Quốc Việt, Hà Nội",
    })
    assert len(store.orders) == 2
    zalo_order = store.orders[1]
    assert zalo_order["source_channel"] == "zalo"
    assert zalo_order["customer_id"] == store.orders[0]["customer_id"], "Phải gộp chung 1 customer_id xuyên kênh FB + Zalo!"
    assert zalo_order["items"][0]["sku"] == "AW-HOOD-WCH-XL"
    assert zalo_order["items"][0]["quantity"] == 2
    print("✅ [PASS] Kịch bản 4 (Task A.2 + Zalo Cross-Channel Dedup): Khôi phục Multi-turn chuẩn & gộp khách xuyên kênh FB + Zalo về chung 1 customer_id!")


def test_5_zalo_webhook_blocks_self_echo():
    resp = receive_zalo_webhook(ZaloWebhookPayload(
        event_name="user_send_text",
        message_id="ZL_ECHO_1",
        sender_id="84987654321",
        text="Shop đã nhận đơn của bạn nhé",
        is_self=True,
    ))
    assert resp.status == "IGNORED_SELF_ECHO"
    assert resp.processed_messages == 0
    print("✅ [PASS] Kịch bản 5 (Task Zalo-1/2): Cổng /inbound/zalo/webhook chặn 100% tin nhắn tự gửi (is_self=True)!")


def test_6_neutral_phone_change_in_same_chat_with_open_draft():
    store = FakeSocialStore()
    run_with_store(store, fh.handle_facebook_message, {
        "raw_order_id": 60,
        "source_channel": "facebook",
        "source_order_id": "FB_MSG_60",
        "sender_id": "PSID_ANDO",
        "text": "Cho mình đặt 1 áo Walker Core Hoodie size XL, sđt 0905111222, giao 45 Lê Duẩn, Đà Nẵng",
    })
    assert len(store.customers) == 1
    assert len(store.orders) == 1

    # Trong cùng 1 khung chat, khách nhắn đổi SĐT -> PA 2 Trung lập: KHÔNG tạo khách/đơn mới, KHÔNG dán nhãn, ghi note cảnh báo
    store.tick(1)
    run_with_store(store, fh.handle_facebook_message, {
        "raw_order_id": 61,
        "source_channel": "facebook",
        "source_order_id": "FB_MSG_61",
        "sender_id": "PSID_ANDO",
        "text": "sđt là 0912345678 nhé",
    })
    assert len(store.customers) == 1, "KHÔNG được đẻ thêm khách hàng ma khi đổi SĐT!"
    assert len(store.orders) == 1, "KHÔNG được đẻ thêm đơn nháp ma khi đổi SĐT!"
    assert store.orders[0]["shipping_phone"] == "0905111222", "KHÔNG tự ghi đè SĐT cũ!"
    assert "0912345678" in store.orders[0]["note"], "Phải ghi cảnh báo SĐT mới vào note cho nhân viên!"
    assert store.messages[-1]["has_extracted_order"] is False, "KHÔNG được dán nhãn 'Đã trích xuất đơn'!"
    print("✅ [PASS] Kịch bản 6 (PA 2 - Đổi SĐT cùng khung chat): Không đẻ đơn ma, không dán nhãn sai, ghi cảnh báo vào note!")


def test_7_neutral_address_change_in_same_chat_with_open_draft():
    store = FakeSocialStore()
    run_with_store(store, fh.handle_facebook_message, {
        "raw_order_id": 70,
        "source_channel": "facebook",
        "source_order_id": "FB_MSG_70",
        "sender_id": "PSID_ANDO",
        "text": "Cho mình đặt 1 áo Walker Core Hoodie size XL, sđt 0905111222, giao 45 Lê Duẩn, Đà Nẵng",
    })
    store.tick(1)
    run_with_store(store, fh.handle_facebook_message, {
        "raw_order_id": 71,
        "source_channel": "facebook",
        "source_order_id": "FB_MSG_71",
        "sender_id": "PSID_ANDO",
        "text": "đổi địa chỉ: 99 Nguyễn Huệ, Huế nhé",
    })
    assert len(store.orders) == 1
    assert store.orders[0]["shipping_address"] == "45 Lê Duẩn, Đà Nẵng", "KHÔNG tự ghi đè địa chỉ cũ!"
    assert "99 Nguyễn Huệ" in store.orders[0]["note"]
    assert store.messages[-1]["has_extracted_order"] is False
    print("✅ [PASS] Kịch bản 7 (PA 2 - Đổi địa chỉ cùng khung chat): Giữ nguyên địa chỉ cũ, không dán nhãn sai, ghi cảnh báo vào note!")


def test_8_neutral_phone_only_change_after_closed_order():
    store = FakeSocialStore()
    run_with_store(store, fh.handle_facebook_message, {
        "raw_order_id": 80,
        "source_channel": "facebook",
        "source_order_id": "FB_MSG_80",
        "sender_id": "PSID_ANDO",
        "text": "Cho mình đặt 1 áo Walker Core Hoodie size XL, sđt 0905111222, giao 45 Lê Duẩn, Đà Nẵng",
    })
    store.close_order(store.orders[0]["id"], status="processing")

    store.tick(5)
    run_with_store(store, fh.handle_facebook_message, {
        "raw_order_id": 81,
        "source_channel": "facebook",
        "source_order_id": "FB_MSG_81",
        "sender_id": "PSID_ANDO",
        "text": "đổi sđt mới của mình sang 0912345678 nhé",
    })
    assert len(store.customers) == 1
    assert len(store.orders) == 1, "Chỉ đổi SĐT (không mua sản phẩm) thì không được tự đẻ đơn mới!"
    assert store.messages[-1]["has_extracted_order"] is False
    print("✅ [PASS] Kịch bản 8 (PA 2 - Chỉ đổi SĐT sau khi chốt đơn): Không tạo khách/đơn mới, không dán nhãn sai!")


if __name__ == "__main__":
    print("=" * 78)
    print("🧪 CHẠY BỘ KIỂM THỬ TỰ ĐỘNG CHẶNG A (TASK A.1, A.2, A.3, PA 2 & ZALO)")
    print("=" * 78)
    test_1_repeat_buyer_without_phone_creates_new_draft()
    test_2_repeat_buyer_pure_inquiry_does_not_create_draft()
    test_3_no_context_leak_from_previous_closed_order()
    test_4_multiturn_within_new_cycle_still_works()
    test_5_zalo_webhook_blocks_self_echo()
    test_6_neutral_phone_change_in_same_chat_with_open_draft()
    test_7_neutral_address_change_in_same_chat_with_open_draft()
    test_8_neutral_phone_only_change_after_closed_order()
    print("=" * 78)
    print("🎉 TẤT CẢ 8/8 KỊCH BẢN CHẶNG A, PA 2 TRUNG LẬP & ZALO ĐỀU VƯỢT QUA 100%!")
    print("=" * 78)
