import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, Optional

from app.core.config import settings

FB_GRAPH_VERSION = os.getenv("FB_GRAPH_VERSION", "v20.0")
FB_PAGE_ID = os.getenv("FB_PAGE_ID", "100234567")

# Dữ liệu Mock dự phòng khi chạy offline hoặc test kịch bản
MOCK_FACEBOOK_PROFILES: Dict[str, Dict[str, str]] = {
    "PSID_99887766": {
        "name": "Nguyễn Văn An",
        "avatar": "https://images.unsplash.com/photo-1535713875002-d1d0cf377fde?w=100&h=100&fit=crop&crop=faces"
    },
    "PSID_11223344": {
        "name": "Trần Thu Trang",
        "avatar": "https://images.unsplash.com/photo-1494790108377-be9c29b29330?w=100&h=100&fit=crop&crop=faces"
    },
    "PSID_55667788": {
        "name": "Lê Hoàng Long",
        "avatar": "https://images.unsplash.com/photo-1570295999919-56ceb5ecca61?w=100&h=100&fit=crop&crop=faces"
    }
}


def _graph_get_json(path: str, params: Dict[str, str], timeout: float = 4.0) -> Optional[dict]:
    query = urllib.parse.urlencode(params)
    url = f"https://graph.facebook.com/{FB_GRAPH_VERSION}/{path}?{query}"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if 200 <= resp.getcode() < 300:
                return json.loads(resp.read().decode("utf-8") or "{}")
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ValueError):
        return None
    return None


def _lookup_name_from_conversations(psid: str, token: str) -> Optional[str]:
    """Lấy tên thật qua /me/conversations?platform=messenger&user_id={psid} (hoạt động ngay với pages_messaging)."""
    data = _graph_get_json(
        "me/conversations",
        {"platform": "messenger", "user_id": psid, "fields": "participants", "access_token": token},
    )
    if not data:
        return None
    for conv in data.get("data") or []:
        participants = (conv.get("participants") or {}).get("data") or []
        for person in participants:
            if str(person.get("id") or "") == str(psid) and person.get("name"):
                return str(person["name"]).strip()
    return None


def fetch_facebook_user_profile(psid: str) -> Dict[str, Optional[str]]:
    """Lấy thông tin người dùng Messenger: ưu tiên Profile API, tự fallback sang Conversations API."""
    token = settings.FB_PAGE_ACCESS_TOKEN or os.getenv("FB_PAGE_ACCESS_TOKEN", "")
    default_avatar = f"https://api.dicebear.com/7.x/bottts/svg?seed={psid}"

    if token and token != "your_fb_page_access_token" and not psid.startswith(("PSID_", "FB_")):
        # Cách 1: Gọi trực tiếp User Profile API (nếu App đã cấp quyền đầy đủ)
        data = _graph_get_json(
            psid,
            {"fields": "first_name,last_name,name,profile_pic", "access_token": token},
        )
        if data:
            name = data.get("name") or f"{data.get('first_name', '')} {data.get('last_name', '')}".strip()
            if name:
                return {
                    "name": name,
                    "avatar": data.get("profile_pic") or default_avatar,
                    "psid": psid,
                }

        # Cách 2: Fallback chuẩn Meta Graph v20 — lấy tên thật từ danh sách participants của hội thoại
        conv_name = _lookup_name_from_conversations(psid, token)
        if conv_name:
            return {
                "name": conv_name,
                "avatar": default_avatar,
                "psid": psid,
            }

    if psid in MOCK_FACEBOOK_PROFILES:
        profile = MOCK_FACEBOOK_PROFILES[psid]
        return {
            "name": profile["name"],
            "avatar": profile["avatar"],
            "psid": psid,
        }

    short_id = psid[-6:] if len(psid) >= 6 else psid
    return {
        "name": f"Khách Facebook ({short_id})",
        "avatar": default_avatar,
        "psid": psid,
    }


def get_meta_business_inbox_url(psid: str, page_id: Optional[str] = None) -> str:
    """Tạo đường dẫn mở cuộc trò chuyện trực tiếp trong Meta Business Suite Inbox."""
    target_page = page_id or FB_PAGE_ID
    return f"https://business.facebook.com/latest/inbox/messenger?asset_id={target_page}&selected_item_id={psid}"
