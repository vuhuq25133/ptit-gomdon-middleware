from typing import Any, Dict

from app.services.vietship_status_service import apply_vietship_status_callback


def handle_vietship_status_callback(data: Dict[str, Any]) -> Dict[str, Any]:
    """Handler tiêu thụ sự kiện callback trạng thái vận chuyển từ VietShip."""
    return apply_vietship_status_callback(data)
