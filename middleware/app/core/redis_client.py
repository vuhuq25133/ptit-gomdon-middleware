import redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from app.core.config import settings

_redis_client = None


def get_redis_client():
    """Khởi tạo client Redis dùng chung với timeout ngắn và không retry dài để tránh treo Worker."""
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.Redis(
            host=settings.REDIS_HOST,
            port=settings.REDIS_PORT,
            password=settings.REDIS_PASSWORD or None,
            decode_responses=True,
            socket_connect_timeout=1.0,
            socket_timeout=1.0,
            retry=Retry(NoBackoff(), 0),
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


def check_rate_limit(scope: str, identifier: str, max_requests: int, window_seconds: int) -> tuple[bool, int]:
    """Đếm số lượt gọi theo cửa sổ thời gian trên Redis (fail-open khi Redis tạm tắt)."""
    try:
        client = get_redis_client()
        key = f"rl:{scope}:{identifier}"
        current = client.incr(key)
        if current == 1:
            client.expire(key, window_seconds)
        remaining = max(0, max_requests - current)
        return current <= max_requests, remaining
    except Exception as e:
        print(f"[!] Cảnh báo Redis rate-limit ({e}), tạm cho qua.")
        return True, max_requests
