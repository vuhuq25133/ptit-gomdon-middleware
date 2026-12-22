(() => {
  "use strict";

  const CART_KEY = "aw_storefront_cart_v1";
  const RECENT_ORDERS_KEY = "aw_storefront_recent_orders_v1";

  const PROVINCES_34 = [
    "Hà Nội", "Hồ Chí Minh", "Đà Nẵng", "Hải Phòng", "Cần Thơ", "Huế",
    "An Giang", "Bắc Ninh", "Cà Mau", "Cao Bằng", "Điện Biên", "Đắk Lắk",
    "Đồng Nai", "Đồng Tháp", "Gia Lai", "Hà Tĩnh", "Hưng Yên", "Khánh Hòa",
    "Lai Châu", "Lạng Sơn", "Lào Cai", "Lâm Đồng", "Nghệ An", "Ninh Bình",
    "Phú Thọ", "Quảng Ngãi", "Quảng Ninh", "Quảng Trị", "Sơn La", "Tây Ninh",
    "Thái Nguyên", "Thanh Hóa", "Tuyên Quang", "Vĩnh Long"
  ];

  const CATEGORY_LABELS = {
    all: "NEW IN & BỘ SƯU TẬP",
    shirt: "T-SHIRTS & JERSEYS",
    hoodie: "HOODIES & ZIP HOODIES",
    longsleeve: "LONGSLEEVES - ÁO DÀI TAY",
    jacket: "JACKETS - ÁO KHOÁC"
  };

  const STATUS_LABELS = {
    received: "Đã tiếp nhận đơn hàng",
    draft: "Đơn nháp chờ xác nhận",
    processing: "Đã xác nhận - Chờ gom đợt / soạn hàng",
    dispatching: "Đang điều phối sang VietShip",
    pushed_to_vietship: "Đã bàn giao VietShip",
    packed: "VietShip đã đóng gói",
    shipping: "Đang vận chuyển",
    delivered: "Giao hàng thành công",
    returned: "Đã hoàn hàng",
    cancelled: "Đơn hàng đã hủy"
  };

  const CHANNEL_LABELS = {
    landing_page: "AW Storefront",
    facebook: "Facebook Messenger",
    zalo: "Zalo",
    shopee: "Shopee",
    tiktok: "TikTok Shop"
  };

  const state = {
    view: "home",
    baseProducts: [],
    skuMap: {},
    promotions: { auto_tiers: [], vouchers: [] },
    stockLive: false,
    category: "all",
    search: "",
    inStockOnly: false,
    sortBy: "default",
    detailCode: null,
    detailSize: "L",
    detailImages: [],
    detailImgIdx: 0,
    cart: [],
    appliedVoucher: "",
    pricing: null,
    trackedOrder: null,
    trackedJustPlaced: false
  };

  const $ = (id) => document.getElementById(id);

  function fmtVnd(amount, suffix = " VNĐ") {
    return Math.round(Number(amount || 0)).toLocaleString("vi-VN") + suffix;
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(msg, isError = false) {
    const box = $("toastContainer");
    const el = document.createElement("div");
    el.className = "toast" + (isError ? " error" : "");
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(() => el.remove(), 3200);
  }

  function loadCart() {
    try {
      const raw = JSON.parse(localStorage.getItem(CART_KEY) || "[]");
      state.cart = Array.isArray(raw) ? raw.filter((x) => x && x.sku && x.quantity > 0) : [];
    } catch {
      state.cart = [];
    }
  }

  function saveCart() {
    localStorage.setItem(CART_KEY, JSON.stringify(state.cart));
    updateCartBadge();
  }

  function updateCartBadge() {
    const count = state.cart.reduce((s, it) => s + Number(it.quantity || 0), 0);
    const badge = $("headerCartBadge");
    badge.textContent = String(count);
    badge.classList.toggle("hidden", count <= 0);
  }

  function loadRecentOrders() {
    try {
      const raw = JSON.parse(localStorage.getItem(RECENT_ORDERS_KEY) || "[]");
      return Array.isArray(raw) ? raw : [];
    } catch {
      return [];
    }
  }

  function saveRecentOrder(entry) {
    const list = loadRecentOrders().filter((x) => x.order_code !== entry.order_code);
    list.unshift(entry);
    localStorage.setItem(RECENT_ORDERS_KEY, JSON.stringify(list.slice(0, 10)));
  }

  function populateCities() {
    const sel = $("coCity");
    sel.innerHTML = "";
    PROVINCES_34.forEach((city) => {
      const opt = document.createElement("option");
      opt.value = city;
      opt.textContent = city;
      sel.appendChild(opt);
    });
    sel.value = "Hà Nội";
  }

  async function fetchCatalogAndPromos() {
    try {
      const [catRes, promoRes] = await Promise.all([
        fetch("/inbound/landing-page/catalog"),
        fetch("/inbound/landing-page/promotions")
      ]);
      const cat = await catRes.json();
      state.baseProducts = cat.base_products || [];
      state.stockLive = Boolean(cat.stock_live);
      state.skuMap = {};
      (cat.skus || []).forEach((s) => {
        state.skuMap[s.sku] = s;
      });
      if (promoRes.ok) {
        const promo = await promoRes.json();
        state.promotions = {
          auto_tiers: promo.auto_tiers || [],
          vouchers: promo.vouchers || []
        };
      }
      renderPromoTicker();
      renderCatalogGrid();
      if (state.view === "detail" && state.detailCode) {
        renderDetailView(state.detailCode);
      }
      if (state.view === "cart") {
        await renderCartView();
      }
      if (state.view === "checkout") {
        await renderCheckoutView();
      }
    } catch (err) {
      $("catalogMetaText").textContent = "Không thể kết nối API danh mục sản phẩm.";
      console.error(err);
    }
  }

  function renderPromoTicker() {
    const tiers = state.promotions.auto_tiers || [];
    const vouchers = state.promotions.vouchers || [];
    const parts = [];
    tiers.forEach((t) => {
      parts.push(`Mua từ ${t.min_total_qty} món giảm <strong>${t.discount_value}%</strong>`);
    });
    if (vouchers.length > 0) {
      parts.push("Mã ưu đãi: " + vouchers.map((v) => `<strong>${escapeHtml(v.code)}</strong>`).join(", "));
    }
    if (parts.length > 0) {
      $("promoTicker").innerHTML = `<span>${parts.join(" &middot; ")}</span>`;
    }
  }

  // Điều hướng màn hình
  function switchView(name, pushUrl = true) {
    state.view = name;
    ["viewHome", "viewDetail", "viewCart", "viewCheckout", "viewTrack"].forEach((vid) => {
      $(vid).classList.add("hidden");
    });
    const mapId = {
      home: "viewHome",
      detail: "viewDetail",
      cart: "viewCart",
      checkout: "viewCheckout",
      track: "viewTrack"
    };
    $(mapId[name]).classList.remove("hidden");

    const showMainChrome = name !== "track";
    $("awHeader").classList.toggle("hidden", !showMainChrome);
    $("promoTicker").classList.toggle("hidden", !showMainChrome);
    $("awFooter").classList.toggle("hidden", name === "checkout" || name === "track");

    if (pushUrl && name !== "track") {
      const cleanUrl = window.location.pathname;
      if (window.location.search) {
        window.history.replaceState({}, "", cleanUrl);
      }
    }
    window.scrollTo({ top: 0, behavior: "instant" });
  }

  // Lưới danh mục sản phẩm
  function getFilteredProducts() {
    const q = state.search.trim().toLowerCase();
    let list = state.baseProducts.filter((p) => {
      if (state.category !== "all" && p.category !== state.category) return false;
      if (state.inStockOnly && Number(p.total_available || 0) <= 0) return false;
      if (q) {
        const hay = `${p.name} ${p.code} ${p.category} ${(p.keywords || []).join(" ")}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (state.sortBy === "price_asc") list = [...list].sort((a, b) => a.price - b.price);
    else if (state.sortBy === "price_desc") list = [...list].sort((a, b) => b.price - a.price);
    else if (state.sortBy === "name_asc") list = [...list].sort((a, b) => a.name.localeCompare(b.name));
    return list;
  }

  function buildProductCardHtml(p) {
    const primary = p.image_url || `/static/assets/products/${p.code}.jpg`;
    const hover = (p.gallery_urls && p.gallery_urls[0]) || "";
    const avail = Number(p.total_available || 0);
    let badgeHtml = "";
    if (avail <= 0) badgeHtml = `<span class="stock-tag sold-out">Hết hàng</span>`;
    else if (avail <= 5) badgeHtml = `<span class="stock-tag low-stock">Sắp hết (${avail})</span>`;

    return `
      <article class="product-card" data-open-code="${escapeHtml(p.code)}">
        <div class="product-media">
          <img class="primary-img ${hover ? "" : "no-hover"}" src="${escapeHtml(primary)}" alt="${escapeHtml(p.name)}" loading="lazy">
          ${hover ? `<img class="hover-img" src="${escapeHtml(hover)}" alt="${escapeHtml(p.name)}" loading="lazy">` : ""}
          ${badgeHtml}
        </div>
        <div class="product-caption">
          <div class="product-name">${escapeHtml(p.name)}</div>
          <div class="product-price-row">
            <span class="product-price">${fmtVnd(p.price)}</span>
            <span class="product-avail-mini">${avail > 0 ? `Còn ${avail}` : "Hết hàng"}</span>
          </div>
        </div>
      </article>
    `;
  }

  function renderCatalogGrid() {
    const list = getFilteredProducts();
    $("catalogSectionTitle").textContent = CATEGORY_LABELS[state.category] || CATEGORY_LABELS.all;
    $("catalogMetaText").textContent = `${list.length} sản phẩm`;

    document.querySelectorAll("[data-nav-cat]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.navCat === state.category);
    });
    document.querySelectorAll("#categoryFilterPills .pill").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.cat === state.category);
    });

    const grid = $("productGrid");
    if (list.length === 0) {
      grid.innerHTML = `<div style="grid-column:1/-1;text-align:center;padding:48px;color:#6b7280;">Không tìm thấy sản phẩm phù hợp với bộ lọc hiện tại.</div>`;
      return;
    }
    grid.innerHTML = list.map(buildProductCardHtml).join("");
  }

  // Chi tiết sản phẩm
  function openProductDetail(baseCode) {
    const product = state.baseProducts.find((p) => p.code === baseCode);
    if (!product) return;
    state.detailCode = baseCode;
    const sizesOrder = ["S", "M", "L", "XL", "XXL"];
    const firstInStock = sizesOrder.find((sz) => (product.sizes?.[sz]?.available_stock || 0) > 0) || "L";
    state.detailSize = firstInStock;
    state.detailImages = [product.image_url, ...(product.gallery_urls || [])].filter(Boolean);
    state.detailImgIdx = 0;

    renderDetailView(baseCode);
    switchView("detail");
  }

  function renderDetailView(baseCode) {
    const p = state.baseProducts.find((x) => x.code === baseCode);
    if (!p) return;

    $("detailBreadcrumbCat").textContent = CATEGORY_LABELS[p.category] || p.category;
    $("detailBreadcrumbName").textContent = p.name;
    $("detailTitle").textContent = p.name;
    $("detailDescBody").textContent = p.description || "Sản phẩm AW Store chính hãng.";

    renderDetailGallery();
    renderDetailSizes(p);

    // Promo box
    const promoLines = [];
    (state.promotions.auto_tiers || []).forEach((t) => {
      promoLines.push(`• <strong>${escapeHtml(t.name)}</strong>: ${escapeHtml(t.description)}`);
    });
    (state.promotions.vouchers || []).forEach((v) => {
      promoLines.push(`• Mã <strong>${escapeHtml(v.code)}</strong>: ${escapeHtml(v.description)}`);
    });
    $("detailPromoBox").innerHTML = promoLines.length
      ? `<div style="font-weight:700;margin-bottom:4px;">Ưu đãi đang áp dụng</div>${promoLines.join("<br>")}`
      : "";
  }

  function renderDetailGallery() {
    const imgs = state.detailImages;
    const cur = imgs[state.detailImgIdx] || "";
    $("detailMainImg").src = cur;
    $("btnPrevImg").classList.toggle("hidden", imgs.length <= 1);
    $("btnNextImg").classList.toggle("hidden", imgs.length <= 1);

    $("detailDots").innerHTML = imgs
      .map((_, i) => `<span class="stage-dot ${i === state.detailImgIdx ? "active" : ""}" data-img-idx="${i}"></span>`)
      .join("");
    $("detailThumbs").innerHTML = imgs
      .map((u, i) => `
        <button type="button" class="detail-thumb ${i === state.detailImgIdx ? "active" : ""}" data-img-idx="${i}">
          <img src="${escapeHtml(u)}" alt="">
        </button>
      `)
      .join("");
  }

  function renderDetailSizes(p) {
    const sizesOrder = ["S", "M", "L", "XL", "XXL"];
    const pillsEl = $("detailSizePills");
    pillsEl.innerHTML = sizesOrder
      .map((sz) => {
        const info = p.sizes?.[sz] || { available_stock: 0, sku: `${p.code}-${sz}`, price: p.price };
        const avail = Number(info.available_stock || 0);
        const active = sz === state.detailSize;
        return `
          <button type="button" class="size-pill ${active ? "active" : ""}" data-size="${sz}" ${avail <= 0 ? "disabled" : ""}>
            <span>${sz}</span>
            <small>${avail > 0 ? `Còn ${avail}` : "Hết"}</small>
          </button>
        `;
      })
      .join("");

    const curInfo = p.sizes?.[state.detailSize] || { available_stock: 0, sku: `${p.code}-${state.detailSize}`, price: p.price };
    const avail = Number(curInfo.available_stock || 0);
    $("detailPrice").textContent = fmtVnd(curInfo.price || p.price);
    $("detailSkuTag").textContent = curInfo.sku;

    const stEl = $("detailSizeStockText");
    stEl.className = "stock-status-text";
    if (avail <= 0) {
      stEl.textContent = `Size ${state.detailSize} tạm hết hàng`;
      stEl.classList.add("out");
    } else if (avail <= 5) {
      stEl.textContent = `Chỉ còn ${avail} sản phẩm (Size ${state.detailSize})`;
      stEl.classList.add("low");
    } else {
      stEl.textContent = `Còn ${avail} sản phẩm trong kho (Size ${state.detailSize})`;
    }

    const qtyInput = $("detailQtyInput");
    qtyInput.max = String(Math.max(1, Math.min(50, avail)));
    if (Number(qtyInput.value) > avail && avail > 0) qtyInput.value = String(avail);
    if (Number(qtyInput.value) < 1) qtyInput.value = "1";

    $("btnDetailAddCart").disabled = avail <= 0;
    $("btnDetailBuyNow").disabled = avail <= 0;
  }

  function addToCart(sku, qty) {
    const meta = state.skuMap[sku];
    if (!meta) return false;
    const avail = Number(meta.available_stock || 0);
    if (avail <= 0) {
      showToast(`Sản phẩm ${sku} đã hết hàng!`, true);
      return false;
    }
    const existing = state.cart.find((c) => c.sku === sku);
    const nextQty = (existing ? existing.quantity : 0) + qty;
    if (nextQty > avail) {
      showToast(`Kho chỉ còn ${avail} sản phẩm cho ${sku}!`, true);
      return false;
    }
    if (existing) existing.quantity = nextQty;
    else state.cart.push({ sku, quantity: qty });
    saveCart();
    return true;
  }

  // Tính giá phía máy chủ
  async function refreshPricingPreview(voucherCode = state.appliedVoucher) {
    if (state.cart.length === 0) {
      state.pricing = null;
      return { ok: true, data: null };
    }
    const res = await fetch("/inbound/landing-page/preview-pricing", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        items: state.cart.map((c) => ({ sku: c.sku, quantity: c.quantity })),
        promotion_code: voucherCode || null
      })
    });
    const data = await res.json();
    if (!res.ok) {
      return { ok: false, error: data.detail || "Mã giảm giá không hợp lệ." };
    }
    state.pricing = data;
    return { ok: true, data };
  }

  // Giỏ hàng
  async function renderCartView() {
    const empty = state.cart.length === 0;
    $("cartEmptyState").classList.toggle("hidden", !empty);
    $("cartContentWrap").classList.toggle("hidden", empty);

    const banner = $("cartBulkBanner");
    if (empty) {
      banner.classList.add("hidden");
    } else {
      const preview = await refreshPricingPreview(null);
      const pricing = preview.ok ? preview.data : null;

      if (pricing) {
        if (pricing.bulk_discount_amount > 0) {
          banner.classList.remove("hidden");
          banner.classList.add("unlocked");
          let msg = `Đã áp dụng ưu đãi <strong>${escapeHtml(pricing.bulk_promo_name)}</strong> (-${fmtVnd(pricing.bulk_discount_amount, "đ")}).`;
          if (pricing.next_bulk_tier) {
            msg += ` Thêm <strong>${pricing.next_bulk_tier.remaining_qty}</strong> sản phẩm nữa để nhận mức giảm <strong>${pricing.next_bulk_tier.discount_value}%</strong>!`;
          }
          banner.innerHTML = msg;
        } else if (pricing.next_bulk_tier) {
          banner.classList.remove("hidden", "unlocked");
          banner.innerHTML = `Thêm <strong>${pricing.next_bulk_tier.remaining_qty}</strong> sản phẩm nữa để nhận ưu đãi <strong>${escapeHtml(pricing.next_bulk_tier.name)}</strong>!`;
        } else {
          banner.classList.add("hidden");
        }
      }

      const listEl = $("cartItemsList");
      listEl.innerHTML = state.cart
        .map((it) => {
          const meta = state.skuMap[it.sku] || { name: it.sku, base_name: it.sku, size: "", price: 0, available_stock: 20, image_url: "", base_code: "" };
          const lineTotal = Number(meta.price) * Number(it.quantity);
          return `
            <div class="cart-row">
              <div class="cart-prod-cell">
                <img src="${escapeHtml(meta.image_url || `/static/assets/products/${meta.base_code}.jpg`)}" alt="" data-open-code="${escapeHtml(meta.base_code)}">
                <div>
                  <div class="cart-prod-title" data-open-code="${escapeHtml(meta.base_code)}">${escapeHtml(meta.base_name || meta.name)}</div>
                  <div class="cart-prod-meta">Size: ${escapeHtml(meta.size)} &middot; ${escapeHtml(it.sku)} &middot; Kho còn ${meta.available_stock}</div>
                  ${pricing && pricing.bulk_promo_code ? `<span class="cart-tag-chip">&#x1F3F7; ${escapeHtml(pricing.bulk_promo_code)}</span>` : ""}
                </div>
              </div>
              <div class="cart-qty-cell">
                <div class="cart-qty-box">
                  <button type="button" data-cart-dec="${escapeHtml(it.sku)}">&minus;</button>
                  <span>${it.quantity}</span>
                  <button type="button" data-cart-inc="${escapeHtml(it.sku)}">+</button>
                </div>
                <button type="button" class="btn-trash" data-cart-rm="${escapeHtml(it.sku)}" title="Xóa sản phẩm">
                  <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8">
                    <path d="M3 6h18M8 6V4h8v2m-9 0v14h10V6" />
                  </svg>
                </button>
              </div>
              <div class="cart-price-cell">
                <div class="price-now">${fmtVnd(lineTotal, "đ")}</div>
                <div class="price-unit">${fmtVnd(meta.price, "đ")} / cái</div>
              </div>
            </div>
          `;
        })
        .join("");

      const subtotal = pricing ? pricing.subtotal_amount : state.cart.reduce((s, it) => s + (state.skuMap[it.sku]?.price || 0) * it.quantity, 0);
      const bulkDisc = pricing ? pricing.bulk_discount_amount : 0;
      $("cartSubtotalText").textContent = fmtVnd(subtotal);
      $("cartBulkDiscountRow").classList.toggle("hidden", bulkDisc <= 0);
      if (bulkDisc > 0) {
        $("cartBulkDiscountLabel").textContent = pricing.bulk_promo_name || "Ưu đãi mua nhiều";
        $("cartBulkDiscountText").textContent = `-${fmtVnd(bulkDisc)}`;
      }
      $("cartTotalText").textContent = fmtVnd(Math.max(0, subtotal - bulkDisc));
    }

    // Recommend 4 products not in cart
    const inCartBases = new Set(state.cart.map((c) => state.skuMap[c.sku]?.base_code));
    const recs = state.baseProducts.filter((p) => !inCartBases.has(p.code) && p.total_available > 0).slice(0, 4);
    $("cartRecommendGrid").innerHTML = recs.map(buildProductCardHtml).join("");
  }

  // Thanh toán
  async function renderCheckoutView() {
    if (state.cart.length === 0) {
      switchView("cart");
      await renderCartView();
      return;
    }
    $("checkoutErrorBox").classList.add("hidden");
    $("coVoucherError").classList.add("hidden");

    const preview = await refreshPricingPreview(state.appliedVoucher);
    if (!preview.ok && state.appliedVoucher) {
      state.appliedVoucher = "";
      $("coVoucherInput").value = "";
      $("coVoucherError").textContent = preview.error;
      $("coVoucherError").classList.remove("hidden");
      await refreshPricingPreview("");
    }
    const p = state.pricing;

    $("checkoutItemsList").innerHTML = state.cart
      .map((it) => {
        const meta = state.skuMap[it.sku] || { base_name: it.sku, size: "", price: 0, image_url: "", base_code: "" };
        return `
          <div class="co-item">
            <div class="co-thumb-wrap">
              <img src="${escapeHtml(meta.image_url || `/static/assets/products/${meta.base_code}.jpg`)}" alt="">
              <span class="co-qty-badge">${it.quantity}</span>
            </div>
            <div class="co-item-info">
              <div class="co-item-name">${escapeHtml(meta.base_name || it.sku)}</div>
              <div class="co-item-sub">Size ${escapeHtml(meta.size)} &middot; ${escapeHtml(it.sku)}</div>
            </div>
            <div class="co-item-price">${fmtVnd(Number(meta.price) * Number(it.quantity), "đ")}</div>
          </div>
        `;
      })
      .join("");

    // Active promo chips
    const chips = [];
    if (p && p.bulk_promo_code && p.bulk_discount_amount > 0) {
      chips.push(`<span class="applied-chip">&#x1F3F7; ${escapeHtml(p.bulk_promo_code)} (-${fmtVnd(p.bulk_discount_amount, "đ")})</span>`);
    }
    if (p && p.voucher_code && p.voucher_discount_amount > 0) {
      chips.push(`<span class="applied-chip">&#x1F3F7; ${escapeHtml(p.voucher_code)} (-${fmtVnd(p.voucher_discount_amount, "đ")}) <button type="button" id="btnRemoveVoucher" title="Gỡ mã">&times;</button></span>`);
    }
    $("coActiveChips").innerHTML = chips.join("");

    // Suggested vouchers from DB
    $("coSuggestedVouchers").innerHTML = (state.promotions.vouchers || [])
      .map((v) => `<button type="button" class="suggest-pill" data-pick-voucher="${escapeHtml(v.code)}">${escapeHtml(v.code)} &middot; ${escapeHtml(v.name)}</button>`)
      .join("");

    // Totals
    const sub = p ? p.subtotal_amount : 0;
    const bulkD = p ? p.bulk_discount_amount : 0;
    const vouchD = p ? p.voucher_discount_amount : 0;
    const totalD = p ? p.discount_amount : 0;
    const grand = p ? p.total_amount : sub;

    $("coSubtotalText").textContent = fmtVnd(sub, "đ");
    $("coBulkLine").classList.toggle("hidden", bulkD <= 0);
    if (bulkD > 0) {
      $("coBulkLabel").textContent = p.bulk_promo_name || "Mua nhiều giảm giá";
      $("coBulkText").textContent = `-${fmtVnd(bulkD, "đ")}`;
    }
    $("coVoucherLine").classList.toggle("hidden", vouchD <= 0);
    if (vouchD > 0) {
      $("coVoucherLabel").textContent = `Mã giảm giá (${p.voucher_code})`;
      $("coVoucherText").textContent = `-${fmtVnd(vouchD, "đ")}`;
    }
    $("coGrandTotalText").textContent = fmtVnd(grand, "đ");
    $("coTotalSavingsRow").classList.toggle("hidden", totalD <= 0);
    $("coTotalSavingsText").textContent = fmtVnd(totalD, "đ");

    const mode = document.querySelector('input[name="shipping_mode"]:checked')?.value || "batch";
    $("coShippingLabel").textContent = mode === "batch" ? "Giao hàng tiêu chuẩn" : "Giao hàng hỏa tốc";
  }

  async function submitCheckoutOrder(e) {
    e.preventDefault();
    const errBox = $("checkoutErrorBox");
    errBox.classList.add("hidden");

    const full_name = $("coFullName").value.trim();
    const phone = $("coPhone").value.trim();
    const address = $("coAddress").value.trim();
    const city = $("coCity").value.trim();
    const note = $("coNote").value.trim();
    const shipping_mode = document.querySelector('input[name="shipping_mode"]:checked')?.value || "batch";

    if (!full_name || !phone || !address || !city) {
      errBox.textContent = "Vui lòng điền đầy đủ Họ tên, Số điện thoại, Địa chỉ và Tỉnh/Thành phố.";
      errBox.classList.remove("hidden");
      return;
    }

    const btn = $("btnSubmitOrder");
    btn.disabled = true;
    btn.textContent = "Đang xử lý đơn hàng...";

    try {
      const payload = {
        full_name,
        phone,
        address,
        city,
        items: state.cart.map((c) => ({ sku: c.sku, quantity: c.quantity })),
        note: note || null,
        promotion_code: state.appliedVoucher || null,
        shipping_mode
      };

      const res = await fetch("/inbound/landing-page", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      const data = await res.json();

      if (!res.ok) {
        let msg = "Không thể đặt hàng.";
        if (typeof data.detail === "string") msg = data.detail;
        else if (data.detail?.message) msg = data.detail.message;
        else if (Array.isArray(data.detail)) msg = data.detail.map((d) => d.msg).join("; ");
        errBox.textContent = msg;
        errBox.classList.remove("hidden");
        return;
      }

      // Save to recent local orders (like screenshot 10)
      const thumbs = state.cart.slice(0, 3).map((c) => state.skuMap[c.sku]?.image_url || "");
      saveRecentOrder({
        order_code: data.source_order_id,
        track_token: data.track_token,
        total_amount: data.total_amount,
        items_count: data.items_count,
        thumbs,
        created_at: new Date().toISOString()
      });

      // Clear cart & voucher
      state.cart = [];
      state.appliedVoucher = "";
      $("coVoucherInput").value = "";
      saveCart();

      // Open Tracking view immediately with 1-tap HMAC URL
      if (data.track_url) {
        window.history.replaceState({}, "", `/static/landing_page.html?track=${encodeURIComponent(data.source_order_id)}&token=${encodeURIComponent(data.track_token)}`);
      }
      state.trackedJustPlaced = true;
      switchView("track", false);
      renderRecentOrdersSidebar();
      await lookupOrder({ order_code: data.source_order_id, token: data.track_token });
      // Refresh live stock in background
      fetchCatalogAndPromos();
    } catch (err) {
      errBox.textContent = "Lỗi kết nối tới máy chủ Middleware (:8000).";
      errBox.classList.remove("hidden");
      console.error(err);
    } finally {
      btn.disabled = false;
      btn.textContent = "Hoàn tất đặt hàng";
    }
  }

  // Tra cứu đơn hàng & lịch sử đặt gần đây
  function renderRecentOrdersSidebar() {
    const list = loadRecentOrders();
    const wrap = $("recentOrdersWrap");
    const box = $("recentOrdersList");
    wrap.classList.toggle("hidden", list.length === 0);
    box.innerHTML = list
      .map((r) => `
        <div class="recent-card" data-recent-code="${escapeHtml(r.order_code)}" data-recent-token="${escapeHtml(r.track_token || "")}">
          <div class="recent-thumbs">
            ${(r.thumbs || []).filter(Boolean).map((u) => `<img src="${escapeHtml(u)}" alt="">`).join("")}
          </div>
          <div class="recent-card-meta">
            <strong>#${escapeHtml(r.order_code)}</strong>
            <span>${fmtVnd(r.total_amount, "đ")}</span>
          </div>
          <div class="recent-card-sub">${r.items_count || 1} sản phẩm &middot; Nhấn để xem hành trình</div>
        </div>
      `)
      .join("");
  }

  async function lookupOrder({ order_code, phone, token }) {
    const errBox = $("trackErrorBox");
    errBox.classList.add("hidden");
    const params = new URLSearchParams({ order_code: order_code.trim() });
    if (phone) params.set("phone", phone.trim());
    if (token) params.set("token", token.trim());

    try {
      const res = await fetch(`/inbound/landing-page/track?${params.toString()}`);
      const data = await res.json();
      if (!res.ok) {
        errBox.textContent = data.detail || "Không tìm thấy đơn hàng khớp với thông tin đã cung cấp.";
        errBox.classList.remove("hidden");
        return false;
      }
      state.trackedOrder = data.order;
      renderTrackedOrderDetail(data.order);
      return true;
    } catch (err) {
      errBox.textContent = "Không thể kết nối máy chủ tra cứu đơn hàng.";
      errBox.classList.remove("hidden");
      return false;
    }
  }

  function renderTrackedOrderDetail(ord) {
    $("trackPlaceholder").classList.add("hidden");
    $("trackDetailContent").classList.remove("hidden");
    $("trackJustPlacedBanner").classList.toggle("hidden", !state.trackedJustPlaced);

    $("tdOrderCode").textContent = `Đơn hàng #${ord.order_code}`;
    const createdStr = ord.created_at ? new Date(ord.created_at).toLocaleString("vi-VN") : "--";
    $("tdOrderMeta").textContent = `Đặt lúc ${createdStr}` + (ord.source_order_id && ord.source_order_id !== ord.order_code ? ` · Mã gốc ${ord.source_order_id}` : "");

    $("tdStatusLabel").textContent = STATUS_LABELS[ord.status] || ord.status;
    $("tdTrackingLine").textContent = ord.tracking_code
      ? `Mã vận đơn VietShip: ${ord.tracking_code}`
      : "Mã vận đơn VietShip: Đang chờ gom đợt / cấp mã";
    $("tdWarehouseBadge").textContent = `Kho ${ord.warehouse_code || "WH-HN-01"}`;

    $("tdTimeline6").innerHTML = (ord.timeline || [])
      .map((st, idx) => {
        const icon = st.state === "done" ? "&#x2713;" : st.state === "failed" ? "!" : String(idx + 1);
        return `
          <div class="tl-step ${escapeHtml(st.state)}">
            <div class="tl-dot">${icon}</div>
            <div class="tl-label">${escapeHtml(st.label)}</div>
            <div class="tl-sub">${escapeHtml(st.sub)}</div>
          </div>
        `;
      })
      .join("");

    $("tdItemsList").innerHTML = (ord.items || [])
      .map((it) => `
        <div class="co-item">
          <div class="co-thumb-wrap">
            <img src="${escapeHtml(it.image_url || "/static/assets/products/AW-SHIRT-WUTJ.jpg")}" alt="">
            <span class="co-qty-badge">${it.quantity}</span>
          </div>
          <div class="co-item-info">
            <div class="co-item-name">${escapeHtml(it.product_name || it.sku)}</div>
            <div class="co-item-sub">${escapeHtml(it.sku)}${it.size ? ` · Size ${escapeHtml(it.size)}` : ""}</div>
          </div>
          <div class="co-item-price">${fmtVnd(Number(it.price) * Number(it.quantity), "đ")}</div>
        </div>
      `)
      .join("");

    $("tdSubtotal").textContent = fmtVnd(ord.subtotal_amount, "đ");
    const disc = Number(ord.discount_amount || 0);
    $("tdDiscountRow").classList.toggle("hidden", disc <= 0);
    if (disc > 0) {
      $("tdPromoLabel").textContent = ord.promotion_code ? `Khuyến mãi (${ord.promotion_code})` : "Giảm giá";
      $("tdDiscount").textContent = `-${fmtVnd(disc, "đ")}`;
    }
    $("tdTotal").textContent = fmtVnd(ord.total_amount, "đ");
    $("tdSavingsRow").classList.toggle("hidden", disc <= 0);
    $("tdSavingsVal").textContent = fmtVnd(disc, "đ");

    $("tdCustName").textContent = ord.customer_name || "--";
    $("tdCustPhone").textContent = ord.phone_masked || "--";
    $("tdCustAddr").textContent = ord.address_masked || "--";
    $("tdChannel").textContent = CHANNEL_LABELS[ord.source_channel] || ord.source_channel;
  }

  // Gắn sự kiện giao diện
  function bindEvents() {
    // Header & footer category navigation
    document.addEventListener("click", async (e) => {
      const navBtn = e.target.closest("[data-nav-cat]");
      if (navBtn) {
        state.category = navBtn.dataset.navCat;
        switchView("home");
        renderCatalogGrid();
        $("catalogAnchor").scrollIntoView({ behavior: "smooth" });
        return;
      }

      const pillBtn = e.target.closest("#categoryFilterPills .pill");
      if (pillBtn) {
        state.category = pillBtn.dataset.cat;
        renderCatalogGrid();
        return;
      }

      const card = e.target.closest("[data-open-code]");
      if (card) {
        openProductDetail(card.dataset.openCode);
        return;
      }

      const imgTrigger = e.target.closest("[data-img-idx]");
      if (imgTrigger) {
        state.detailImgIdx = Number(imgTrigger.dataset.imgIdx);
        renderDetailGallery();
        return;
      }

      const sizeBtn = e.target.closest(".size-pill");
      if (sizeBtn && !sizeBtn.disabled) {
        state.detailSize = sizeBtn.dataset.size;
        const p = state.baseProducts.find((x) => x.code === state.detailCode);
        if (p) renderDetailSizes(p);
        return;
      }

      const incBtn = e.target.closest("[data-cart-inc]");
      if (incBtn) {
        const sku = incBtn.dataset.cartInc;
        if (addToCart(sku, 1)) await renderCartView();
        return;
      }

      const decBtn = e.target.closest("[data-cart-dec]");
      if (decBtn) {
        const sku = decBtn.dataset.cartDec;
        const item = state.cart.find((c) => c.sku === sku);
        if (item) {
          item.quantity -= 1;
          if (item.quantity <= 0) state.cart = state.cart.filter((c) => c.sku !== sku);
          saveCart();
          await renderCartView();
        }
        return;
      }

      const rmBtn = e.target.closest("[data-cart-rm]");
      if (rmBtn) {
        state.cart = state.cart.filter((c) => c.sku !== rmBtn.dataset.cartRm);
        saveCart();
        await renderCartView();
        return;
      }

      const pickV = e.target.closest("[data-pick-voucher]");
      if (pickV) {
        $("coVoucherInput").value = pickV.dataset.pickVoucher;
        await handleApplyVoucher();
        return;
      }

      if (e.target.closest("#btnRemoveVoucher")) {
        state.appliedVoucher = "";
        $("coVoucherInput").value = "";
        await renderCheckoutView();
        return;
      }

      const recentCard = e.target.closest("[data-recent-code]");
      if (recentCard) {
        state.trackedJustPlaced = false;
        await lookupOrder({
          order_code: recentCard.dataset.recentCode,
          token: recentCard.dataset.recentToken
        });
      }
    });

    $("btnBrandHome").addEventListener("click", () => {
      state.category = "all";
      switchView("home");
      renderCatalogGrid();
    });

    $("btnHeroShopNow").addEventListener("click", () => {
      $("catalogAnchor").scrollIntoView({ behavior: "smooth" });
    });

    const openTrackPage = () => {
      state.trackedJustPlaced = false;
      switchView("track");
      renderRecentOrdersSidebar();
    };
    $("btnHeroTrack").addEventListener("click", openTrackPage);
    $("btnHeaderTrack").addEventListener("click", openTrackPage);
    $("btnTrackBack").addEventListener("click", () => {
      switchView("home");
      renderCatalogGrid();
    });

    $("btnHeaderCart").addEventListener("click", async () => {
      switchView("cart");
      await renderCartView();
    });
    $("btnCartContinue").addEventListener("click", () => switchView("home"));
    $("btnEmptyShopNow").addEventListener("click", () => switchView("home"));
    $("btnDetailBack").addEventListener("click", () => switchView("home"));
    $("btnCheckoutBack").addEventListener("click", async () => {
      switchView("cart");
      await renderCartView();
    });

    $("btnToggleSearch").addEventListener("click", () => {
      $("searchDrawer").classList.toggle("hidden");
      if (!$("searchDrawer").classList.contains("hidden")) {
        $("globalSearchInput").focus();
      }
    });
    $("globalSearchInput").addEventListener("input", (e) => {
      state.search = e.target.value;
      if (state.view !== "home") switchView("home");
      renderCatalogGrid();
    });
    $("btnClearSearch").addEventListener("click", () => {
      state.search = "";
      $("globalSearchInput").value = "";
      renderCatalogGrid();
    });
    $("chkInStockOnly").addEventListener("change", (e) => {
      state.inStockOnly = e.target.checked;
      renderCatalogGrid();
    });
    $("sortSelect").addEventListener("change", (e) => {
      state.sortBy = e.target.value;
      renderCatalogGrid();
    });

    // Detail gallery arrows & qty
    $("btnPrevImg").addEventListener("click", () => {
      const n = state.detailImages.length;
      if (n <= 1) return;
      state.detailImgIdx = (state.detailImgIdx - 1 + n) % n;
      renderDetailGallery();
    });
    $("btnNextImg").addEventListener("click", () => {
      const n = state.detailImages.length;
      if (n <= 1) return;
      state.detailImgIdx = (state.detailImgIdx + 1) % n;
      renderDetailGallery();
    });
    $("btnDetailQtyMinus").addEventListener("click", () => {
      const inp = $("detailQtyInput");
      inp.value = String(Math.max(1, Number(inp.value || 1) - 1));
    });
    $("btnDetailQtyPlus").addEventListener("click", () => {
      const inp = $("detailQtyInput");
      const maxVal = Number(inp.max || 50);
      inp.value = String(Math.min(maxVal, Number(inp.value || 1) + 1));
    });

    $("btnDetailAddCart").addEventListener("click", () => {
      const sku = `${state.detailCode}-${state.detailSize}`;
      const qty = Math.max(1, Number($("detailQtyInput").value || 1));
      if (addToCart(sku, qty)) {
        showToast(`Đã thêm ${qty}x ${sku} vào giỏ hàng!`);
      }
    });

    $("btnDetailBuyNow").addEventListener("click", async () => {
      const sku = `${state.detailCode}-${state.detailSize}`;
      const qty = Math.max(1, Number($("detailQtyInput").value || 1));
      if (addToCart(sku, qty)) {
        switchView("checkout");
        await renderCheckoutView();
      }
    });

    $("btnGoCheckout").addEventListener("click", async () => {
      switchView("checkout");
      await renderCheckoutView();
    });

    // Shipping mode cards styling
    document.querySelectorAll('input[name="shipping_mode"]').forEach((rad) => {
      rad.addEventListener("change", () => {
        $("lblModeBatch").classList.toggle("active", rad.value === "batch" && rad.checked);
        $("lblModeInstant").classList.toggle("active", rad.value === "instant" && rad.checked);
        $("coShippingLabel").textContent = rad.value === "batch" ? "Gom đợt Cut-off (11:30 / 16:30 / 21:00)" : "Hỏa tốc (Đẩy VietShip ngay)";
      });
    });

    $("btnApplyVoucher").addEventListener("click", handleApplyVoucher);
    $("coVoucherInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        handleApplyVoucher();
      }
    });

    $("checkoutForm").addEventListener("submit", submitCheckoutOrder);

    // Tracking form & actions
    $("trackLookupForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      state.trackedJustPlaced = false;
      const code = $("trackCodeInput").value.trim();
      const phone = $("trackPhoneInput").value.trim();
      if (!code || !phone) return;
      await lookupOrder({ order_code: code, phone });
    });

    $("btnCopyTrackLink").addEventListener("click", async () => {
      if (!state.trackedOrder) return;
      const fullUrl = `${window.location.origin}${state.trackedOrder.track_url}`;
      try {
        await navigator.clipboard.writeText(fullUrl);
        showToast("Đã sao chép đường dẫn theo dõi đơn hàng 1 chạm!");
      } catch {
        showToast(fullUrl);
      }
    });

    $("btnRefreshTrack").addEventListener("click", async () => {
      if (!state.trackedOrder) return;
      state.trackedJustPlaced = false;
      const ok = await lookupOrder({
        order_code: state.trackedOrder.order_code,
        token: state.trackedOrder.track_token
      });
      if (ok) showToast("Đã cập nhật tiến độ đơn hàng mới nhất!");
    });

    $("btnReorderTracked").addEventListener("click", async () => {
      if (!state.trackedOrder || !state.trackedOrder.items) return;
      let added = 0;
      state.trackedOrder.items.forEach((it) => {
        if (addToCart(it.sku, it.quantity)) added += 1;
      });
      if (added > 0) {
        switchView("cart");
        await renderCartView();
        showToast("Đã thêm lại các sản phẩm vào giỏ hàng!");
      }
    });
  }

  async function handleApplyVoucher() {
    const code = $("coVoucherInput").value.trim().toUpperCase();
    $("coVoucherError").classList.add("hidden");
    if (!code) {
      state.appliedVoucher = "";
      await renderCheckoutView();
      return;
    }
    const res = await refreshPricingPreview(code);
    if (!res.ok) {
      $("coVoucherError").textContent = res.error;
      $("coVoucherError").classList.remove("hidden");
      return;
    }
    state.appliedVoucher = code;
    showToast(`Áp dụng mã ${code} thành công!`);
    await renderCheckoutView();
  }

  // Khởi tạo ứng dụng
  async function init() {
    populateCities();
    loadCart();
    updateCartBadge();
    bindEvents();
    await fetchCatalogAndPromos();

    // Auto-open tracking page if URL has ?track=...&token=... (1-tap share link!)
    const params = new URLSearchParams(window.location.search);
    const trackCode = params.get("track");
    const trackToken = params.get("token");
    const viewParam = params.get("view");
    if (trackCode && trackToken) {
      switchView("track", false);
      renderRecentOrdersSidebar();
      await lookupOrder({ order_code: trackCode, token: trackToken });
    } else if (viewParam === "track") {
      switchView("track", false);
      renderRecentOrdersSidebar();
    }
  }

  init();
})();
