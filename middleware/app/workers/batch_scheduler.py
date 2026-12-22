import threading
from datetime import datetime
from typing import Optional

from app.core.config import settings
from app.core.database import get_db
from app.services.batch_dispatcher import _get_tz, dispatch_pending_batch

# Khóa advisory toàn cục chống chạy trùng lịch khi mở nhiều Worker 
BATCH_SCHEDULER_LOCK_ID = 88002026


def resolve_due_slot(now: datetime, last_slot: Optional[str]) -> Optional[str]:
    """Trả về mã khung giờ cần chạy nếu đã đến giờ Cut-off hoặc hết chu kỳ demo."""
    tz = _get_tz()
    cur_vn = now.astimezone(tz)
    demo_sec = settings.BATCH_DEMO_INTERVAL_SECONDS

    if demo_sec > 0:
        bucket = int(cur_vn.timestamp() // demo_sec)
        slot_key = f"DEMO_{bucket}"
        return slot_key if slot_key != last_slot else None

    hhmm = cur_vn.strftime("%H:%M")
    if hhmm in settings.BATCH_CUTOFF_TIMES:
        slot_key = f"CUTOFF_{cur_vn.strftime('%Y%m%d_%H%M')}"
        return slot_key if slot_key != last_slot else None
    return None


def run_scheduled_dispatch_with_lock(slot_key: str) -> Optional[dict]:
    """Bọc pg_try_advisory_lock đảm bảo chỉ 1 Worker thực thi cắt đợt khi chạy nhièu consumer hoặc mở nhiều Worker."""
    with get_db() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s) AS locked;", (BATCH_SCHEDULER_LOCK_ID,))
        locked = bool((cur.fetchone() or {}).get("locked"))
        if not locked:
            return None
        try:
            return dispatch_pending_batch(trigger=f"scheduled:{slot_key}")
        finally:
            cur.execute("SELECT pg_advisory_unlock(%s);", (BATCH_SCHEDULER_LOCK_ID,))


def start_batch_scheduler_thread(stop_event: threading.Event) -> threading.Thread:
    """Khởi động luồng lập lịch cắt đợt tự động (11:30 / 16:30 / 21:00 hoặc chu kỳ demo)."""
    poll_sec = 5 if settings.BATCH_DEMO_INTERVAL_SECONDS > 0 else 15

    def _loop():
        # Bỏ qua bucket khởi động đầu tiên ở chế độ demo để tránh bắn ngay lập tức khi vừa bật máy
        last_slot = (
            f"DEMO_{int(datetime.now(_get_tz()).timestamp() // settings.BATCH_DEMO_INTERVAL_SECONDS)}"
            if settings.BATCH_DEMO_INTERVAL_SECONDS > 0
            else None
        )
        mode_desc = (
            f"demo mỗi {settings.BATCH_DEMO_INTERVAL_SECONDS}s"
            if settings.BATCH_DEMO_INTERVAL_SECONDS > 0
            else f"Cut-off {', '.join(settings.BATCH_CUTOFF_TIMES)} ({settings.BATCH_TIMEZONE})"
        )
        print(f"[*] [BATCH SCHEDULER] Da bat lich gom dot tu dong: {mode_desc}")

        while not stop_event.wait(poll_sec):
            try:
                due_slot = resolve_due_slot(datetime.now(_get_tz()), last_slot)
                if not due_slot:
                    continue
                last_slot = due_slot
                res = run_scheduled_dispatch_with_lock(due_slot)
                if res and res.get("dispatched_orders", 0) > 0:
                    print(
                        f"[+] [BATCH SCHEDULER] Cut-off {due_slot} -> "
                        f"{res['dispatched_orders']} don / {res['dispatched_parcels']} kien ({res['batch_id']})"
                    )
            except Exception as exc:
                print(f"[!] [BATCH SCHEDULER] Loi chu ky cat dot: {exc}")

    t = threading.Thread(target=_loop, name="batch-cutoff-scheduler", daemon=True)
    t.start()
    return t
