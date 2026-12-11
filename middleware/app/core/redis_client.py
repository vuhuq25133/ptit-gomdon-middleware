import redis
from app.core.config import settings

_redis_client = None


def get_redis_client():
    """Khởi tạo client Redis dùng chung với timeout ngắn để tránh treo Worker."""
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.Redis(
            host=settings.REDIS_HOST,
            port=settings.REDIS_PORT,
            password=settings.REDIS_PASSWORD,
            decode_responses=True,
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
        )
    return _redis_client


def check_and_set_dedup(key: str, expire_seconds: int = 30) -> bool:
    """Chống bấm đúp bằng Redis SETNX (fallback cho qua nếu Redis ngắt kết nối)."""
    try:
        is_new = get_redis_client().set(f"dedup:{key}", "1", ex=expire_seconds, nx=True)
        return bool(is_new)
    except Exception as e:
        print(f"[!] Cảnh báo Redis dedup ({e}), bỏ qua khóa tạm.")
        return True
