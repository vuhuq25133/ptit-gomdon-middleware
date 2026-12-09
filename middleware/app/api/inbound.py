from fastapi import APIRouter

from app.api.landing_page import router as landing_page_router
from app.api.facebook import router as facebook_router
from app.api.zalo import router as zalo_router
# from app.api.marketplace import router as marketplace_router

# Router tổng /inbound
router = APIRouter(prefix="/inbound")

# Tích hợp kênh Landing Page
router.include_router(landing_page_router)

# Tích hợp kênh Facebook Messenger
router.include_router(facebook_router)

# Tích hợp kênh Zalo (zca-js Bridge / Zalo OA)
router.include_router(zalo_router)

# Tích hợp kênh Sàn TMĐT (Shopee & TikTok Shop)
