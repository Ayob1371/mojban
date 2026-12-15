#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mojban trial-guard v2 — ضد سوءاستفاده‌ی تست رایگان + ابزار ادمین.

چرا این نسخه؟
  نسخه‌ی قبلی (tg-gate) برای جلوگیری از سوءاستفاده، کد ۸ رقمی از طریق ربات تلگرام
  می‌فرستاد. مشکل: مشتریِ موج‌بان هنوز فیلترشکن ندارد و تلگرام در ایران فیلتر است.
  پیامک پولی است و ایمیل هم برای خیلی از کاربران در دسترس نیست.

راه‌حل: «اثر انگشت دستگاه» — کاملاً بی‌صدا:
  - مرورگر یک اثر انگشت (canvas + webgl + صفحه + سخت‌افزار + زبان + ...) می‌سازد
    و قبل از درخواست تست رایگان به /fp/beacon می‌فرستد و nonce می‌گیرد.
  - درخواست تست رایگان باید هدر X-FPG (همان nonce) داشته باشد.
  - هر دستگاه فقط یک‌بار تست رایگان؛ حتی با مرورگر متفاوت (cls + IP).
  - سقف در هر IP و هر رنج /24 هم هست.
  - allow <username> برای باز کردن دستی.

کلاس سخت‌افزاری (cls) — نرمال‌سازی بین مرورگرها:
  فایرفاکس deviceMemory ندارد و maxTouchPoints/platform را متفاوت گزارش می‌کند؛
  پس dm و pf از cls حذف شدند، tp فقط لمسی/غیرلمسی می‌شود و از UA فقط سه توکن
  اولِ پرانتز (بدون rv:) استفاده می‌شود. نتیجه: فایرفاکس و کرومِ یک دستگاه
  cls یکسان می‌گیرند و قانون cls+IP هر دو را می‌گیرد.

ابزار ادمین (از این نسخه):
  GET  /admin-tools              صفحه‌ی مدیریت کاربران (فقط role=admin)
  GET  /api/admin/stats          آمار gate و فروشگاه
  GET  /api/admin/users?q=       جستجوی کاربر + اشتراک‌ها
  POST /api/admin/users/delete   حذف کامل کاربر (DB + کانفیگ پنل kaveh)
  حذف کامل یعنی: User + Subscription + Transaction + Ticket(+پیام‌ها) +
  GatewaySession + RefundRequest در app.db و کاربرِ متناظر در پنل (DELETE
  /api/users/{panelUserId}) — اثر انگشت دستگاه به‌پیش‌فرض می‌ماند تا دستگاهِ
  ساب‌دار دوباره تست نگیرد (اختیاری: deleteFp=true).

مسیر درخواست:  مرورگر → Cloudflare → xray:443 → front_proxy:80
               → مسیرهای gate → این سرویس روی 127.0.0.1:8095
اجرا:  python3 tg_gate.py run
CLI :  allow <username> | stats | fps
"""
import base64
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import ssl
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = "/opt/tggate"
CONFIG_PATH = os.path.join(BASE_DIR, "config.env")
GATE_DB = os.path.join(BASE_DIR, "gate.db")
SHOP_DB = "/opt/avang/data/app.db"
LOG_PATH = os.path.join(BASE_DIR, "gate.log")

TRIAL_BYTES = 209715200          # 200MB
TRIAL_HOURS = 24

# کلیدهای مجاز سیگنال‌های اثر انگشت (بقیه نادیده گرفته می‌شود)
FP_KEYS = ("cv", "gl", "sc", "dpr", "hc", "dm", "tz", "lg", "pf", "tp", "ua")
# کلاس سخت‌افزاری: بدون dm (فقط کروم) و بدون pf (بین مرورگرها فرق می‌کند)
CLS_KEYS = ("sc", "dpr", "hc", "tz", "tp")

CF = {}                          # config cache
_rl_lock = threading.Lock()
_rl_map = {}                     # ip -> [timestamps]

MSG_REFRESH = ("برای ادامه، صفحه را یک‌بار نوسازی کنید (رفرش) و دوباره روی "
               "«دریافت تست رایگان» بزنید.")
MSG_FP_SEEN = ("تست رایگان روی این دستگاه قبلاً فعال شده است؛ هر دستگاه فقط یک‌بار "
               "تست رایگان دارد. اگر قبلاً حساب ساخته‌اید با همان حساب وارد شوید، "
               "وگرنه با پشتیبانی در تماس باشید.")
MSG_CLS_IP = ("از این دستگاه روی همین شبکه قبلاً تست رایگان فعال شده است. "
              "اگر فکر می‌کنید اشتباه است، با پشتیبانی در تماس باشید.")
MSG_IP_CAP = ("تعداد تست‌های رایگان از این شبکه زیاد است؛ لطفاً بعداً تلاش کنید "
              "یا با پشتیبانی در تماس باشید.")


# ---------------------------------------------------------------- logging
def log(msg):
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    try:
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 5_000_000:
            os.replace(LOG_PATH, LOG_PATH + ".old")
        with open(LOG_PATH, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass
    print(line, flush=True)


# ---------------------------------------------------------------- config
def load_config():
    cfg = {
        "PORT": "8095",
        "AVANG_SECRET": "",
        "SESSION_COOKIE": "mojban_session",
        "VERIFY_TTL": "1800",      # (legacy tg) بی‌اثر در این نسخه
        "IP_MAX_UIDS": "6",        # حداکثر حسابِ گیرنده‌ی تست در هر IP در پنجره‌ی زمانی
        "IP_WINDOW": "86400",      # ثانیه
        "CIDR24_MAX": "20",        # حداکثر حساب گیرنده در هر رنج /24 (یا /64 v6)
        "FP_NONCE_TTL": "1800",    # ثانیه اعتبار nonce از لحظه‌ی beacon
        "ENFORCE": "0",            # 1 = اثر انگشت اجباری؛ 0 = همه پاس (حالت آماده‌سازی)
        # ---- پنل (برای حذف کامل کاربر در ابزار ادمین)
        "PANEL_API_URL": "https://64.49.13.130:8443",
        "PANEL_ADMIN_USER": "REDACTED",
        "PANEL_ADMIN_PASS": "",
    }
    if os.path.exists(CONFIG_PATH):
        for line in open(CONFIG_PATH, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip()
    return cfg


# ---------------------------------------------------------------- gate db
def gdb():
    db = sqlite3.connect(GATE_DB, timeout=20)
    db.row_factory = sqlite3.Row
    return db


def init_gate_db():
    db = gdb()
    db.executescript("""
    CREATE TABLE IF NOT EXISTS nonces(
        nonce TEXT PRIMARY KEY, fp TEXT, cls TEXT,
        ua TEXT, ua_hdr TEXT, ip TEXT,
        created INTEGER, used INTEGER DEFAULT 0, used_uid TEXT);
    CREATE TABLE IF NOT EXISTS fp_grants(
        uid TEXT PRIMARY KEY, fp TEXT, cls TEXT, ip TEXT, ts INTEGER);
    CREATE INDEX IF NOT EXISTS fp_grants_fp ON fp_grants(fp);
    CREATE INDEX IF NOT EXISTS fp_grants_cls_ip ON fp_grants(cls, ip);
    CREATE TABLE IF NOT EXISTS events(
        ts INTEGER, kind TEXT, uid TEXT, ip TEXT, detail TEXT);
    CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
    CREATE TABLE IF NOT EXISTS ip_log(
        ip TEXT, uid TEXT, ts INTEGER);
    CREATE INDEX IF NOT EXISTS ip_log_ip ON ip_log(ip, ts);
    CREATE TABLE IF NOT EXISTS whitelist(
        uid TEXT PRIMARY KEY, note TEXT, ts INTEGER);
    CREATE TABLE IF NOT EXISTS pageviews(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts INTEGER NOT NULL,
        ip TEXT NOT NULL,
        ua TEXT DEFAULT '',
        ref TEXT DEFAULT '',
        path TEXT DEFAULT '/');
    CREATE INDEX IF NOT EXISTS idx_pv_ts ON pageviews(ts);
    -- جدول‌های نسخه‌ی تلگرامی (خالی مانده‌اند؛ برای سازگاری نگه داشته می‌شوند)
    CREATE TABLE IF NOT EXISTS codes(
        code TEXT PRIMARY KEY, uid TEXT NOT NULL,
        created_at INTEGER, expires_at INTEGER,
        used INTEGER DEFAULT 0, used_at INTEGER, tg_id INTEGER);
    CREATE TABLE IF NOT EXISTS tg_links(
        tg_id INTEGER PRIMARY KEY, tg_username TEXT,
        uid TEXT NOT NULL UNIQUE, created_at INTEGER);
    CREATE TABLE IF NOT EXISTS grants(
        uid TEXT PRIMARY KEY, tg_id INTEGER, ip TEXT, ts INTEGER);
    """)
    db.commit()
    db.close()


def event(kind, uid="", ip="", detail=""):
    try:
        g = gdb()
        g.execute("insert into events(ts,kind,uid,ip,detail) values(?,?,?,?,?)",
                  (int(time.time()), kind, uid or "", ip or "", detail or ""))
        g.commit()
        g.close()
    except Exception:
        pass


def sdb(readonly=True):
    if readonly:
        db = sqlite3.connect(f"file:{SHOP_DB}?mode=ro", uri=True, timeout=20)
    else:
        db = sqlite3.connect(SHOP_DB, timeout=20)
    db.row_factory = sqlite3.Row
    return db


# ---------------------------------------------------------------- session
def verify_session_cookie(cookie_value):
    """mojban_session = base64url(json{uid,role,exp}) + '.' + hmac_b64url
    خروجی: dict سشن یا None"""
    if not cookie_value or "." not in cookie_value:
        return None
    payload, sig = cookie_value.rsplit(".", 1)
    secret = CF.get("AVANG_SECRET", "").encode()
    if not secret:
        return None
    expect = base64.urlsafe_b64encode(
        hmac.new(secret, payload.encode(), hashlib.sha256).digest()
    ).decode().rstrip("=")
    if not hmac.compare_digest(expect, sig):
        return None
    try:
        pad = "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload + pad))
        if int(data.get("exp", 0)) < int(time.time() * 1000):
            return None
        return data
    except Exception:
        return None


# ---------------------------------------------------------------- fingerprint
def _canon(vals):
    return "\x1f".join((v or "")[:512] for v in vals)


def _ua_family(ua):
    """رشته‌ی کانونی سیستم‌عامل — بین مرورگرهای مختلفِ یک دستگاه یکسان.
    (فایرفاکسِ اندروید UA کاهش‌یافته دارد؛ مدل دستگاه را نمی‌آورد.)"""
    u = (ua or "")[:300]
    m = re.search(r"Windows NT ([0-9.]+)", u)
    if m:
        return "win" + m.group(1)
    m = re.search(r"Android ([0-9]+)", u)
    if m:
        return "and" + m.group(1)
    if re.search(r"iPhone OS ([0-9_]+)", u):
        return "ios"
    if re.search(r"CPU OS ([0-9_]+)", u):
        return "ipad"
    if "Mac OS X" in u or "Macintosh" in u:
        return "mac"
    if "X11" in u or "Linux" in u:
        return "linux"
    m = re.search(r"\(([^)]*)\)", u)
    return (m.group(1)[:40] if m else u[:40])


def _cls_val(s, k):
    v = s.get(k)
    if k == "tp":
        # فقط لمسی/غیرلمسی (فارفاکسِ قدیمی گاهی ۲۵۶ برمی‌گرداند)
        return "0" if (v in (None, "", "0")) else "1"
    return str(v)[:512] if v not in (None, "") else "0"


def fp_from_signals(s, ua):
    """(fp_hash, cls_hash) — fp کل امضای دستگاه، cls کلاس سخت‌افزاری (بدون مرورگر)."""
    vals = [(s.get(k) or "") if k != "ua" else (ua or "") for k in FP_KEYS]
    fp = hashlib.sha256(_canon(vals).encode("utf-8")).hexdigest()
    cvals = [_cls_val(s, k) for k in CLS_KEYS] + [_ua_family(ua)]
    cls = hashlib.sha256(_canon(cvals).encode("utf-8")).hexdigest()
    return fp, cls


def gc():
    """پاک‌سازی دوره‌ای nonce های منقضی و رویدادهای قدیمی."""
    now = int(time.time())
    g = gdb()
    g.execute("delete from nonces where created < ?", (now - 2 * int(CF["FP_NONCE_TTL"]),))
    g.execute("delete from events where ts < ?", (now - 30 * 86400,))
    g.execute("delete from ip_log where ts < ?", (now - 7 * 86400,))
    g.commit()
    g.close()


# ---------------------------------------------------------------- shop helpers
def shop_user(uid):
    db = sdb()
    r = db.execute("select id,username,role,trialUsed,banned from \"User\" where id=?",
                   (uid,)).fetchone()
    db.close()
    return dict(r) if r else None


def has_trial_sub(uid):
    db = sdb()
    r = db.execute("select 1 from \"Subscription\" where userId=? and kind='TRIAL' limit 1",
                   (uid,)).fetchone()
    db.close()
    return bool(r)


def grant_trial(uid, fp, cls, ip):
    """دقیقاً همان کاری که هندلر Next می‌کند — شامل ساخت کاربر در پنل kaveh
    (کوتا ۰٫۲ گیگ / ۱ روز / ۱ دستگاه، plan_kind=TRIAL) — با تراکنش اتمی."""
    now_ms = int(time.time() * 1000)
    sub_id = "fp" + uuid_hex()[:24]
    db = sdb(readonly=False)
    try:
        db.execute("begin immediate")
        u = db.execute("select username,trialUsed,banned from \"User\" where id=?",
                       (uid,)).fetchone()
        if not u:
            db.rollback()
            return None, (401, {"error": "ابتدا وارد حساب شوید"})
        if u["banned"]:
            db.rollback()
            return None, (403, {"error": "حساب شما مسدود است"})
        if u["trialUsed"]:
            db.rollback()
            return None, (409, {"error": "تست رایگان قبلاً استفاده شده"})
        t = db.execute(
            "select 1 from \"Subscription\" where userId=? and kind='TRIAL' limit 1",
            (uid,)).fetchone()
        if t:
            db.execute("update \"User\" set trialUsed=1,updatedAt=? where id=?",
                       (now_ms, uid))
            db.commit()
            return None, (409, {"error": "تست رایگان قبلاً استفاده شده"})
        db.commit()   # فقط نگه‌داشتن قفل کوتاه؛ ساخت پنل خارج از تراکنش DB
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    # ---- ساخت کانفیگ در پنل (اگر پنل پاسخ ندهد، گرانیتی ثبت نمی‌شود)
    username = u["username"]
    p_name = f"mojban-{username}-{secrets.token_hex(3)}"
    ok, pid, puuid = panel_create_user({
        "name": p_name,
        "traffic_limit_gb": 0.2,
        "expiry_days": 1,
        "max_devices": 1,
        "plan_kind": "TRIAL",
        "plan_name": "تست رایگان موج‌بان",
    })
    if not ok:
        log(f"GRANT-ABORT uid={uid} username={username} panel-fail={str(pid)[:120]} ip={ip}")
        return None, (502, {"error": "فعلاً امکان فعال‌سازی تست رایگان نیست — "
                                    "چند لحظه بعد دوباره تلاش کنید."})

    db = sdb(readonly=False)
    try:
        db.execute("begin immediate")
        # بررسی مجدد داخل تراکنش (جلوگیری از رقابت)
        u2 = db.execute("select trialUsed from \"User\" where id=?", (uid,)).fetchone()
        t2 = db.execute(
            "select 1 from \"Subscription\" where userId=? and kind='TRIAL' limit 1",
            (uid,)).fetchone()
        if not u2 or u2["trialUsed"] or t2:
            db.rollback()
            # کاربر در فاصله‌ی کوتاه گرانیتی گرفته — کانفیگ پنل تازه را برمی‌گردانیم
            try:
                panel_delete_user(pid)
            except Exception:
                log(f"ORPHAN-PANEL-USER uid={uid} panel={pid} (cleanup failed)")
            return None, (409, {"error": "تست رایگان قبلاً استفاده شده"})
        db.execute(
            "insert into \"Subscription\"(id,userId,name,kind,quotaBytes,usedBytes,"
            "subUuid,status,expiresAt,createdAt,updatedAt,panelUserId,panelEmail) "
            "values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sub_id, uid, "تست رایگان موج‌بان", "TRIAL", TRIAL_BYTES, 0, puuid,
             "ACTIVE", now_ms + TRIAL_HOURS * 3600 * 1000, now_ms, now_ms,
             pid, f"{puuid}@user.ir"))
        db.execute("update \"User\" set trialUsed=1,updatedAt=? where id=?",
                   (now_ms, uid))
        db.execute(
            "insert into \"Transaction\"(id,userId,type,amountToman,status,method,"
            "ref,note,meta,createdAt,confirmedAt) values(?,?,?,?,?,?,?,?,?,?,?)",
            ("fp" + uuid_hex()[:24], uid, "TRIAL", 0, "CONFIRMED", "SYSTEM",
             None, "دریافت تست رایگان ۲۰۰ مگابایتی / ۲۴ ساعته", None, now_ms, now_ms))
        db.commit()
    except Exception:
        db.rollback()
        db.close()
        try:
            panel_delete_user(pid)
        except Exception:
            log(f"ORPHAN-PANEL-USER uid={uid} panel={pid} (db-fail cleanup failed)")
        raise
    finally:
        db.close()
    g = gdb()
    g.execute("insert or replace into fp_grants(uid,fp,cls,ip,ts) values(?,?,?,?,?)",
              (uid, fp or "", cls or "", ip, int(time.time())))
    g.execute("insert into ip_log(ip,uid,ts) values(?,?,?)",
              (ip, uid, int(time.time())))
    g.commit()
    g.close()
    return sub_id, (200, {"ok": True, "subscriptionId": sub_id})


def uuid_hex():
    return uuid.uuid4().hex


def ip_limited(ip, uid):
    db = gdb()
    since = int(time.time()) - int(CF["IP_WINDOW"])
    rows = db.execute(
        "select distinct uid from ip_log where ip=? and ts>? and uid!=?",
        (ip, since, uid)).fetchall()
    db.close()
    return len(rows) >= int(CF["IP_MAX_UIDS"])


def _ip_prefix(ip):
    """پیشوند شبکه: IPv4 → /24، IPv6 → 4 گروه اول."""
    if ":" in ip:
        return ":".join(ip.split(":")[:4])
    parts = ip.split(".")
    if len(parts) == 4:
        return ".".join(parts[:3]) + "."
    return ip


def cidr_limited(ip, uid):
    pre = _ip_prefix(ip)
    if not pre:
        return False
    db = gdb()
    since = int(time.time()) - int(CF["IP_WINDOW"])
    rows = db.execute(
        "select distinct uid from ip_log where ip like ? and ts>? and uid!=?",
        (pre + "%", since, uid)).fetchall()
    db.close()
    return len(rows) >= int(CF["CIDR24_MAX"])


def rate_limited(ip, limit=60, window=60):
    now = time.time()
    with _rl_lock:
        q = [t for t in _rl_map.get(ip, []) if now - t < window]
        q.append(now)
        _rl_map[ip] = q
        return len(q) > limit


# ---------------------------------------------------------------- panel client
_SSL_CTX = ssl.create_default_context()
_SSL_CTX.check_hostname = False          # اتصال سرور-به-سرور روی زیرساخت خودمان
_SSL_CTX.verify_mode = ssl.CERT_NONE

_panel_tok = {"tok": None, "exp": 0}
_panel_lock = threading.Lock()


def panel_req(method, path, body=None, token=None, timeout=15):
    url = (CF.get("PANEL_API_URL") or "").rstrip("/") + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as r:
        return r.status, json.loads(r.read().decode("utf-8", "replace") or "{}")


def panel_token():
    with _panel_lock:
        now = time.time()
        if _panel_tok["tok"] and now < _panel_tok["exp"]:
            return _panel_tok["tok"]
        st, j = panel_req("POST", "/api/login", {
            "username": CF.get("PANEL_ADMIN_USER", ""),
            "password": CF.get("PANEL_ADMIN_PASS", "")})
        if st != 200 or not j.get("access_token"):
            raise RuntimeError(f"panel login failed ({st})")
        _panel_tok["tok"] = j["access_token"]
        _panel_tok["exp"] = now + 3000
        return _panel_tok["tok"]


def panel_delete_user(pid):
    """DELETE /api/users/{id} — 404 یعنی قبلاً حذف شده (موفق)."""
    tok = panel_token()
    st, j = panel_req("DELETE", f"/api/users/{int(pid)}", token=tok)
    if st in (200, 404):
        return True, st
    # شاید توکن منقضی شده — یک‌بار دیگر با لاگین تازه
    with _panel_lock:
        _panel_tok["tok"], _panel_tok["exp"] = None, 0
    tok = panel_token()
    st, j = panel_req("DELETE", f"/api/users/{int(pid)}", token=tok)
    return (st in (200, 404)), st


def panel_create_user(payload):
    """POST /api/users — همان قرارداد createSubscriptionForPlan در Next.
    خروجی: (ok, id, uuid)"""
    tok = panel_token()
    st, j = panel_req("POST", "/api/users", payload, token=tok)
    if st == 200 and j.get("uuid") and j.get("id") is not None:
        return True, j["id"], j["uuid"]
    # یک تلاش دیگر با توکن تازه
    with _panel_lock:
        _panel_tok["tok"], _panel_tok["exp"] = None, 0
    tok = panel_token()
    st, j = panel_req("POST", "/api/users", payload, token=tok)
    if st == 200 and j.get("uuid") and j.get("id") is not None:
        return True, j["id"], j["uuid"]
    return False, (j or {}).get("detail") or f"status {st}", None


# ---------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    server_version = "trialguard/2.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _html(self, status, text):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _client_ip(self):
        cf_ip = self.headers.get("CF-Connecting-IP")
        if cf_ip:
            return cf_ip.strip()
        xff = self.headers.get("X-Forwarded-For")
        if xff:
            return xff.split(",")[0].strip()
        return self.client_address[0] if self.client_address else "?"

    def _session_from_cookie(self):
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                if k == CF.get("SESSION_COOKIE", "mojban_session"):
                    return verify_session_cookie(v)
        return None

    def _admin_user(self):
        """کاربر ادمین از روی سشن + دیتابیس (نقش از DB — مقدار 'ADMIN' بزرگ)."""
        sess = self._session_from_cookie()
        if not sess:
            return None
        u = shop_user(sess.get("uid", ""))
        if not u or u.get("role") != "ADMIN" or u.get("banned"):
            return None
        return u

    def _csrf_ok(self):
        """هدر سفارشی (preflight را اجباری می‌کند) + دامنه‌ی مجاز برای Origin.
        نکته: front_proxy هدر Host را به 127.0.0.1:<پورت> بازنویسی می‌کند، پس
        Origin را با دامنه‌ی رسمی سایت (SITE_HOST) مقایسه می‌کنیم نه با Host."""
        if (self.headers.get("X-Requested-With") or "") != "XMLHttpRequest":
            return False
        org = (self.headers.get("Origin") or "").strip()
        if not org:
            return True          # بدون Origin — curl / تست لوکال
        try:
            nl = urllib.parse.urlparse(org).netloc.lower()
        except Exception:
            return False
        site = (CF.get("SITE_HOST") or "mojban.ir").strip().lower()
        return nl in (site, "www." + site)

    def _read_body(self, limit=32768):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > limit:
            return None
        try:
            return self.rfile.read(n)
        except Exception:
            return None

    def _drain_body(self, cap=1_000_000):
        """همیشه بدنه‌ی درخواست را بخوان — با HTTP/1.1 keep-alive، اگر بدنه
        خوانده نشود، بایت‌های باقی‌مانده درخواستِ بعدی را خراب می‌کنند (501)."""
        if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
            self.close_connection = True
            return b""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0:
            return b""
        if n > cap:
            self.close_connection = True
            try:
                self.rfile.read(min(n, cap))
            except Exception:
                pass
            return b""
        try:
            return self.rfile.read(n)
        except Exception:
            return b""

    # ---------------- POST
    def do_POST(self):
        ip = self._client_ip()
        raw = self._drain_body()
        path = self.path.split("?")[0]
        if path == "/internal/pv":
            return self.h_pv(ip, raw)
        if rate_limited(ip):
            return self._json(429, {"error": "درخواست‌های زیاد — کمی صبر کن"})
        if path == "/fp/beacon":
            return self.h_beacon(ip, raw)
        if path == "/api/trial":
            return self.h_trial(ip)
        if path == "/api/admin/users/delete":
            return self.h_admin_delete(ip, raw)
        return self._json(404, {"error": "not found"})

    # ---------------- GET
    def do_GET(self):
        ip = self._client_ip()
        if rate_limited(ip):
            return self._json(429, {"error": "درخواست‌های زیاد"})
        path = self.path.split("?")[0]
        if path in ("/fp/health", "/tg/health"):
            return self._json(200, {"ok": True, "gate": "trialguard/2.1",
                                    "enforce": CF.get("ENFORCE", "0")})
        if path == "/admin-tools":
            return self.h_admin_page()
        if path == "/api/admin/users":
            return self.h_admin_users()
        if path == "/api/admin/stats":
            return self.h_admin_stats()
        return self._json(404, {"error": "not found"})

    # ---------------- POST /fp/beacon
    def h_beacon(self, ip, raw):
        if not raw or len(raw) > 32768:
            return self._json(400, {"error": "bad request"})
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return self._json(400, {"error": "bad request"})
        if not isinstance(data, dict) or data.get("v") != 1 \
                or not isinstance(data.get("s"), dict):
            return self._json(400, {"error": "bad request"})
        s = {}
        for k in FP_KEYS:
            v = data["s"].get(k, "")
            if isinstance(v, (str, int, float)):
                s[k] = str(v)[:512]
        ua_hdr = (self.headers.get("User-Agent") or "").strip()
        ua = (s.get("ua") or ua_hdr or "").strip()
        s["ua"] = ua
        fp, cls = fp_from_signals(s, ua)
        nonce = secrets.token_hex(16)
        g = gdb()
        g.execute("insert into nonces(nonce,fp,cls,ua,ua_hdr,ip,created) "
                  "values(?,?,?,?,?,?,?)",
                  (nonce, fp, cls, ua, ua_hdr, ip, int(time.time())))
        g.commit()
        g.close()
        if random.random() < 0.1:
            try:
                gc()
            except Exception:
                pass
        return self._json(200, {"nonce": nonce})

    # ---------------- POST /api/trial
    def h_trial(self, ip):
        sess = self._session_from_cookie()
        uid = sess.get("uid") if sess else None
        if not uid:
            return self._json(401, {"error": "ابتدا وارد حساب شوید"})
        u = shop_user(uid)
        if not u:
            return self._json(401, {"error": "ابتدا وارد حساب شوید"})
        if u["banned"]:
            return self._json(403, {"error": "حساب شما مسدود است"})
        if u["trialUsed"] or has_trial_sub(uid):
            return self._json(409, {"error": "تست رایگان قبلاً استفاده شده"})
        g = gdb()
        if g.execute("select 1 from fp_grants where uid=?", (uid,)).fetchone():
            g.close()
            return self._json(409, {"error": "تست رایگان قبلاً استفاده شده"})
        wl = g.execute("select 1 from whitelist where uid=?", (uid,)).fetchone()
        g.close()
        if wl:
            log(f"WHITELIST uid={uid} username={u['username']} ip={ip}")
            event("ALLOW_WHITELIST", uid, ip, u["username"])
            sub_id, (status, resp) = grant_trial(uid, "", "", ip)
            log(f"GRANT uid={uid} sub={sub_id} (whitelist) ip={ip}")
            return self._json(status, resp)

        if CF.get("ENFORCE") != "1":
            log(f"PASS-THROUGH (ENFORCE=0) uid={uid} ip={ip}")
            event("ALLOW_PASSTHRU", uid, ip, u["username"])
            sub_id, (status, resp) = grant_trial(uid, "", "", ip)
            log(f"GRANT uid={uid} sub={sub_id} (passthru) ip={ip}")
            return self._json(status, resp)

        # ---- ENFORCE=1: اثر انگشت اجباری
        nonce = (self.headers.get("X-FPG") or "").strip()
        if not re.fullmatch(r"[0-9a-f]{8,64}", nonce):
            event("DENY_NONCE", uid, ip, "missing/invalid")
            return self._json(403, {"error": MSG_REFRESH})
        g = gdb()
        row = g.execute("select * from nonces where nonce=?", (nonce,)).fetchone()
        if not row or row["used"] or \
                int(time.time()) - row["created"] > int(CF["FP_NONCE_TTL"]):
            g.close()
            event("DENY_NONCE", uid, ip, "expired/used/unknown")
            return self._json(403, {"error": MSG_REFRESH})
        g.execute("update nonces set used=1, used_uid=? where nonce=?",
                  (uid, nonce))
        g.commit()
        g.close()
        ua_hdr = (self.headers.get("User-Agent") or "").strip()
        ua_body = (row["ua"] or "").strip()
        if ua_hdr and ua_body and ua_hdr != ua_body:
            log(f"UA-MISMATCH uid={uid} ip={ip} hdr={ua_hdr[:80]!r} body={ua_body[:80]!r}")
            event("DENY_UA", uid, ip, "ua mismatch beacon/header")
            return self._json(403, {"error": MSG_REFRESH})
        fp, cls = row["fp"] or "", row["cls"] or ""
        g = gdb()
        hit = g.execute("select uid from fp_grants where fp=? limit 1",
                        (fp,)).fetchone() if fp else None
        if hit:
            g.close()
            log(f"DENY-FP uid={uid} ip={ip} fp={fp[:12]} (prev uid={hit['uid']})")
            event("DENY_FP", uid, ip, f"fp {fp[:12]} prev={hit['uid'][:8]}")
            return self._json(403, {"error": MSG_FP_SEEN})
        hit = g.execute("select uid from fp_grants where cls=? and ip=? limit 1",
                        (cls, ip)).fetchone() if (cls and ip) else None
        if hit:
            g.close()
            log(f"DENY-CLSIP uid={uid} ip={ip} cls={cls[:12]} (prev uid={hit['uid']})")
            event("DENY_CLSIP", uid, ip, f"cls {cls[:12]} prev={hit['uid'][:8]}")
            return self._json(403, {"error": MSG_CLS_IP})
        g.close()
        if ip_limited(ip, uid):
            log(f"DENY-IPLIMIT uid={uid} ip={ip}")
            event("DENY_IPLIMIT", uid, ip, "per-ip cap")
            return self._json(429, {"error": MSG_IP_CAP})
        if cidr_limited(ip, uid):
            log(f"DENY-CIDR uid={uid} ip={ip} pre={_ip_prefix(ip)}")
            event("DENY_CIDR", uid, ip, "per-cidr cap")
            return self._json(429, {"error": MSG_IP_CAP})
        sub_id, (status, resp) = grant_trial(uid, fp, cls, ip)
        log(f"GRANT uid={uid} username={u['username']} fp={fp[:12]} cls={cls[:12]} "
            f"ip={ip} sub={sub_id}")
        event("ALLOW", uid, ip, f"fp {fp[:12]} cls {cls[:12]}")
        return self._json(status, resp)

    # ---------------- POST /internal/pv  (فقط front_proxy روی لوکال)
    def h_pv(self, ip, raw):
        if ip != "127.0.0.1":
            return self._json(403, {"error": "forbidden"})
        try:
            d = json.loads((raw or b"").decode("utf-8", "replace") or "{}")
        except Exception:
            return self._json(400, {"error": "bad request"})
        p = str(d.get("path") or "/")[:120]
        if not p.startswith("/"):
            p = "/"
        ua = (self.headers.get("X-PV-UA") or "")[:280]
        ipaddr = (self.headers.get("X-PV-IP") or "")[:60] or ip
        ref = str(d.get("ref") or "")[:180]
        g = gdb()
        g.execute("insert into pageviews(ts,ip,ua,ref,path) values(?,?,?,?,?)",
                  (int(time.time()), ipaddr, ua, ref, p))
        if random.random() < 0.02:
            try:
                g.execute("delete from pageviews where ts<?",
                          (int(time.time()) - 90 * 86400,))
            except Exception:
                pass
        g.commit()
        g.close()
        return self._json(200, {"ok": True})

    # ---------------- GET /admin-tools
    def h_admin_page(self):
        adm = self._admin_user()
        if not adm:
            return self._html(403, ADMIN_HTML_DENIED)
        return self._html(200, ADMIN_HTML)

    # ---------------- GET /api/admin/users?q=
    def h_admin_users(self):
        adm = self._admin_user()
        if not adm:
            return self._json(403, {"error": "دسترسی ادمین لازم است"})
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        q = (qs.get("q", [""])[0] or "").strip()[:64]
        db = sdb()
        like = f"%{q}%"
        rows = db.execute(
            """select u.id, u.username, u.fullName, u.role, u.walletToman,
                      u.trialUsed, u.banned, u.createdAt,
                      (select count(*) from "Subscription" s where s.userId=u.id) as subCount,
                      (select count(*) from "Subscription" s where s.userId=u.id and s.status='ACTIVE') as activeSubs,
                      (select count(*) from "Subscription" s where s.userId=u.id and s.panelUserId is not null) as panelSubs,
                      (select count(*) from "Transaction" t where t.userId=u.id) as txCount,
                      (select count(*) from "Ticket" k where k.userId=u.id) as ticketCount,
                      (select max(s2.expiresAt) from "Subscription" s2 where s2.userId=u.id) as lastExpires
               from "User" u
               where (?='' or u.username like ? or ifnull(u.fullName,'') like ? or u.id like ?)
               order by u.createdAt desc limit 40""",
            (q, like, like, like)).fetchall()
        users = [dict(r) for r in rows]
        uids = [u["id"] for u in users]
        subs_by = {}
        if uids:
            ph = ",".join("?" * len(uids))
            for s in db.execute(
                    f'select id,userId,name,kind,status,panelUserId,panelEmail,'
                    f'quotaBytes,expiresAt,createdAt from "Subscription" '
                    f'where userId in ({ph}) order by createdAt desc', uids).fetchall():
                subs_by.setdefault(s["userId"], []).append(dict(s))
        db.close()
        for u in users:
            u["subs"] = subs_by.get(u["id"], [])
        return self._json(200, {"ok": True, "users": users, "q": q})

    # ---------------- GET /api/admin/stats
    def h_admin_stats(self):
        adm = self._admin_user()
        if not adm:
            return self._json(403, {"error": "دسترسی ادمین لازم است"})
        g = gdb()
        since = int(time.time()) - 86400
        ev = {}
        for r in g.execute("select kind, count(*) n from events where ts>? group by kind",
                           (since,)).fetchall():
            ev[r["kind"]] = r["n"]
        gate = {"fp_grants": g.execute("select count(*) from fp_grants").fetchone()[0],
                "whitelist": g.execute("select count(*) from whitelist").fetchone()[0],
                "events24h": ev}
        pv = {}
        try:
            from datetime import timedelta, timezone
            tzir = timezone(timedelta(hours=3, minutes=30))
            nowt = time.time()
            mid = datetime.fromtimestamp(nowt, tzir).replace(
                hour=0, minute=0, second=0, microsecond=0).timestamp()
            d7, d30 = nowt - 7 * 86400, nowt - 30 * 86400
            pv = {"today": g.execute("select count(*) from pageviews where ts>=?", (mid,)).fetchone()[0],
                  "yesterday": g.execute("select count(*) from pageviews where ts>=? and ts<?", (mid - 86400, mid)).fetchone()[0],
                  "d7": g.execute("select count(*) from pageviews where ts>=?", (d7,)).fetchone()[0],
                  "d30": g.execute("select count(*) from pageviews where ts>=?", (d30,)).fetchone()[0],
                  "uniq30": g.execute("select count(distinct ip) from pageviews where ts>=?", (d30,)).fetchone()[0],
                  "direct30": g.execute("select count(*) from pageviews where ts>=? and (ref='' or ref is null)", (d30,)).fetchone()[0]}
            days = []
            for i in range(13, -1, -1):
                a = mid - i * 86400
                n = g.execute("select count(*) from pageviews where ts>=? and ts<?",
                              (a, a + 86400)).fetchone()[0]
                days.append({"d": datetime.fromtimestamp(a, tzir).strftime("%m/%d"), "n": n})
            pv["days"] = days
            pv["refs"] = [{"ref": r["ref"][:80], "n": r["n"]} for r in g.execute(
                "select ref, count(*) n from pageviews where ts>=? and ref!='' "
                "group by ref order by n desc limit 5", (d30,)).fetchall()]
            # t63: کلیدهای مستعار — داشبورد SPA کلیدهای pvToday/… را می‌خواند
            for _a, _b in (("today", "pvToday"), ("yesterday", "pvYesterday"),
                           ("d7", "pv7"), ("d30", "pv30"), ("uniq30", "pvUniq30"),
                           ("direct30", "pvDirect30")):
                pv[_b] = pv.get(_a, 0)
        except Exception:
            pv = {}
        g.close()
        db = sdb()
        shop = {"users": db.execute('select count(*) from "User"').fetchone()[0],
                "trialUsers": db.execute('select count(*) from "User" where trialUsed=1').fetchone()[0],
                "activeSubs": db.execute("select count(*) from \"Subscription\" where status='ACTIVE'").fetchone()[0]}
        db.close()
        return self._json(200, {"ok": True, "gate": gate, "shop": shop,
                                "enforce": CF.get("ENFORCE", "0"), "pv": pv})

    # ---------------- POST /api/admin/users/delete
    def h_admin_delete(self, ip, raw):
        adm = self._admin_user()
        if not adm:
            return self._json(403, {"error": "دسترسی ادمین لازم است"})
        if not self._csrf_ok():
            return self._json(403, {"error": "درخواست نامعتبر"})
        try:
            data = json.loads((raw or b"").decode("utf-8", "replace") or "{}")
        except Exception:
            return self._json(400, {"error": "درخواست نامعتبر"})
        uid = str(data.get("uid") or "")
        confirm = str(data.get("confirm") or "")
        delete_fp = bool(data.get("deleteFp"))
        if not re.fullmatch(r"[A-Za-z0-9]{8,40}", uid):
            return self._json(400, {"error": "شناسه کاربر نامعتبر است"})
        db = sdb()
        u = db.execute('select * from "User" where id=?', (uid,)).fetchone()
        if not u:
            db.close()
            return self._json(404, {"error": "کاربر پیدا نشد"})
        if u["role"] == "ADMIN":
            db.close()
            return self._json(400, {"error": "حساب ادمین قابل حذف نیست"})
        if uid == adm["id"]:
            db.close()
            return self._json(400, {"error": "نمی‌توانید حساب خودتان را حذف کنید"})
        if confirm != u["username"]:
            db.close()
            return self._json(400, {"error": "تأیید نام کاربری مطابقت ندارد"})
        subs = db.execute(
            "select id,panelUserId,kind,status from \"Subscription\" where userId=?",
            (uid,)).fetchall()
        counts = {
            "subs": db.execute('select count(*) from "Subscription" where userId=?', (uid,)).fetchone()[0],
            "tx": db.execute('select count(*) from "Transaction" where userId=?', (uid,)).fetchone()[0],
            "tickets": db.execute('select count(*) from "Ticket" where userId=?', (uid,)).fetchone()[0],
            "wallet": u["walletToman"],
        }
        db.close()

        # ۱) حذف کانفیگ‌های پنل (قبل از DB — در خطا، DB دست‌نخورده می‌ماند)
        panel_results = []
        for s in subs:
            pid = s["panelUserId"]
            if not pid:
                continue
            try:
                ok, st = panel_delete_user(pid)
            except Exception as e:
                log(f"ADMIN-DELETE-ABORT admin={adm['username']} uid={uid} "
                    f"panel={pid} err={e!r} ip={ip}")
                return self._json(502, {"error":
                                        f"حذف کانفیگ پنل ناموفق بود (panelUserId={pid}); "
                                        "هیچ چیزی حذف نشد — دوباره تلاش کنید",
                                        "panelUserId": pid, "detail": str(e)[:200]})
            panel_results.append({"panelUserId": pid, "status": st, "ok": ok})
            if not ok:
                return self._json(502, {"error":
                                        f"پنل حذف را نپذیرفت (panelUserId={pid}, status={st}); "
                                        "هیچ چیزی حذف نشد",
                                        "panelUserId": pid})

        # ۲) حذف کامل از دیتابیس فروشگاه — یک تراکنش اتمی
        db = sdb(readonly=False)
        try:
            db.execute("begin immediate")
            cur = db.execute('select id from "User" where id=?', (uid,)).fetchone()
            if not cur:
                db.rollback()
                db.close()
                return self._json(404, {"error": "کاربر پیدا نشد"})
            db.execute('delete from "TicketMessage" where ticketId in '
                       '(select id from "Ticket" where userId=?)', (uid,))
            db.execute('delete from "Ticket" where userId=?', (uid,))
            db.execute('delete from "GatewaySession" where userId=?', (uid,))
            db.execute('delete from "RefundRequest" where userId=?', (uid,))
            db.execute('delete from "Transaction" where userId=?', (uid,))
            db.execute('delete from "Subscription" where userId=?', (uid,))
            rc = db.execute('delete from "User" where id=?', (uid,)).rowcount
            if rc != 1:
                db.rollback()
                db.close()
                return self._json(500, {"error": "حذف کاربر ناموفق بود"})
            db.commit()
        except Exception as e:
            db.rollback()
            db.close()
            log(f"ADMIN-DELETE-DBFAIL admin={adm['username']} uid={uid} err={e!r} ip={ip}")
            return self._json(500, {"error": f"خطا در حذف از دیتابیس: {e}"[:200]})
        db.close()

        # ۳) gate.db — اثر انگشت (پیش‌فرض می‌ماند تا دستگاه دوباره تست نگیرد)
        g = gdb()
        if delete_fp:
            g.execute("delete from fp_grants where uid=?", (uid,))
        g.execute("delete from whitelist where uid=?", (uid,))
        g.commit()
        g.close()

        summary = {"username": u["username"], "uid": uid, "subs": counts["subs"],
                   "tx": counts["tx"], "tickets": counts["tickets"],
                   "walletToman": counts["wallet"],
                   "panel": panel_results, "fpRemoved": delete_fp}
        event("ADMIN_DELETE", uid, ip, json.dumps(summary, ensure_ascii=False))
        log(f"ADMIN-DELETE admin={adm['username']} uid={uid} username={u['username']} "
            f"subs={counts['subs']} tx={counts['tx']} tickets={counts['tickets']} "
            f"wallet={counts['wallet']} panel={len(panel_results)} "
            f"fpRemoved={delete_fp} ip={ip}")
        return self._json(200, {"ok": True, "summary": summary})


# ---------------------------------------------------------------- admin html
ADMIN_HTML_DENIED = """<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>دسترسی ندارید — موج‌بان</title></head>
<body style="font-family:Tahoma,sans-serif;background:#070B18;color:#E7ECF5;display:flex;align-items:center;justify-content:center;height:100vh;margin:0">
<div style="text-align:center"><div style="font-size:44px">🔒</div>
<h2>دسترسی ادمین لازم است</h2>
<p style="color:#8B96AB">وارد حساب ادمین شوید و دوباره این صفحه را باز کنید.</p>
<a href="/" style="color:#38BDF8">← بازگشت به موج‌بان</a></div></body></html>"""

ADMIN_HTML = """<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>ابزار ادمین — موج‌بان</title>
<style>
:root{--bg:#070B18;--card:#0E1526;--line:#1D2A44;--tx:#E7ECF5;--mut:#8B96AB;--acc:#38BDF8;--ok:#34D399;--warn:#FBBF24;--dan:#F87171}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);font-family:Vazirmatn,Tahoma,sans-serif;padding:20px}
.wrap{max-width:1100px;margin:0 auto}h1{font-size:20px;margin:0 0 4px}h1 small{color:var(--mut);font-weight:400;font-size:12px}
.bar{display:flex;gap:8px;margin:14px 0;flex-wrap:wrap}
input[type=text]{flex:1;min-width:200px;background:var(--card);border:1px solid var(--line);color:var(--tx);border-radius:10px;padding:10px 14px;font-size:14px;outline:none}
button{cursor:pointer;border:0;border-radius:10px;padding:10px 16px;font-size:14px;font-family:inherit}
.b-acc{background:var(--acc);color:#04121F;font-weight:700}
.b-gh{background:var(--card);color:var(--tx);border:1px solid var(--line)}
.b-dan{background:var(--dan);color:#2A0505;font-weight:700}
.stats{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}
.chip{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:6px 12px;font-size:12px;color:var(--mut)}
.chip b{color:var(--tx)}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden;font-size:13px}
th,td{padding:9px 10px;text-align:right;border-bottom:1px solid var(--line)}
th{color:var(--mut);font-weight:600;font-size:12px;background:#0B1220}
tr:last-child td{border-bottom:0}
.tag{display:inline-block;border-radius:6px;padding:1px 7px;font-size:11px;margin-inline-start:4px}
.t-ok{background:#0B2E22;color:var(--ok)}.t-dan{background:#331414;color:var(--dan)}.t-warn{background:#33290E;color:var(--warn)}.t-mut{background:#141D33;color:var(--mut)}
.detail{background:#0B1220;border-top:1px solid var(--line)}
.detail table{background:transparent;border:0}
.msg{padding:10px 14px;border-radius:10px;margin:10px 0;display:none;font-size:13px}
.m-ok{background:#0B2E22;color:var(--ok);border:1px solid #14532D}
.m-err{background:#331414;color:var(--dan);border:1px solid #7F1D1D}
.overlay{position:fixed;inset:0;background:rgba(2,6,16,.75);display:none;align-items:center;justify-content:center;z-index:9;padding:16px}
.modal{background:var(--card);border:1px solid var(--line);border-radius:14px;max-width:520px;width:100%;padding:20px}
.modal h3{margin:0 0 10px;font-size:16px;color:var(--dan)}
.modal .sum{background:#0B1220;border:1px solid var(--line);border-radius:10px;padding:10px 12px;font-size:13px;line-height:2;margin:10px 0}
.modal label{display:flex;gap:8px;align-items:flex-start;font-size:13px;color:var(--mut);margin:10px 0;line-height:1.9}
.modal input[type=text]{width:100%;margin-top:6px}
.row{display:flex;gap:8px;justify-content:flex-start;margin-top:14px}
.mut{color:var(--mut);font-size:12px}
#banner{margin-top:8px}
</style></head><body><div class="wrap">
<h1>🛠 ابزار ادمین موج‌بان <small>حذف کامل کاربر — کاربر، اشتراک‌ها، تراکنش‌ها، تیکت‌ها و کانفیگ پنل</small></h1>
<div class="stats" id="stats"></div>
<div id="pvbox"></div>
<div class="bar">
  <input type="text" id="q" placeholder="جستجو: نام کاربری، نام یا بخشی از شناسه…" autocomplete="off">
  <button class="b-acc" onclick="search()">جستجو</button>
  <button class="b-gh" onclick="allUsers()">همه (۴۰ اخیر)</button>
</div>
<div id="banner"></div>
<div id="tbl"></div>
<p class="mut">نکته: حذف کامل، کاربر را از فروشگاه (حساب، اشتراک‌ها، تراکنش‌ها، تیکت‌ها، درگاه‌ها) و کانفیگ‌هایش را از پنل kaveh حذف می‌کند و قابل بازگشت نیست. اثر انگشت دستگاه به‌پیش‌فرض می‌ماند تا همان دستگاه دوباره تست رایگان نگیرد.</p>
</div>
<div class="overlay" id="ov"><div class="modal" id="modal"></div></div>
<script>
var $=function(s){return document.querySelector(s)};
var CUR=null;
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
function money(n){return new Intl.NumberFormat('fa-IR').format(n||0)+' تومان'}
function dt(ms){if(!ms)return '—';try{return new Intl.DateTimeFormat('fa-IR',{dateStyle:'short',timeStyle:'short'}).format(new Date(ms))}catch(e){return '—'}}
function api(p,o){o=o||{};o.headers=Object.assign({'X-Requested-With':'XMLHttpRequest'},o.headers||{});
  return fetch(p,o).then(function(r){return r.json().catch(function(){return{}}).then(function(j){if(!r.ok)throw new Error(j.error||('HTTP '+r.status));return j})})}
function banner(ok,msg){var b=$('#banner');b.style.display='block';b.className='msg '+(ok?'m-ok':'m-err');b.textContent=msg}
function loadStats(){api('/api/admin/stats').then(function(j){
  var g=j.gate||{},s=j.shop||{},e=g.events24h||{},p=j.pv||{};
  var den=(e.DENY_FP||0)+(e.DENY_CLSIP||0)+(e.DENY_IPLIMIT||0)+(e.DENY_CIDR||0)+(e.DENY_NONCE||0)+(e.DENY_UA||0);
  $('#stats').innerHTML=
   '<span class="chip">کاربران: <b>'+new Intl.NumberFormat('fa-IR').format(s.users||0)+'</b></span>'+
   '<span class="chip">تست‌گرفته: <b>'+new Intl.NumberFormat('fa-IR').format(s.trialUsers||0)+'</b></span>'+
   '<span class="chip">اشتراک فعال: <b>'+new Intl.NumberFormat('fa-IR').format(s.activeSubs||0)+'</b></span>'+
   '<span class="chip">اثر انگشت ثبت‌شده: <b>'+new Intl.NumberFormat('fa-IR').format(g.fp_grants||0)+'</b></span>'+
   '<span class="chip">ردشده ۲۴س: <b>'+new Intl.NumberFormat('fa-IR').format(den)+'</b></span>'+
   '<span class="chip">مجاز ۲۴س: <b>'+new Intl.NumberFormat('fa-IR').format(e.ALLOW||0)+'</b></span>'+
   '<span class="chip">حالت: <b>'+(j.enforce==='1'?'اجباری':'آماده‌سازی')+'</b></span>';
  var mx=1;((p.days||[]).forEach(function(x){if(x.n>mx)mx=x.n}));
  var bars=((p.days||[]).map(function(x){return '<div style="flex:1;display:flex;flex-direction:column;align-items:center;gap:3px"><div style="width:100%;max-width:26px;height:'+(4+Math.round(x.n*52/mx))+'px;background:linear-gradient(180deg,#38BDF8,#0EA5E9);border-radius:4px 4px 0 0;opacity:'+(x.n?1:.25)+'" title="'+x.d+' — '+x.n+' بازدید"></div><div style="font-size:9px;color:var(--mut)">'+x.d+'</div></div>'}).join(''));
  var refs=((p.refs||[]).map(function(x){return '<span class="chip">🔗 '+esc(x.ref).replace(/^https?:\/\//,'').slice(0,40)+': <b>'+x.n+'</b></span>'}).join('')||'<span class="chip">🔗 ارجاع خارجی هنوز ثبت نشده</span>');
  $('#pvbox').innerHTML='<div style="font-size:12px;color:var(--mut);margin-top:12px">👁 بازدید صفحه اصلی — ۱۴ روز اخیر (به‌وقت تهران)</div>'+
   '<div style="display:flex;gap:6px;align-items:flex-end;height:84px;margin:6px 0 2px">'+bars+'</div>'+
   '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px"><span class="chip">امروز: <b>'+(p.today||0)+'</b></span><span class="chip">دیروز: <b>'+(p.yesterday||0)+'</b></span><span class="chip">۷روز: <b>'+(p.d7||0)+'</b></span><span class="chip">۳۰روز: <b>'+(p.d30||0)+'</b></span><span class="chip">یکتای ۳۰روز: <b>'+(p.uniq30||0)+'</b></span><span class="chip">مستقیم ۳۰روز: <b>'+(p.direct30||0)+'</b></span>'+refs+'</div>';
}).catch(function(e){$('#stats').innerHTML='<span class="chip t-dan">آمار: '+esc(e.message)+'</span>'})}
function subRows(u){return (u.subs||[]).map(function(s){
  var st=s.status==='ACTIVE'?'<span class="tag t-ok">فعال</span>':'<span class="tag t-mut">'+esc(s.status)+'</span>';
  var pn=s.panelUserId?'<span class="tag t-warn">پنل: '+esc(s.panelUserId)+'</span>':'<span class="tag t-mut">بدون پنل</span>';
  return '<tr><td>'+esc(s.kind)+'</td><td>'+esc(s.name||'')+'</td><td>'+st+pn+'</td><td class="mut">'+dt(s.expiresAt)+'</td></tr>'}).join('')}
function render(users){var t=$('#tbl');
 if(!users.length){t.innerHTML='<table><tr><td style="padding:20px" class="mut">موردی پیدا نشد</td></tr></table>';return}
 var rows=users.map(function(u,i){
  var tags='';
  if(u.role==='ADMIN')tags+='<span class="tag t-warn">ادمین</span>';
  if(u.banned)tags+='<span class="tag t-dan">بن</span>';
  if(u.trialUsed)tags+='<span class="tag t-mut">تست‌گرفته</span>';
  return '<tr>'+
   '<td><b>'+esc(u.username)+'</b> '+tags+'<br><span class="mut">'+esc(u.fullName||'')+'</span></td>'+
   '<td>'+money(u.walletToman)+'</td>'+
   '<td>'+u.subCount+' <span class="mut">(' +u.activeSubs+' فعال / '+u.panelSubs+' پنل)</span></td>'+
   '<td>'+u.txCount+'</td><td>'+u.ticketCount+'</td>'+
   '<td class="mut">'+dt(u.createdAt)+'</td>'+
   '<td><button class="b-dan" onclick="openDel('+i+')">حذف کامل</button> '+
   '<button class="b-gh" onclick="toggleDet('+i+')">جزئیات</button></td></tr>'+
   '<tr class="detail" id="det'+i+'" style="display:none"><td colspan="7"><b>اشتراک‌ها:</b><table style="margin-top:6px"><tr><th>نوع</th><th>نام</th><th>وضعیت</th><th>انقضا</th></tr>'+(subRows(u)||'<tr><td colspan="4" class="mut">—</td></tr>')+'</table></td></tr>'});
 t.innerHTML='<table><tr><th>کاربر</th><th>کیف پول</th><th>اشتراک‌ها</th><th>تراکنش</th><th>تیکت</th><th>ساخت</th><th>عملیات</th></tr>'+rows.join('')+'</table>'}
function toggleDet(i){var d=$('#det'+i);d.style.display=d.style.display==='none'?'table-row':'none'}
function search(){var q=$('#q').value.trim();if(!q)return allUsers();
 api('/api/admin/users?q='+encodeURIComponent(q)).then(function(j){CUR=j.users;render(CUR)}).catch(function(e){banner(0,e.message)})}
function allUsers(){api('/api/admin/users').then(function(j){CUR=j.users;render(CUR)}).catch(function(e){banner(0,e.message)})}
function openDel(i){var u=CUR[i];
 $('#ov').style.display='flex';
 $('#modal').innerHTML='<h3>حذف کامل کاربر «'+esc(u.username)+'»</h3>'+
  '<div class="sum">اشتراک‌ها: <b>'+u.subCount+'</b> ('+u.panelSubs+' متصل به پنل)<br>'+
  'تراکنش‌ها: <b>'+u.txCount+'</b> — تیکت‌ها: <b>'+u.ticketCount+'</b><br>'+
  'کیف پول: <b>'+money(u.walletToman)+'</b><br>'+
  '<span style="color:var(--warn)">⚠ این عملیات قابل بازگشت نیست. کانفیگ‌های پنل هم حذف می‌شوند و کاربر قطع می‌شود.</span></div>'+
  '<label><input type="checkbox" id="delfp"> حذف اثر انگشت دستگاه (فقط اگر می‌خواهید همین دستگاه بتواند دوباره تست رایگان بگیرد)</label>'+
  '<div class="mut">برای تأیید، نام کاربری را دقیق تایپ کنید:</div>'+
  '<input type="text" id="cfn" placeholder="'+esc(u.username)+'" autocomplete="off">'+
  '<div class="row"><button class="b-dan" id="go" disabled>حذف قطعی</button>'+
  '<button class="b-gh" onclick="closeModal()">انصراف</button></div>';
 var c=$('#cfn'),go=$('#go');
 c.addEventListener('input',function(){go.disabled=c.value!==u.username});
 go.addEventListener('click',function(){doDel(u)})}
function closeModal(){$('#ov').style.display='none'}
function doDel(u){var body=JSON.stringify({uid:u.id,confirm:u.username,deleteFp:$('#delfp').checked});
 api('/api/admin/users/delete',{method:'POST',body:body,headers:{'Content-Type':'application/json'}})
 .then(function(j){var s=j.summary||{};
   var p=(s.panel||[]).map(function(x){return x.panelUserId+'('+x.status+')'}).join('، ');
   banner(1,'کاربر '+s.username+' کامل حذف شد — اشتراک: '+s.subs+'، تراکنش: '+s.tx+'، تیکت: '+s.tickets+'، پنل: '+(p||'—')+'، اثر انگشت: '+(s.fpRemoved?'حذف شد':'ماند'));
   closeModal();loadStats();allUsers()})
 .catch(function(e){banner(0,e.message)})}
$('#ov').addEventListener('click',function(e){if(e.target===this)closeModal()});
$('#q').addEventListener('keydown',function(e){if(e.key==='Enter')search()});
loadStats();allUsers();
</script></body></html>"""


# ---------------------------------------------------------------- cli
def cli_allow(username):
    db = sdb()
    r = db.execute("select id,username,trialUsed from \"User\" where username=?",
                   (username,)).fetchone()
    db.close()
    if not r:
        print("user not found"); return 1
    g = gdb()
    g.execute("insert or replace into whitelist(uid,note,ts) values(?,?,?)",
              (r["id"], "manual allow", int(time.time())))
    g.commit(); g.close()
    print(f"whitelisted {r['username']} ({r['id']}) trialUsed={r['trialUsed']}")
    return 0


def cli_stats():
    g = gdb()
    for t in ("nonces", "fp_grants", "ip_log", "whitelist", "events"):
        try:
            n = g.execute(f"select count(*) from {t}").fetchone()[0]
            print(f"{t}: {n}")
        except Exception as e:
            print(f"{t}: ERR {e}")
    g.close()
    print("--- events (آخرین ۱۵ مورد) ---")
    g = gdb()
    import datetime as _dt
    for r in g.execute("select ts,kind,uid,ip,detail from events "
                       "order by ts desc limit 15"):
        t = _dt.datetime.fromtimestamp(r["ts"]).strftime("%m-%d %H:%M")
        print(f"{t} {r['kind']:<16} {r['ip']:<28} {r['uid'][:8]} {r['detail']}")
    g.close()


def cli_fps():
    g = gdb()
    import datetime as _dt
    for r in g.execute("select uid,fp,cls,ip,ts from fp_grants order by ts desc limit 20"):
        t = _dt.datetime.fromtimestamp(r["ts"]).strftime("%m-%d %H:%M")
        print(f"{t} uid={r['uid'][:8]} fp={r['fp'][:12]} cls={r['cls'][:12]} ip={r['ip']}")
    g.close()


def main():
    global CF
    CF = load_config()
    init_gate_db()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "allow":
        sys.exit(cli_allow(sys.argv[2]))
    if cmd == "stats":
        cli_stats(); return
    if cmd == "fps":
        cli_fps(); return
    if cmd == "run":
        srv = ThreadingHTTPServer(("127.0.0.1", int(CF["PORT"])), Handler)
        log(f"trialguard v2.1 listening on 127.0.0.1:{CF['PORT']} "
            f"ENFORCE={CF.get('ENFORCE','0')} "
            f"panel={'set' if CF.get('PANEL_ADMIN_PASS') else 'NOT-SET'}")
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
