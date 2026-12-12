const crypto = require("crypto");
const fs = require("fs");
const path = require("path");
const express = require("express");

const BRIDGE_PORT = process.env.ZALO_BRIDGE_PORT || 5000;
const FASTAPI_WEBHOOK_URL =
  process.env.FASTAPI_ZALO_WEBHOOK_URL || "http://127.0.0.1:8000/inbound/zalo/webhook";
const CREDENTIALS_PATH = path.join(__dirname, "credentials.json");
const QR_IMAGE_PATH = path.join(__dirname, "qr.png");

function loadZaloWebhookSecret() {
  if (process.env.ZALO_OA_SECRET_KEY) return process.env.ZALO_OA_SECRET_KEY.trim();
  const mwEnvPath = path.resolve(__dirname, "..", "middleware", ".env");
  if (fs.existsSync(mwEnvPath)) {
    const line = fs
      .readFileSync(mwEnvPath, "utf-8")
      .split(/\r?\n/)
      .find((l) => l.trim().startsWith("ZALO_OA_SECRET_KEY="));
    if (line) return line.split("=").slice(1).join("=").trim().replace(/^["']|["']$/g, "");
  }
  return "";
}

const ZALO_WEBHOOK_SECRET = loadZaloWebhookSecret();

function maskPhonesInText(text) {
  return String(text || "").replace(/(?<!\d)((?:\+84|84|0)[35789][\d\s.\-]{7,10}\d)(?!\d)/g, (m) => {
    const digits = m.replace(/\D/g, "");
    return digits.length >= 7 ? `${digits.slice(0, 4)}***${digits.slice(-3)}` : "***";
  });
}

function signWebhookPayload(rawBody) {
  if (!ZALO_WEBHOOK_SECRET) return "";
  const hex = crypto.createHmac("sha256", ZALO_WEBHOOK_SECRET).update(rawBody, "utf8").digest("hex");
  return `sha256=${hex}`;
}

const app = express();
app.use(express.json());

let zaloApi = null;
let ThreadTypeEnum = { User: 0, Group: 1 };
let loginState = "WAITING_QR"; // WAITING_QR | CONNECTED | MOCK_READY
let latestQrBase64 = null;

// Chuyển tiếp tin nhắn Zalo của khách sang Cổng FastAPI (/inbound/zalo/webhook)
async function forwardToFastAPI({ msgId, senderId, senderName, senderAvatar, text, timestamp }) {
  const payload = {
    event_name: "user_send_text",
    message_id: String(msgId || `ZL_${Date.now()}`),
    sender_id: String(senderId),
    sender_name: senderName || `Khách Zalo (${String(senderId).slice(-4)})`,
    sender_avatar: senderAvatar || null,
    text: String(text || "").trim(),
    timestamp: timestamp || Date.now()
  };

  try {
    const rawBody = JSON.stringify(payload);
    const headers = { "Content-Type": "application/json" };
    const signature = signWebhookPayload(rawBody);
    if (signature) headers["X-Webhook-Signature"] = signature;

    const res = await fetch(FASTAPI_WEBHOOK_URL, {
      method: "POST",
      headers,
      body: rawBody
    });
    const data = await res.json();
    console.log(
      `[ZALO -> FASTAPI] Đã đẩy tin nhắn ${payload.message_id} của ${payload.sender_name} (${payload.sender_id}):`,
      data
    );
    return data;
  } catch (err) {
    console.error(`[-] [ZALO -> FASTAPI LỖI]: Không gọi được ${FASTAPI_WEBHOOK_URL}:`, err.message);
    throw err;
  }
}

// API kiểm tra trạng thái kết nối Zalo Bridge
app.get("/zalo/status", (req, res) => {
  res.json({
    success: true,
    state: loginState,
    connected_real_zalo: Boolean(zaloApi),
    qr_url: `http://127.0.0.1:${BRIDGE_PORT}/zalo/qr`,
    qr_image_path: QR_IMAGE_PATH,
    credentials_saved: fs.existsSync(CREDENTIALS_PATH),
    fastapi_webhook: FASTAPI_WEBHOOK_URL
  });
});

// 1B. Trang hiển thị mã QR Zalo trực tiếp trên trình duyệt
app.get("/zalo/qr", (req, res) => {
  if (loginState === "CONNECTED") {
    return res.send(
      `<html><body style="font-family:sans-serif;text-align:center;padding:40px;background:#0f1117;color:#34d399;">
        <h2>✅ Đã đăng nhập Zalo thành công!</h2>
        <p style="color:#94a3b8;">Phiên đã được lưu vào credentials.json. Bạn có thể đóng tab này.</p>
      </body></html>`
    );
  }
  if (!latestQrBase64) {
    return res.send(
      `<html><head><meta http-equiv="refresh" content="2"></head>
      <body style="font-family:sans-serif;text-align:center;padding:40px;background:#0f1117;color:#e2e8f0;">
        <h3>⏳ Đang tạo mã QR Zalo... (tự tải lại sau 2 giây)</h3>
      </body></html>`
    );
  }
  return res.send(
    `<html><head><meta http-equiv="refresh" content="15"><title>Quét mã QR Zalo Bridge</title></head>
    <body style="font-family:sans-serif;text-align:center;padding:30px;background:#0f1117;color:#e2e8f0;">
      <h2>📱 Quét mã QR để kết nối Zalo Shop</h2>
      <p style="color:#94a3b8;">Mở App Zalo trên điện thoại → Quét mã bên dưới → Bấm Đăng nhập</p>
      <div style="display:inline-block;background:#fff;padding:16px;border-radius:16px;margin-top:10px;">
        <img src="data:image/png;base64,${latestQrBase64}" alt="Zalo QR" style="width:280px;height:280px;" />
      </div>
    </body></html>`
  );
});

// API gửi tin nhắn phản hồi 2 chiều từ Cột 2 trên Web về Zalo của khách
app.post("/zalo/send", async (req, res) => {
  const { recipient_id, text } = req.body || {};
  if (!recipient_id || !text || !String(text).trim()) {
    return res.status(400).json({
      success: false,
      error: "Thiếu recipient_id hoặc nội dung tin nhắn text"
    });
  }

  const cleanText = String(text).trim();

  // Nếu đã đăng nhập Zalo thật qua QR và recipient_id là UID số thật -> Gửi thật về điện thoại khách
  const isRealNumericUid = /^\d+$/.test(String(recipient_id).trim());
  if (zaloApi && isRealNumericUid) {
    try {
      const result = await zaloApi.sendMessage(
        { msg: cleanText },
        String(recipient_id),
        ThreadTypeEnum.User
      );
      console.log(`[ZALO SEND REAL] Đã gửi tin nhắn tới Zalo UID ${recipient_id}: "${cleanText}"`);
      return res.json({ success: true, mode: "real_zalo", data: result });
    } catch (err) {
      console.error(`[-] [ZALO SEND LỖI]:`, err.message);
      return res.status(500).json({ success: false, error: err.message });
    }
  }

  // Nếu chưa quét QR (chế độ Demo/Simulator) -> Ghi log xác nhận để Web 3 cột vẫn mượt
  console.log(
    `[ZALO SEND SIMULATOR] (Chưa quét QR) Giả lập gửi tin tới Zalo UID ${recipient_id}: "${cleanText}"`
  );
  return res.json({
    success: true,
    mode: "simulator",
    recipient_id: String(recipient_id),
    text: cleanText
  });
});

// API giả lập khách hàng nhắn tin từ Zalo (Dùng để test E2E ngay cả khi chưa quét QR)
app.post("/zalo/simulate", async (req, res) => {
  try {
    const {
      msg_id,
      sender_id = "84987654321",
      sender_name = "Trần Thị Mai (Zalo)",
      sender_avatar = null,
      text = "Shop ơi cho mình đặt 1 áo Walker Core Hoodie size XL, sđt 0987654321, giao 45 Lê Duẩn, Đà Nẵng"
    } = req.body || {};

    const result = await forwardToFastAPI({
      msgId: msg_id || `SIM_${Date.now()}`,
      senderId: sender_id,
      senderName: sender_name,
      senderAvatar: sender_avatar,
      text,
      timestamp: Date.now()
    });
    res.json({ success: true, forwarded: result });
  } catch (err) {
    res.status(500).json({ success: false, error: err.message });
  }
});

// Khởi tạo kết nối zca-js theo Cách 1
async function startZaloClient() {
  if (process.env.ZALO_MOCK_ONLY === "true") {
    loginState = "MOCK_READY";
    console.log("[*] Đang chạy ở chế độ ZALO_MOCK_ONLY (Không yêu cầu quét QR).");
    return;
  }

  let zca;
  try {
    zca = require("zca-js");
  } catch (err) {
    loginState = "MOCK_READY";
    console.warn(
      "[!] Chưa cài đặt thư viện zca-js (Hãy chạy `npm install` trong thư mục zalo-bridge). Chuyển sang chế độ Simulator."
    );
    return;
  }

  const { Zalo, ThreadType, LoginQRCallbackEventType } = zca;
  if (ThreadType) ThreadTypeEnum = ThreadType;

  // selfListen: false + kiểm tra kép if (msg.isSelf) return; để triệt tiêu 100% bẫy tự
  const zalo = new Zalo({ selfListen: false, checkUpdate: false });

  try {
    if (fs.existsSync(CREDENTIALS_PATH)) {
      console.log("[*] Phát hiện file credentials.json -> Đang tự động đăng nhập Zalo...");
      const creds = JSON.parse(fs.readFileSync(CREDENTIALS_PATH, "utf-8"));
      zaloApi = await zalo.login(creds);
      console.log("[+] Đăng nhập Zalo tự động từ credentials.json THÀNH CÔNG!");
    } else {
      console.log("\n" + "=".repeat(70));
      console.log("📱 [CÁCH 1 - QUÉT MÃ QR ZALO]");
      console.log(`   1. Hệ thống đang tạo mã QR tại: ${QR_IMAGE_PATH}`);
      console.log("   2. Mở file ảnh `qr.png` vừa sinh ra trong thư mục `zalo-bridge`.");
      console.log("   3. Mở App Zalo trên điện thoại -> Quét mã QR -> Bấm Đăng nhập.");
      console.log("=".repeat(70) + "\n");

      zaloApi = await zalo.loginQR({ qrPath: QR_IMAGE_PATH }, async (event) => {
        if (!event || !LoginQRCallbackEventType) return;
        if (event.type === LoginQRCallbackEventType.QRCodeGenerated) {
          latestQrBase64 = event.data?.image || null;
          if (event.actions && typeof event.actions.saveToFile === "function") {
            await event.actions.saveToFile(QR_IMAGE_PATH);
          } else if (latestQrBase64) {
            fs.writeFileSync(QR_IMAGE_PATH, Buffer.from(latestQrBase64, "base64"));
          }
          console.log(`[+] Đã lưu ảnh mã QR tại: ${QR_IMAGE_PATH}`);
          console.log(`[🌐] Hoặc mở trực tiếp trên trình duyệt: http://127.0.0.1:${BRIDGE_PORT}/zalo/qr`);
        } else if (event.type === LoginQRCallbackEventType.QRCodeExpired) {
          console.log("[↻] Mã QR đã hết hạn (sau 100s) -> Đang tự động tạo mã QR mới...");
          if (event.actions && typeof event.actions.retry === "function") {
            event.actions.retry();
          }
        } else if (event.type === LoginQRCallbackEventType.QRCodeScanned) {
          console.log(
            `[📱 ĐÃ QUÉT QR] Xin chào ${event.data?.display_name || ""}! Hãy bấm [Đăng nhập] trên điện thoại...`
          );
        } else if (event.type === LoginQRCallbackEventType.GotLoginInfo && event.data) {
          fs.writeFileSync(CREDENTIALS_PATH, JSON.stringify(event.data, null, 2), "utf-8");
          latestQrBase64 = null;
          console.log(`[+] Đã lưu phiên đăng nhập vào ${CREDENTIALS_PATH} (Lần sau tự động đăng nhập)!`);
        }
      });
      console.log("[+] Quét mã QR Zalo THÀNH CÔNG!");
    }

    loginState = "CONNECTED";

    // Đăng ký lắng nghe tin nhắn thời gian thực
    zaloApi.listener.on("message", async (message) => {
      try {
        // CHỐT CHẶN BẮT BUỘC
        if (message.isSelf) {
          return;
        }

        // Chỉ xử lý tin nhắn cá nhân (User), bỏ qua tin nhắn nhóm nếu không cần
        if (
          message.type !== undefined &&
          ThreadTypeEnum.User !== undefined &&
          message.type !== ThreadTypeEnum.User
        ) {
          return;
        }

        const content = message.data?.content;
        // Chỉ xử lý tin nhắn văn bản (string)
        if (typeof content !== "string" || !content.trim()) {
          return;
        }

        const msgId = message.data?.msgId || message.data?.cliMsgId || `ZL_${Date.now()}`;
        const senderId = message.data?.uidFrom || message.threadId;
        const senderName = message.data?.dName || `Khách Zalo (${String(senderId).slice(-4)})`;

        console.log(`\n[ZALO BRIDGE] Nhận tin nhắn mới từ ${senderName} (${senderId}): "${maskPhonesInText(content)}"`);

        await forwardToFastAPI({
          msgId,
          senderId,
          senderName,
          senderAvatar: null,
          text: content,
          timestamp: Number(message.data?.ts) || Date.now()
        });
      } catch (err) {
        console.error("[-] [ZALO LISTENER LỖI]:", err.message);
      }
    });

    zaloApi.listener.start();
    console.log("🚀 [ZALO LISTENER] Đang lắng nghe tin nhắn Zalo thời gian thực...");
  } catch (err) {
    loginState = "MOCK_READY";
    console.warn(
      `[!] Chưa đăng nhập QR Zalo (${err.message}). Cổng HTTP ${BRIDGE_PORT} vẫn hoạt động ở chế độ Simulator!`
    );
  }
}

app.listen(BRIDGE_PORT, () => {
  console.log("=".repeat(70));
  console.log(`🟢 [ZALO BRIDGE SERVER] Đang chạy tại http://127.0.0.1:${BRIDGE_PORT}`);
  console.log(`   * Trạng thái:      GET  http://127.0.0.1:${BRIDGE_PORT}/zalo/status`);
  console.log(`   * Gửi tin 2 chiều: POST http://127.0.0.1:${BRIDGE_PORT}/zalo/send`);
  console.log(`   * Giả lập tin đến: POST http://127.0.0.1:${BRIDGE_PORT}/zalo/simulate`);
  console.log("=".repeat(70));
  startZaloClient();
});
