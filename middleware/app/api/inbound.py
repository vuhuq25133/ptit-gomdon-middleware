from fastapi import APIRouter

from app.api.landing_page import router as landing_page_router
from app.api.social.facebook import router as facebook_router
from app.api.social.zalo import router as zalo_router
from app.api.marketplace.shopee import router as shopee_router
from app.api.marketplace.tiktok import router as tiktok_router
from app.api.vietship import router as vietship_router

# Router tổng /inbound
router = APIRouter(prefix="/inbound")

# Tích hợp kênh Landing Page
router.include_router(landing_page_router)

# Tích hợp kênh Facebook Messenger
router.include_router(facebook_router)

# Tích hợp kênh Zalo (zca-js Bridge / Zalo OA)
router.include_router(zalo_router)

# Tích hợp kênh Sàn TMĐT Shopee
router.include_router(shopee_router)

# Tích hợp kênh Sàn TMĐT TikTok Shop
router.include_router(tiktok_router)

# Luồng ngược ⑦: Callback trạng thái vận chuyển từ VietShip
router.include_router(vietship_router)
