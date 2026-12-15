/**
 * front_proxy.js v4 — لایه‌ی جلویی موج‌بان (plain node، بدون وابستگی)
 * :80  ← درخواست‌های عمومی
 *   /sub/*  → 127.0.0.1:8077 (سرویس ساب)
 *   بقیه    → 127.0.0.1:8096 (Next داخلی)
 * + ثبت بازدید صفحه‌ی اصلی در گیت (fire-and-forget)
 * v4 (امنیت):
 *   - هدرهای امنیتی روی همه پاسخ‌ها (HSTS، nosniff، DENY frame، Referrer-Policy)
 *   - حذف X-Powered-By از پاسخ‌ها
 *   - rate-limit در حافظه برای /api/auth/* و /api/trial (ضد brute-force)
 */
const http = require("http");

const FRONT_PORT = parseInt(process.env.PORT, 10) || 80;
const NEXT_PORT = 8096;
const SUB_PORT = 8077;

const BOT_RE = /bot|crawl|spider|slurp|preview|monitor|uptime|headless|curl|wget|python|go-http|okhttp|axios|postman|facebookexternalhit|twitterbot|googlebot|bingbot|yandex|baidu|semrush|ahrefs|mj12|dotbot|petalbot/i;

/* ───── v4: هدرهای امنیتی ───── */
const SEC_HEADERS = {
  "strict-transport-security": "max-age=31536000; includeSubDomains",
  "x-content-type-options": "nosniff",
  "x-frame-options": "DENY",
  "referrer-policy": "strict-origin-when-cross-origin",
  "permissions-policy": "camera=(), microphone=(), geolocation=()",
};

/* ───── v4: rate-limit در حافظه ─────
 * پنجره ۶۰ ثانیه؛ /api/auth/* و /api/trial: حداکثر ۲۰ درخواست از هر IP */
const RL_WINDOW = 60000, RL_MAX = 20;
const rlHits = new Map(); // key -> [timestamps]
setInterval(() => {
  const cut = Date.now() - RL_WINDOW;
  for (const [k, arr] of rlHits) {
    const keep = arr.filter(t => t > cut);
    if (keep.length === 0) rlHits.delete(k); else rlHits.set(k, keep);
  }
}, 30000).unref();

function clientIp(req) {
  return String(req.headers["cf-connecting-ip"] ||
    (req.headers["x-forwarded-for"] || "").split(",")[0].trim() ||
    (req.socket && req.socket.remoteAddress) || "?").slice(0, 60);
}

function rateLimited(req) {
  const p = (req.url || "").split("?")[0];
  const isSensitive = (req.method === "POST") &&
    (p.startsWith("/api/auth") || p === "/api/trial" || p === "/api/auth/login");
  if (!isSensitive) return false;
  const ip = clientIp(req);
  const now = Date.now(), cut = now - RL_WINDOW;
  const arr = (rlHits.get(ip) || []).filter(t => t > cut);
  arr.push(now);
  rlHits.set(ip, arr);
  return arr.length > RL_MAX;
}

function pvBeacon(req) {
  try {
    const p = (req.url || "").split("?")[0];
    if (req.method !== "GET" || p !== "/") return;
    const ua = req.headers["user-agent"] || "";
    if (!ua || BOT_RE.test(ua)) return;
    const sfm = req.headers["sec-fetch-mode"];
    if (sfm && sfm !== "navigate") return;
    const ip = req.headers["cf-connecting-ip"] ||
      ((req.headers["x-forwarded-for"] || "").split(",")[0].trim()) ||
      (req.socket && req.socket.remoteAddress) || "";
    const body = JSON.stringify({ path: "/", ref: (req.headers.referer || "").slice(0, 180) });
    const up = http.request({
      host: "127.0.0.1", port: 8095, path: "/internal/pv", method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Content-Length": Buffer.byteLength(body),
        "X-PV-IP": String(ip).slice(0, 60),
        "X-PV-UA": String(ua).slice(0, 280),
      },
      timeout: 1500,
    }, function () {});
    up.on("error", function () {});
    up.on("timeout", function () { up.destroy(); });
    up.end(body);
  } catch (e) {}
}

function proxy(req, res, port) {
  const headers = Object.assign({}, req.headers);
  headers.host = "127.0.0.1:" + port;
  const up = http.request(
    {
      host: "127.0.0.1",
      port: port,
      path: req.url,
      method: req.method,
      headers: headers,
    },
    (ur) => {
      const outHeaders = Object.assign({}, ur.headers);
      delete outHeaders["x-powered-by"]; // v4
      const h = Object.assign(outHeaders, SEC_HEADERS); // v4
      res.writeHead(ur.statusCode || 502, h);
      ur.pipe(res);
    }
  );
  up.on("error", () => {
    if (!res.headersSent) {
      res.writeHead(502, { "Content-Type": "application/json; charset=utf-8" });
    }
    try { res.end(JSON.stringify({ error: "upstream unavailable" })); } catch (e) {}
  });
  req.pipe(up);
}

const server = http.createServer((req, res) => {
  const p = (req.url || "").split("?")[0];

  if (rateLimited(req)) { // v4
    res.writeHead(429, Object.assign({
      "Content-Type": "application/json; charset=utf-8",
      "retry-after": "60",
    }, SEC_HEADERS));
    res.end(JSON.stringify({ error: "تعداد درخواست‌ها بیش از حد مجاز است؛ کمی بعد دوباره تلاش کنید" }));
    return;
  }

  pvBeacon(req);

  if (p === "/sub" || p.startsWith("/sub/")) return proxy(req, res, SUB_PORT);
  return proxy(req, res, NEXT_PORT);
});

server.keepAliveTimeout = 65000;
server.headersTimeout = 70000;
server.listen(FRONT_PORT, "0.0.0.0", () => {
  console.log(`front_proxy v4 on :${FRONT_PORT} (security headers + rate-limit)`);
});
