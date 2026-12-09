"""
Inbound Ingestion Gateway (Router Aggregator)
=============================================
Tập hợp các luồng tiếp nhận đơn hàng đa kênh:
- Landing Page:   /inbound/landing-page (REST API)
- Facebook:       /inbound/facebook/webhook (Meta Graph API Webhook)
- Zalo:           /inbound/zalo/webhook (zca-js Bridge / Zalo OA Webhook)
"""
from fastapi import APIRouter

from app.api.landing_page import router as landing_page_router
from app.api.facebook import router as facebook_router
from app.api.zalo import router as zalo_router
# from app.api.marketplace import router as marketplace_router

# Router tổng /inbound
router = APIRouter(prefix="/inbound")

# 1. Tích hợp kênh Landing Page
router.include_router(landing_page_router)

# 2. Tích hợp kênh Facebook Messenger
router.include_router(facebook_router)

# 3. Tích hợp kênh Zalo (zca-js Bridge / Zalo OA)
router.include_router(zalo_router)

# 4. Tích hợp kênh Sàn TMĐT (Shopee & TikTok Shop)
# router.include_router(marketplace_router)
