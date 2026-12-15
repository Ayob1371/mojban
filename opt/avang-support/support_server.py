#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Mojban Support & Ticket Service (stdlib only)
- Serves /support/api/* (proxied by Next.js rewrite from port 80)
- Auth: verifies the site's mojban_session cookie (HMAC-SHA256, AVANG_SECRET)
- DB: /opt/avang/data/app.db (SQLite, same file as main app — WAL friendly)
- AI assistant: Persian FAQ engine with live data (plans / wallet / subscriptions)
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB_PATH = os.environ.get("SUPPORT_DB", "/opt/avang/data/app.db")
SECRET = os.environ.get("AVANG_SECRET", "")
PORT = int(os.environ.get("SUPPORT_PORT", "8090"))
COOKIE_NAME = "mojban_session"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler("/opt/avang-support/support.log"),
              logging.StreamHandler()],
)
log = logging.getLogger("support")

# ---------------------------------------------------------------- database --
_local = threading.local()


def db():
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=8000")
        conn.execute("PRAGMA journal_mode=WAL")
        _local.conn = conn
    return conn


def q1(sql, args=()):
    return db().execute(sql, args).fetchone()


def qall(sql, args=()):
    return db().execute(sql, args).fetchall()


def run(sql, args=()):
    cur = db().execute(sql, args)
    return cur


def new_id(prefix):
    return prefix + "_" + secrets.token_hex(10)



# ------------------------------------------------------------- tg relay --
TG_RELAY_URL = os.environ.get("TG_RELAY_URL", "")
TG_RELAY_KEY = os.environ.get("TG_RELAY_KEY", "")


def notify_tg(kind, **f):
    """اطلاع‌رسانی تلگرام: رله از طریق پنل ترکیه (api.telegram.org از ایران بسته است).
    فایر-اند-فورگت در ترد جدا؛ هیچ‌وقت مسیر اصلی تیکت را بلاک نمی‌کند."""
    if not TG_RELAY_URL or not TG_RELAY_KEY:
        return

    def _send():
        try:
            import ssl as _ssl
            import urllib.request as _ur
            ctx = _ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = _ssl.CERT_NONE
            req = _ur.Request(TG_RELAY_URL, data=json.dumps(dict(kind=kind, **f)).encode(),
                              headers={"Content-Type": "application/json",
                                       "X-Notify-Key": TG_RELAY_KEY})
            with _ur.urlopen(req, timeout=10, context=ctx) as r:
                log.info("tg notify %s -> %s", kind, r.status)
        except Exception as e:
            log.warning("tg notify %s failed: %s", kind, str(e)[:140])

    threading.Thread(target=_send, daemon=True).start()


# ------------------------------------------------------------------- auth --
def get_session_user(headers):
    """Verify mojban_session cookie exactly like the Next.js app does."""
    cookie = headers.get("Cookie", "") or headers.get("cookie", "")
    m = re.search(COOKIE_NAME + r"=([^;]+)", cookie)
    if not m or not SECRET:
        return None
    val = m.group(1).strip()
    if "." not in val:
        return None
    payload, sig = val.rsplit(".", 1)
    try:
        expect = base64.urlsafe_b64encode(
            hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).digest()
        ).decode().rstrip("=")
        if not hmac.compare_digest(sig, expect):
            return None
        pad = payload + "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(pad))
        if int(data.get("exp", 0)) < int(time.time() * 1000):
            return None
        uid = data.get("uid")
        if not uid:
            return None
    except Exception:
        return None
    row = q1('SELECT id,username,role,walletToman,banned,fullName,telegram,createdAt '
             'FROM "User" WHERE id=?', (uid,))
    if not row or row["banned"]:
        return None
    return dict(row)


# ------------------------------------------------------------------- utils --
FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


_FA = str.maketrans("0123456789,", "۰۱۲۳۴۵۶۷۸۹٬")


def fmt_money(n):
    return "{:,}".format(int(n or 0)).translate(_FA)


def iso(dtstr):
    """Timestamp -> ISO string for JS Date (UTC). Handles str and epoch-ms int."""
    if dtstr is None:
        return None
    if isinstance(dtstr, (int, float)):
        import datetime as _dt
        return _dt.datetime.fromtimestamp(dtstr / 1000.0, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return dtstr.replace(" ", "T") + "Z"


CATEGORIES = {
    "PAYMENT": "پرداخت و شارژ کیف پول",
    "SUBSCRIPTION": "اشتراک و پلن‌ها",
    "CONNECTION": "اتصال و کیفیت سرویس",
    "REFUND": "برگشت وجه",
    "ACCOUNT": "حساب کاربری",
    "OTHER": "سایر",
}
PRIORITIES = {"LOW": "کم", "NORMAL": "عادی", "HIGH": "مهم", "URGENT": "فوری"}
STATUSES = {"OPEN": "در انتظار پاسخ", "ANSWERED": "پاسخ داده شد",
            "CLOSED": "بسته شده"}

# ---------------------------------------------------------- rate limiting --
_rl_lock = threading.Lock()
_rl = {}


def rate_ok(key, limit, window):
    now = time.time()
    with _rl_lock:
        arr = [t for t in _rl.get(key, []) if now - t < window]
        if len(arr) >= limit:
            _rl[key] = arr
            return False
        arr.append(now)
        _rl[key] = arr
        return True


# =============================================== AI ASSISTANT (FAQ engine) ==
STOP = set("""و در به از که را با این است برای های هست بود شده می کنم کنی کند کنیم بده بدهید چی چه چطور چگونه چیه کجا کی چرا آیا ممکن لطفا لطفاا بابا دیگه هم یا روی تا یه یک درباره میشه بشه هستم هستید باشه باشند دارم دارید دارد داشت هلپ help من تو شما اون اینا""".split())

CARD_NUMBER = (os.environ.get("AVANG_CARD_NUMBER") or "REDACTED").strip()
CARD_HOLDER = os.environ.get("AVANG_CARD_HOLDER", "ایوب کرامتی").strip()
CARD_BANK = os.environ.get("AVANG_CARD_BANK", "بانک ملت").strip()
GUIDE_URL = "/guide.html"

# suffixes stripped before matching (light stemming for Persian)
_SUFFIXES = ("هایمان", "هایتان", "هایم", "هایت", "هایش", "های", "مان", "تان",
             "شون", "ام", "ات", "اش", "یم", "ید", "ند")


def _stem(w):
    if len(w) > 4:
        for sfx in _SUFFIXES:
            if w.endswith(sfx) and len(w) - len(sfx) >= 3:
                return w[: -len(sfx)]
    return w


def norm(t):
    t = (t or "").lower().strip()
    t = t.translate(FA_DIGITS)
    t = t.replace("ي", "ی").replace("ك", "ک").replace("أ", "ا").replace("إ", "ا")
    t = t.replace("ؤ", "و").replace("ة", "ه").replace("ٔ", "")
    t = t.replace("\u200c", " ").replace("‌", " ")
    t = re.sub(r"[^\w\s/]", " ", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def toks(t):
    raw = [w for w in norm(t).split() if w not in STOP and len(w) > 1]
    out = []
    for w in raw:
        s = _stem(w)
        out.append(s)
        if s != w:
            out.append(w)
    return out


import difflib as _difflib


def _fuzzy_hit(w, vocab):
    """Return True if token w is a close typo of something in vocab."""
    if len(w) < 4:
        return False
    best = 0.0
    for v in vocab:
        if abs(len(v) - len(w)) > 3:
            continue
        r = _difflib.SequenceMatcher(None, w, v).ratio()
        if r > best:
            best = r
            if best >= 0.86:
                return True
    return best >= 0.86


def live_plans():
    try:
        rows = qall('SELECT name,kind,quotaGb,days,devices,priceToman,badge FROM "Plan" '
                    'WHERE active=1 ORDER BY sortOrder')
    except Exception:
        rows = []
    if not rows:
        return "فعلاً لیست پلن‌ها در دسترس نیست — چند دقیقه دیگر دوباره بپرس یا تیکت بزن."
    vol, vip = [], []
    for r in rows:
        kind = r["kind"] if "kind" in r.keys() else "VOLUME"
        desc = []
        if r["quotaGb"]:
            desc.append("{} گیگابایت".format(r["quotaGb"]))
        if r["days"]:
            desc.append("{} روزه".format(r["days"]))
            if not r["quotaGb"]:
                desc.append("حجم نامحدود")
        desc.append("{} کاربر هم‌زمان".format(r["devices"]))
        line = "• {}{} — {} — {} تومان".format(
            r["name"], (" [" + r["badge"] + "]") if r["badge"] else "",
            "، ".join(desc), fmt_money(r["priceToman"]))
        (vip if kind == "VIP" else vol).append(line)
    lines = ["قیمت پلن‌های موج‌بان:"]
    if vol:
        lines.append("حجمی (بدون محدودیت زمانی):")
        lines += vol
    if vip:
        lines.append("اختصاصی گیم و ترید (حجم نامحدود، ۳۰ روزه):")
        lines += vip
    lines.append("")
    lines.append("خرید: پیشخوان ← بخش پلن‌ها — بعد از شارژ کیف پول، لینک اشتراک همان لحظه صادر می‌شود.")
    return "\n".join(lines)


def live_wallet(user):
    return ("موجودی کیف پولت الان {} تومان است.".format(fmt_money(user["walletToman"]))) \
        if user["walletToman"] > 0 else \
        ("موجودی کیف پولت الان صفر است.\n"
         "شارژ: پیشخوان ← کیف پول ← افزایش موجودی — کارت‌به‌کارت خودکار (سریع‌ترین)، درگاه بانکی یا تتر.")


def live_subs(user):
    try:
        rows = qall('SELECT name,status,quotaBytes,usedBytes,expiresAt FROM "Subscription" '
                    'WHERE userId=? ORDER BY createdAt DESC LIMIT 6', (user["id"],))
    except Exception:
        rows = []
    act = [r for r in rows if r["status"] == "ACTIVE"]
    if not rows:
        return ("هنوز اشتراکی نداری.\n"
                "مسیر: پیشخوان ← «تست رایگان ۲۰۰ مگ» برای امتحان، یا «+ اشتراک جدید» برای خرید.\n"
                "بعد از خرید، «کانفیگ‌های فعال» همان بالای پیشخوان ظاهر می‌شود.")
    lines = []
    if act:
        lines.append("کانفیگ‌های فعال تو:")
        for r in act:
            used = (r["usedBytes"] or 0) / 1e9
            tot = (r["quotaBytes"] or 0) / 1e9
            _etxt, _ = _ts(r["expiresAt"])
            exp = (_etxt or "")[:10] if r["expiresAt"] else "نامحدود"
            if tot:
                lines.append("• {} — {} از {} گیگ مصرف شده — انقضا: {}".format(
                    r["name"], fa_num(round(used, 1)), fa_num(round(tot, 1)), exp))
            else:
                lines.append("• {} — انقضا: {}".format(r["name"], exp))
        old = len(rows) - len(act)
        if old > 0:
            lines.append("(+{} اشتراک قدیمی/غیرفعال در پیشخوان)".format(old))
        lines.append("")
        lines.append("لینک و QR هر کدام: پیشخوان ← کانفیگ‌های فعال (بالای صفحه) ← «کپی لینک».")
    else:
        lines.append("هیچ اشتراک فعالی نداری — همهٔ اشتراک‌هایت منقضی یا تمام شده‌اند.")
        lines.append("تمدید: پیشخوان ← اشتراک ← «⚡ تمدید»، یا یک پلن جدید بخر.")
    return "\n".join(lines)


def fa_num(x):
    return str(x).translate(str.maketrans("0123456789.", "۰۱۲۳۴۵۶۷۸۹٫"))


def _ts(v):
    """Timestamp cell -> (display 'YYYY-MM-DD HH:MM', epoch_ms or None). Handles int-ms and str."""
    import datetime as _dt
    if v is None:
        return "", None
    if isinstance(v, (int, float)):
        try:
            d0 = _dt.datetime.fromtimestamp(v / 1000.0, _dt.timezone.utc)
            return d0.strftime("%Y-%m-%d %H:%M"), int(v)
        except Exception:
            return "", None
    s = str(v)
    ms = None
    try:
        t0 = _dt.datetime.fromisoformat(s.replace(" ", "T").replace("Z", "")).replace(tzinfo=_dt.timezone.utc)
        ms = int(t0.timestamp() * 1000)
    except Exception:
        pass
    return s.replace("T", " ")[:16], ms


def fa_num(x):
    return str(x).translate(str.maketrans("0123456789.", "۰۱۲۳۴۵۶۷۸۹٫"))


def _ts(v):
    """Timestamp cell -> (display 'YYYY-MM-DD HH:MM', epoch_ms or None). Handles int-ms and str."""
    import datetime as _dt
    if v is None:
        return "", None
    if isinstance(v, (int, float)):
        try:
            d0 = _dt.datetime.fromtimestamp(v / 1000.0, _dt.timezone.utc)
            return d0.strftime("%Y-%m-%d %H:%M"), int(v)
        except Exception:
            return "", None
    s = str(v)
    ms = None
    try:
        t0 = _dt.datetime.fromisoformat(s.replace(" ", "T").replace("Z", "")).replace(tzinfo=_dt.timezone.utc)
        ms = int(t0.timestamp() * 1000)
    except Exception:
        pass
    return s.replace("T", " ")[:16], ms


def live_configs(user):
    try:
        n = q1('SELECT COUNT(*) c FROM "Subscription" WHERE userId=? AND status="ACTIVE"',
               (user["id"],))["c"]
    except Exception:
        n = 0
    if n:
        return ("تو {} کانفیگ فعال داری 🌊\n"
                "جاش: پیشخوان ← همین اول صفحه، بخش «کانفیگ‌های فعال».\n"
                "کنار هر کانفیگ دکمهٔ «کپی لینک» و «QR» هست — لینک را در اپ (v2rayNG/Hiddify/V2Box) اضافه کن و Update بزن.").format(fa_num(n))
    return ("فعلاً کانفیگ فعالی نداری.\n"
            "برای ساختن: پیشخوان ← «+ اشتراک جدید» (یا «تست رایگان ۲۰۰ مگ») — بعد از خرید، کانفیگ "
            "همان بالا در بخش «کانفیگ‌های فعال» ظاهر می‌شود.")


def live_card():
    return ("کارت مقصد برای کارت‌به‌کارت:\n"
            "{} ({} — {})\n\n"
            "همیشه اول داخل سایت «مبلغ یکتا» بگیر و دقیقاً همان عدد را واریز کن — "
            "بدون مبلغ یکتا، واریزی خودکار به کیف پولت وصل نمی‌شود.".format(
                CARD_NUMBER, CARD_BANK, CARD_HOLDER))


def live_last_tx(user):
    try:
        r = q1('SELECT id,amountToman,status,createdAt,ref,note,meta FROM "Transaction" '
               'WHERE userId=? AND type="TOPUP_CARD" ORDER BY createdAt DESC LIMIT 1',
               (user["id"],))
    except Exception:
        r = None
    st = dict(r) if r else None
    lines = []
    if not st:
        return ("هیچ واریز کارت‌به‌کارتی برای حسابت ثبت نشده.\n"
                "اگر همین حالا واریز کرده‌ای: اول داخل سایت «مبلغ یکتا» بگیر، همان عدد را واریز کن — "
                "پیامک بانک که برسد خودکار شارژ می‌شود.")
    amt = fmt_money(st["amountToman"])
    created, created_ms = _ts(st["createdAt"])
    if st["status"] == "CONFIRMED":
        lines.append("آخرین واریز کارت‌به‌کارتت ({} تومان، {}) تأیید شده و به کیف پولت اضافه شده ✅".format(amt, created))
        lines.append("موجودی فعلی: {} تومان".format(fmt_money(user["walletToman"])))
    elif st["status"] == "PENDING":
        mins = 0
        try:
            import datetime as _dt
            if created_ms:
                mins = int((time.time() * 1000 - created_ms) // 60000)
            else:
                t0 = _dt.datetime.fromisoformat(str(st["createdAt"]).replace(" ", "T").replace("Z", "")).replace(tzinfo=_dt.timezone.utc)
                mins = int((_dt.datetime.now(_dt.timezone.utc) - t0).total_seconds() // 60)
        except Exception:
            pass
        lines.append("واریز {} تومانی ({}) هنوز در انتظار تطبیق است ⏳".format(amt, created))
        lines.append("یادت باشد: فقط واریزِ «دقیقاً مبلغ یکتا» خودکار شارژ می‌شود — نه یک ریال کمتر، نه بیشتر.")
        lines.append("اگر مبلغ یکتا ({}) را دقیق واریز کرده‌ای، معمولاً زیر ۲ دقیقه شارژ می‌شود.".format(amt))
        if mins >= 10:
            lines.append("چون بیش از ۱۰ دقیقه گذشته، اگر مطمئنی مبلغ یکتا را دقیق واریز کردی، تیکت بزن تا اپراتور بررسش کند.")
    else:
        lines.append("آخرین واریز کارت‌به‌کارتی تو ({} تومان) بسته/رد شده — یعنی مبلغ یکتا دقیق واریز نشده بود.".format(amt))
        lines.append("راه درست: کیف پول ← کارت‌به‌کارت ← مبلغ و ۴رقم آخر کارت ← «دریافت مبلغ یکتا» ← واریز دقیقاً همان عدد.")
        lines.append("اگر پول واریز شده ولی مبلغ یکتا نبوده، پولت گم نمی‌شود — تیکت بزن با ذکر مبلغ و زمان تا اپراتور دستی شارژش کند.")
    return "\n".join(lines)


def live_tickets(user):
    try:
        rows = qall('SELECT subject,status,updatedAt FROM "Ticket" WHERE userId=? '
                    'ORDER BY updatedAt DESC LIMIT 5', (user["id"],))
    except Exception:
        rows = []
    if not rows:
        return ("هیچ تیکتی نداری.\n"
                "برای گفت‌وگو با اپراتور انسانی: همین صفحه ← تب «تیکت‌های من» ← «تیکت جدید».")
    names = {"OPEN": "در انتظار پاسخ", "ANSWERED": "پاسخ داده شده", "CLOSED": "بسته شده"}
    lines = ["تیکت‌های تو:"]
    for r in rows:
        lines.append("• «{}» — {}".format(r["subject"], names.get(r["status"], r["status"])))
    lines.append("پاسخ‌های اپراتور در تب «تیکت‌های من» نمایش داده می‌شود.")
    return "\n".join(lines)


def parse_amount(mnorm):
    """'50 هزار', '200هزار تومن', '1.5 میلیون', '250000' -> toman int or None"""
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(میلیون|ملیون|هزار|کیلو|تومان|تومن)?", mnorm)
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", ""))
    except Exception:
        return None
    unit = m.group(2) or ""
    if "میلیون" in unit or "ملیون" in unit:
        v *= 1_000_000
    elif "هزار" in unit or "کیلو" in unit:
        v *= 1_000
    v = int(v)
    return v if 1000 <= v <= 100_000_000 else None


def live_plan_for_amount(amount):
    try:
        rows = qall('SELECT name,quotaGb,days,priceToman FROM "Plan" '
                    'WHERE active=1 AND priceToman<=? ORDER BY priceToman DESC LIMIT 3',
                    (amount,))
        mn = q1('SELECT MIN(priceToman) m FROM "Plan" WHERE active=1')["m"]
    except Exception:
        return None
    lines = []
    if rows:
        lines.append("با {} تومان این پلن‌ها را می‌توانی بخری:".format(fmt_money(amount)))
        for r in rows:
            d = []
            if r["quotaGb"]:
                d.append("{} گیگ".format(r["quotaGb"]))
            if r["days"]:
                d.append("{} روزه".format(r["days"]))
            lines.append("• {} ({}) — {} تومان".format(r["name"], "، ".join(d), fmt_money(r["priceToman"])))
        lines.append("خرید: پیشخوان ← پلن‌ها ← خرید از کیف پول.")
    elif mn:
        lines.append("{} تومان کمتر از ارزان‌ترین پلن ماست ({} تومان).\n"
                     "برای دیدن همهٔ پلن‌ها بنویس «قیمت‌ها».".format(fmt_money(amount), fmt_money(mn)))
    else:
        return None
    return "\n".join(lines)


# KB entry: id, cat, q (question variants), tags, a (answer), live
KB = [
    {"id": "greet", "cat": "OTHER", "q": ["سلام", "درود", "وقت بخیر", "سلام خوبی", "هستی", "خوبی"],
     "tags": [], "live": None,
     "a": "سلام! 👋 من دستیار هوشمند موج‌بانم.\n\nمی‌تونم کمکت کنم درباره:\n• خرید اشتراک و پلن‌ها\n• شارژ کیف پول و کارت‌به‌کارت\n• اتصال و رفع مشکلات سرویس\n• برگشت وجه\n\nسوالت رو بنویس، یا یکی از دکمه‌های پیشنهادی رو بزن."},
    {"id": "what", "cat": "OTHER", "live": None,
     "q": ["موج بان چیست", "این سایت چیه", "سرویس شما چیه", "معرفی", "موج‌بان چیست"],
     "tags": ["موج بان", "سرویس", "سایت", "چیست"],
     "a": "موج‌بان یک سرویس خرید آنلاین اشتراک اتصال امن و پرسرعت اینترنت بین‌الملل است؛ با پلن‌های حجمی بدون محدودیت زمانی و سرورهای اختصاصی گیم و ترید. خرید، تمدید و مدیریت اشتراک کامل داخل پنل کاربری انجام می‌شود."},
    {"id": "buy", "cat": "SUBSCRIPTION", "live": None,
     "q": ["چطور اشتراک بخرم", "روش خرید", "خرید اشتراک", "میخوام بخرم", "سفارش اشتراک"],
     "tags": ["خرید", "اشتراک", "پلن", "سفارش"],
     "a": "خرید در ۳ قدم:\n۱) کیف پولت را شارژ کن (کارت‌به‌کارت خودکار، درگاه یا تتر)\n۲) از پیشخوان، پلن موردنظر را انتخاب و خرید کن\n۳) لینک اشتراک بلافاصله ساخته می‌شود — آن را در اپلیکیشنت اضافه کن"},
    {"id": "plans", "cat": "SUBSCRIPTION", "live": "plans",
     "q": ["پلن ها چی هستن", "قیمت ها", "لیست پلن", "تعرفه", "پلن و قیمت", "چند پلن دارید", "هزینه اشتراک", "قیمت اشتراک", "قیمت‌ها"],
     "tags": ["پلن", "قیمت", "تعرفه", "گیگ", "تومان", "پلن ها"],
     "a": ""},
    {"id": "trial", "cat": "SUBSCRIPTION", "live": None,
     "q": ["تست رایگان", "اکانت تست", "دمو", "قبل از خرید امتحان", "تست ۲۰۰ مگ"],
     "tags": ["تست", "رایگان", "تریل", "دمو", "۲۰۰ مگ"],
     "a": "بله! می‌توانی قبل از خرید، سرویس را با تست رایگان ۲۰۰ مگابایتیِ ۲۴ ساعته امتحان کنی تا از کیفیت و سرعتش مطمئن شوی. دکمه «🧪 تست رایگان ۲۰۰ مگ» در پیشخوان پنل است."},
    {"id": "vip", "cat": "SUBSCRIPTION", "live": None,
     "q": ["پلن اختصاصی", "سرور اختصاصی", "گیم و ترید", "پلن vip", "وای پی اشتراک اختصاصی"],
     "tags": ["اختصاصی", "گیم", "ترید", "وی آی پی", "reality"],
     "a": "پلن اختصاصی گیم و ترید یعنی اینباند مخصوص خودت با پورت و کلید Reality یکتا:\n• خروجی ترکیه — مناسب گیم\n• خروجی فرانسه — مناسب ترید\n• حجم نامحدود ۳۰ روزه\n• ۳ یا ۵ کاربر هم‌زمان (دو نسخه پلن)\nقیمت‌ها در بخش پلن‌های سایت هست."},
    {"id": "devices", "cat": "SUBSCRIPTION", "live": None,
     "q": ["چند دستگاه", "همزمان چند نفر", "چند گوشی", "روی چند گوشی", "دستگاه همزمان"],
     "tags": ["دستگاه", "همزمان", "کاربر", "گوشی", "نفر"],
     "a": "پلن‌های حجمی روی همه دستگاه‌ها کار می‌کنند و ۲ دستگاه هم‌زمان را پشتیبانی می‌کنند. پلن‌های اختصاصی گیم و ترید بسته به پلن، ۳ یا ۵ کاربر هم‌زمان دارند."},
    {"id": "mywallet", "cat": "PAYMENT", "live": "wallet",
     "q": ["موجودی من چقدره", "بالموجودی چقدر", "اعتبار من", "کیف پول من چقدر", "چقدر پول دارم", "چند تومان دارم"],
     "tags": ["موجودی", "اعتبار", "بالموجودی", "کیف پول من"],
     "a": ""},
    {"id": "topup", "cat": "PAYMENT", "live": None,
     "q": ["چطور کیف پول شارژ کنم", "شارژ حساب", "افزایش موجودی", "شارژ کردن", "واریز به کیف پول"],
     "tags": ["شارژ", "کیف پول", "واریز"],
     "a": "شارژ کیف پول ۳ روش دارد:\n۱) کارت‌به‌کارت خودکار — سریع‌ترین روش، معمولاً زیر ۲ دقیقه\n۲) درگاه بانکی آنلاین\n۳) رمزارز (تتر)\n\nمسیر: پیشخوان ← کیف پول ← افزایش موجودی.\nنکته مهم: همه مبالغ سایت «تومان» است."},
    {"id": "c2c", "cat": "PAYMENT", "live": None,
     "q": ["کارت به کارت", "کارت به کارت چطور", "واریز کارت به کارت", "مراحل کارت به کارت", "انتقال کارت"],
     "tags": ["کارت به کارت", "کارت", "واریز", "پیامک", "مبلغ یکتا"],
     "a": "شارژ با کارت‌به‌کارت فقط ۴ قدم دارد:\n۱) مبلغ موردنظر (تومان) را وارد کن\n۲) ۴ رقم آخر کارت «خودت» را وارد کن\n۳) دکمه «🎯 دریافت مبلغ یکتا» را بزن — عددی کمی متفاوت نشان می‌دهد\n۴) دقیقاً همان مبلغ یکتا را کارت‌به‌کارت کن — تمام!\n\nبعدش هیچ دکمه‌ای لازم نیست: پیامک بانک که برسد، واریزی خودکار تطبیق داده می‌شود و کیف پولت معمولاً زیر ۲ دقیقه شارژ می‌شود ✅\nمهم: دقیقاً مبلغ یکتا — نه یک ریال کمتر، نه بیشتر."},
    {"id": "uniqamt", "cat": "PAYMENT", "live": None,
     "q": ["مبلغ یکتا چیست", "چرا مبلغ یکتا", "مبلغ یکتا چیه", "عدد یکتا", "مبلغ منحصر"],
     "tags": ["مبلغ یکتا", "یکتا", "تشخیص واریز", "ریال", "تومان"],
     "a": "مبلغ یکتا یعنی به مبلغ انتخابی‌ات چند ریال جزء اضافه می‌شود تا واریزی «فقط مال تو» قابل تشخیص باشد و اعتبار به‌صورت خودکار و دقیق به کیف پولت اضافه شود.\n\nهمیشه دقیقاً همان عددی را واریز کن که سایت نشان می‌دهد — حتی یک ریال اختلاف باعث عدم تطبیق خودکار می‌شود.\n\nو یادت باشد: پیامک بانک به «ریال» است ولی سایت به «تومان» کار می‌کند؛ سایت خودش درست حساب می‌کند، فقط مبلغ یکتا را دقیق واریز کن."},
    {"id": "c2ctime", "cat": "PAYMENT", "live": None,
     "q": ["شارژ کی تایید میشه", "اعتبار کی میره", "واریز کردم نیومد", "تایید شارژ چقدر", "چند دقیقه طول میکشد"],
     "tags": ["تایید", "زمان", "دقیقه", "نیومد", "اعتبار"],
     "a": "کارت‌به‌کارت «خودکار» است: به‌محض رسیدن پیامک بانک، واریزی با مبلغ یکتا تطبیق داده می‌شود و معمولاً زیر ۲ دقیقه کیف پولت شارژ می‌شود.\n\nاگر بیش از ۱۰ دقیقه شد و اعتبار اضافه نشد، اول بنویس «آخرین واریزم» تا وضعیت دقیقش را بگویم؛ اگر مشکل بود تیکت بزن."},
    {"id": "tomanrial", "cat": "PAYMENT", "live": None,
     "q": ["تومان یا ریال", "واحد پول", "ریال چرا", "ده برابر", "صفر اضافه", "پیامک بانک ریال"],
     "tags": ["تومان", "ریال", "واحد", "ده برابر", "صفر"],
     "a": "همهٔ مبالغ سایت «تومان» است و پیامک بانک به «ریال».\n\nمثال: ۵۰٬۰۰۰ تومان در پیامک بانک = ۵۰۰٬۰۰۰ ریال (یک صفر بیشتر).\n\nنکته خوب: وقتی مبلغ یکتا را واریز کنی، سایت خودش ریال/تومان را درست تشخیص می‌دهد و نیازی به تبدیل نیست — فقط دقیقاً همان مبلغ یکتا را واریز کن."},
    {"id": "cardinfo", "cat": "PAYMENT", "live": "card",
     "q": ["شماره کارت", "کارت مقصد", "به چه کارتی واریز کنم", "کارت شما", "حساب شما"],
     "tags": ["شماره کارت", "کارت مقصد", "واریز کنم", "حساب"],
     "a": ""},
    {"id": "lasttx", "cat": "PAYMENT", "live": "lasttx",
     "q": ["آخرین واریزم", "واریزم کجا رفت", "پولم کسر شد", "واریزی من", "اعلام اشتباه", "مبلغ اشتباه اعلام", "واریز کردم اعتبار نیومد", "پولم گم شد"],
     "tags": ["واریز", "کسر", "گم", "نیومد", "اشتباه", "اعلام"],
     "a": ""},
    {"id": "gateway", "cat": "PAYMENT", "live": None,
     "q": ["درگاه پرداخت", "پرداخت انلاین", "زرین پال", "پرداخت با درگاه"],
     "tags": ["درگاه", "پرداخت آنلاین", "زرین"],
     "a": "درگاه بانکی آنلاین فعال است: پیشخوان ← کیف پول ← افزایش موجودی ← «درگاه واسطه». بلافاصله بعد از پرداخت موفق، اعتبار اضافه می‌شود.\n\nنکته: درگاه فقط از IP ایران باز می‌شود؛ موقع پرداخت VPN را خاموش کن.\nاگر از درگاه پرداخت کردی و پول کم شد ولی اعتبار نیامد، حتماً تیکت بزن."},
    {"id": "crypto", "cat": "PAYMENT", "live": None,
     "q": ["پرداخت با تتر", "رمزارز", "ارز دیجیتال", "usdt", "کریپتو"],
     "tags": ["تتر", "رمزارز", "ارز دیجیتال", "usdt", "کریپتو"],
     "a": "امکان شارژ کیف پول با رمزارز (تتر USDT شبکه TRC20) هم هست: پیشخوان ← کیف پول ← تتر. بعد از ثبت TXID و تأیید شبکه، اعتبار اضافه می‌شود."},
    {"id": "sublink", "cat": "SUBSCRIPTION", "live": "configs",
     "q": ["لینک اشتراک کجاست", "ساب کجاست", "لینک سابسکریپشن", "ایمیترا کانفیگ کجاست", "کانفیگ کجا", "کانفیگ ها کجاست", "کانفیگام کو", "کانفیگ های من", "کانفیگ های فعال", "کانفیگ پیدا نمیکنم", "کانفیگم گم شد"],
     "tags": ["لینک", "اشتراک", "ساب", "کانفیگ", "کپی", "کانفیگ های فعال"],
     "a": ""},
    {"id": "connect", "cat": "CONNECTION", "live": None,
     "q": ["چطور وصل شوم", "اتصال", "اپلیکیشن", "برنامه", "نصب", "v2ray", "hiddify", "v2box", "وایرگارد"],
     "tags": ["اتصال", "اپلیکیشن", "نصب", "v2rayng", "hiddify", "v2box", "streisand", "ویندوز", "اندروید", "آیفون"],
     "a": "لینک اشتراک را از پیشخوان (کانفیگ‌های فعال ← «کپی لینک») بردار و در اپلیکیشن اضافه کن:\n• اندروید: v2rayNG یا Hiddify\n• آیفون: V2Box یا Streisand\n• ویندوز: v2rayN یا Hiddify\n\nدر برنامه: Subscription ← افزودن (+) ← Paste لینک ← Update.\n\nراهنمای کامل گام‌به‌گام در صفحه «راهنمای اتصال» سایت هست: " + GUIDE_URL},
    {"id": "renew", "cat": "SUBSCRIPTION", "live": None,
     "q": ["تمدید اشتراک", "تمدید کردن", "تمدید", "لینک عوض میشه", "همیشه سبز"],
     "tags": ["تمدید", "لینک", "آپدیت"],
     "a": "لینک اشتراک تو «همیشه‌سبز» است و با تمدید عوض نمی‌شود:\n۱) کیف پول را شارژ کن\n۲) از پیشخوان، کنار اشتراک «⚡ تمدید» را بزن\n۳) در اپلیکیشن Update Subscription بزن تا پلن جدید اعمال شود\nلازم نیست لینک جدید بگیری."},
    {"id": "myquota", "cat": "SUBSCRIPTION", "live": "subs",
     "q": ["مصرف من", "حجم باقی مانده", "چقدر مصرف کردم", "اعتبار حجم", "اشتراک من", "وضعیت اشتراک", "انقضای من", "چقدر گیگ مونده"],
     "tags": ["مصرف", "حجم", "باقیمانده", "اشتراک من", "انقضا"],
     "a": ""},
    {"id": "speed", "cat": "CONNECTION", "live": None,
     "q": ["سرعت کم", "کنده", "قطع قطع", "لگ", "پینگ بالا", "کند است", "پایین"],
     "tags": ["سرعت", "کند", "لگ", "پینگ", "قطعی"],
     "a": "اگر سرعت کم یا قطعی داری:\n۱) در اپ، Update Subscription بزن\n۲) سرور/کانفیگ دیگری از لیست اپ را امتحان کن\n۳) اینترنت اپراتور را عوض کن (خونه/موبایل)\n۴) اپ را ببند و دوباره باز کن\n\nاگر درست نشد، همین‌جا تیکت بزن و بنویس: اپ، دستگاه، اپراتور اینترنت و ساعت مشکل."},
    {"id": "notwork", "cat": "CONNECTION", "live": None,
     "q": ["وصل نمیشه", "کانکت نمیشه", "خطا میده", "کار نمیکنه", "اتصال برقرار نیست"],
     "tags": ["وصل نمیشود", "خطا", "کار نمیکند", "قطع"],
     "a": "چک‌لیست وصل نشدن:\n۱) اشتراک منقضی یا حجم تمام نشده؟ (پیشخوان ← کانفیگ‌های فعال)\n۲) در اپ Update Subscription بزن\n۳) کانفیگ دیگری را تست کن\n۴) ساعت دستگاه درست باشد\n۵) فیلترشکن دیگری خاموش باشد\n\nاگر باز هم وصل نشد تیکت بزن — وضعیت اشتراکت را هم ذکر کن."},
    {"id": "refund", "cat": "REFUND", "live": None,
     "q": ["برگشت وجه", "پس دادن پول", "برگشت پول", "پشیمان شدم", "لغو خرید", "استرداد"],
     "tags": ["برگشت وجه", "برگشت پول", "پشیمان", "استرداد", "کسر"],
     "a": "برای برگشت وجه:\n۱) از پنل کاربری: بخش «برگشت وجه» فرم را پر کن\n۲) مهم: شماره کارتی را وارد کن که «همان کارت» انتقال پول بوده — سایت ۴ رقم آخر کارت را به‌صورت خودکار با واریزی تطبیق می‌دهد\n۳) در صورت تأیید پشتیبانی، مبلغ به همان کارت برمی‌گردد\n\nزمان بررسی بستگی به اپراتور دارد و نتیجه در پنل اعلام می‌شود."},
    {"id": "forgot", "cat": "ACCOUNT", "live": None,
     "q": ["رمز را فراموش کردم", "فراموشی رمز", "پسورد یادم نیست", "ریست پسورد", "بازیابی رمز"],
     "tags": ["فراموشی", "رمز", "پسورد", "ریست", "بازیابی"],
     "a": "اگر رمزت را فراموش کردی، از صفحه ورود گزینه بازیابی/ریست رمز را استفاده کن یا همین‌جا تیکت بزن (با همان حساب، اگر لاگین هستی) تا پشتیبانی رمز را بازنشانی کند."},
    {"id": "banned", "cat": "ACCOUNT", "live": None,
     "q": ["حسابم بسته شده", "بن شدم", "مسدود", "دسترسی ندارم", "حسابم قفل شد"],
     "tags": ["بن", "مسدود", "قفل", "بسته"],
     "a": "اگر حساب محدود شده باشد، پیام مناسب موقع ورود نشان داده می‌شود. برای بررسی، از صفحه ورود تیکت بزن یا اگر حساب دیگری داری از آنجا به پشتیبانی اطلاع بده. معمولاً دلیل آن نقض قوانین استفاده هم‌زمان بیش از حد مجاز است."},
    {"id": "buywallet", "cat": "PAYMENT", "live": None,
     "q": ["خرید با موجودی", "از کیف پول کم میشه", "پرداخت با اعتبار", "خرید با اعتبار"],
     "tags": ["خرید", "کیف پول", "کسر", "اعتبار"],
     "a": "بله؛ خرید اشتراک مستقیم از موجودی کیف پول انجام می‌شود. کافی است کیف پولت به قیمت پلن برسد — بعد از خرید، مبلغ از کیف پول کسر و لینک اشتراک فوراً ساخته می‌شود."},
    {"id": "multisub", "cat": "SUBSCRIPTION", "live": None,
     "q": ["چند اشتراک", "دو اشتراک", "اشتراک دوم", "چند تا کانفیگ"],
     "tags": ["چند اشتراک", "دوم", "دو تا"],
     "a": "بله، می‌توانی چند اشتراک جدا داشته باشی (مثلاً یکی برای گوشی و یکی برای لپ‌تاپ). هر اشتراک لینک و حجم و انقضای خودش را دارد. برای هر کدام، پلن مربوطه را جدا بخر."},
    {"id": "cancelsub", "cat": "SUBSCRIPTION", "live": None,
     "q": ["لغو اشتراک", "حذف اشتراک", "کنسل کردن"],
     "tags": ["لغو", "حذف", "کنسل", "اشتراک"],
     "a": "حجم استفاده‌شده قابل برگشت نیست، ولی اگر اشتراک را استفاده نکرده باشی و مشکل واقعی داشته باشی، می‌توانی از بخش «برگشت وجه» درخواست بدهی تا پشتیبانی بررسی کند."},
    {"id": "tickethow", "cat": "OTHER", "live": "tickets",
     "q": ["چطور تیکت بزنم", "پیام به پشتیبانی", "جواب تیکت کی میاد", "پیگیری تیکت", "وضعیت تیکت", "تیکت های من"],
     "tags": ["تیکت", "پشتیبانی", "پیگیری", "پاسخ"],
     "a": ""},
    {"id": "human", "cat": "OTHER", "live": None,
     "q": ["اپراتور", "انسانی", "با ادمین حرف بزنم", "مدیر", "پشتیبانی انسانی", "با آدم صحبت کنم", "پاسخ گوی انسانی"],
     "tags": ["اپراتور", "انسانی", "ادمین", "مدیر", "تماس"],
     "a": "حتماً! من خودم را به پشتیبانی انسانی وصل می‌کنم.\n\nروی «تیکت به پشتیبانی انسانی» بزن؛ موضوع و گفتگوی ما به‌صورت خودکار برای اپراتور ارسال می‌شود و پاسخ در تب «تیکت‌های من» می‌آید. 🎫",
     "escalate": True},
    {"id": "thanks", "cat": "OTHER", "live": None,
     "q": ["ممنون", "مرسی", "مچکریم", "عالی بود", "دمت گرم", "بای", "خداحافظ", "حل شد", "درست شد"],
     "tags": ["ممنون", "مرسی", "خداحافظ", "حل شد"],
     "a": "خواهش می‌کنم! 🌹\nاگر چیز دیگری لازم داشتی همین‌جام. سرویس خوبی داشته باشی!"},
    {"id": "locations", "cat": "CONNECTION", "live": None,
     "q": ["سرورها کجاست", "لوکیشن", "کشور ها", "خروجی کدام کشور", "ای پی کجا"],
     "tags": ["سرور", "لوکیشن", "کشور", "ترکیه", "فرانسه"],
     "a": "سرورهای موج‌بان:\n• خروجی ترکیه — بهینه برای گیم (پینگ پایین)\n• خروجی فرانسه — بهینه برای ترید و بورس\n• سرورهای عمومی برای استفاده روزمره\nپلن اختصاصی، اینباند مخصوص خودت با کلید Reality یکتا می‌دهد."},
    {"id": "receipt", "cat": "PAYMENT", "live": None,
     "q": ["فاکتور", "رسید", "سند پرداخت", "گزارش تراکنش", "تراکنش های من"],
     "tags": ["فاکتور", "رسید", "تراکنش", "گزارش"],
     "a": "تاریخچه کامل تراکنش‌ها (شارژ، خرید، برگشت) در پنل کاربری ← «کیف پول» ← گردش کیف پول هست و می‌توانی از آن گزارش/اسکرین‌شات بگیری."},
    {"id": "phonechange", "cat": "ACCOUNT", "live": None,
     "q": ["تغییر شماره", "تغییر تلگرام", "ویرایش پروفایل", "تغییر اطلاعات"],
     "tags": ["تغییر", "شماره", "تلگرام", "پروفایل", "اطلاعات"],
     "a": "ویرایش اطلاعات پروفایل (نام، ایمیل، آیدی تلگرام) و تغییر رمز از بخش «⚙️ تنظیمات» در پنل کاربری انجام می‌شود. اگر مورد خاصی قابل ویرایش نبود، تیکت بزن تا پشتیبانی انجام دهد."},
    {"id": "hours", "cat": "OTHER", "live": None,
     "q": ["چند ساعت آنلاین", "پشتیبانی کی هست", "ساعت کاری", "شب ها جواب میدید"],
     "tags": ["ساعت", "آنلاین", "کاری", "شب"],
     "a": "دستیار هوشمند ۲۴ ساعته پاسخ می‌دهد (همین من!). اپراتور انسانی هم تیکت‌ها را هر چند ساعت یک‌بار بررسی می‌کند؛ تیکت‌های فوری در اولویت هستند."},
]

ESCALATE_WORDS = {"اپراتور", "انسانی", "ادمین", "مدیر", "تماس", "تلفن",
                  "پشتیبانی انسانی", "آدم", "نماینده", "اپروی"}
BYE_WORDS = {"خداحافظ", "بای", "بای بای", "خدانگهدار", "فعلا"}
YES_WORDS = {"بله", "اره", "آره", "باشه", "اوکی", "اوکیه", "حله", "چشم", "البته"}
NO_WORDS = {"نه", "نخیر", "حل نشد", "درست نشد", "نشد", "باز هم", "همچنان", "هنوز"}

GREET_VARIANTS = [
    "سلام{name}! 👋 چه کمکی از دستم برمی‌آید؟\nمی‌توانم دربارهٔ خرید اشتراک، شارژ کیف پول و کارت‌به‌کارت، اتصال و کانفیگ‌ها، یا برگشت وجه راهنمایی‌ات کنم.",
    "سلام{name}! خوش آمدی 🌊\nهر سؤالی دربارهٔ پلن‌ها، شارژ کیف پول، کانفیگ‌های فعال یا مشکلات اتصال داری همین‌جا بپرس — اطلاعات حسابت را هم زنده می‌بینم.",
    "سلام{name}! 🤝\nمن دستیار موج‌بانم؛ از قیمت پلن‌ها تا وضعیت آخرین واریزت را همین‌جا می‌توانم زنده بگویم. بپرس!",
]


def _his(history, who, back=6):
    out = []
    for h in (history or [])[-back:]:
        if isinstance(h, dict) and h.get("r") == who:
            out.append(norm(str(h.get("t", ""))))
    return out


def kb_score(entry, user_toks, user_norm):
    vocab = set()
    score = 0.0
    for tag in entry.get("tags", []):
        tn = norm(tag)
        vocab |= set(tn.split())
        if tn and tn in user_norm:
            score += 2.4
        else:
            tt = set(tn.split())
            score += 0.9 * len(tt & set(user_toks))
    for qv in entry.get("q", []):
        qn = norm(qv)
        vocab |= {w for w in qn.split() if w not in STOP}
        qt = [w for w in qn.split() if w not in STOP]
        if not qt:
            continue
        qs = set(_stem(w) for w in qt)
        inter = len(qs & set(user_toks))
        if inter:
            score += 1.35 * inter / max(1, len(qs))
    # fuzzy typo tolerance
    for t in set(user_toks):
        if len(t) >= 4 and _fuzzy_hit(t, vocab):
            score += 0.75
    return score


def _last_topic(history):
    """Return (topic_text, category_guess) from recent assistant messages."""
    for h in reversed(history or []):
        if isinstance(h, dict) and h.get("r") == "a":
            return str(h.get("t", ""))
    return ""


def _intent_rule(mnorm):
    """High-precision intents checked before fuzzy KB scoring."""
    if "کیف پول" in mnorm and any(w in mnorm for w in ("چقدر", "موجودی", "اعتبار", "چند تومان", "چند تومن")):
        return "mywallet"
    if mnorm.startswith("موجودی") or mnorm.startswith("اعتبار"):
        return "mywallet"
    if "شماره کارت" in mnorm or "کارت مقصد" in mnorm or "به چه کارتی" in mnorm or "به کدوم کارت" in mnorm:
        return "cardinfo"
    if "کانفیگ" in mnorm and any(w in mnorm for w in ("کجا", "کو", "پیدا", "گم", "فعال", "لینک")):
        return "sublink"
    if "ساب" in mnorm and any(w in mnorm for w in ("کجا", "کو", "لینک")):
        return "sublink"
    if ("اشتراک" in mnorm or "اشتراکام" in mnorm) and any(w in mnorm for w in ("چه خبر", "وضعیت", "چقدر", "مونده", "باقیمانده", "باقی")):
        return "myquota"
    if ("اشتراکام" in mnorm or "اشتراک های من" in mnorm) and any(w in mnorm for w in ("کجا", "کو", "لینک")):
        return "sublink"
    if "واریز" in mnorm and any(w in mnorm for w in ("نیومد", "نشد", "کجا", "وضعیت", "کسر", "گم", "اشتباه", "چرا", "اعلام")):
        return "lasttx"
    if "واریزم" in mnorm or "واریزی من" in mnorm or "آخرین تراکنش" in mnorm:
        return "lasttx"
    if "اعتبار" in mnorm and any(w in mnorm for w in ("نیومد", "نشد", "نرسید")):
        return "lasttx"
    if "پول" in mnorm and any(w in mnorm for w in ("گم", "کسر", "برنگشت", "نیومد", "نشد")):
        return "lasttx"
    if "تایید" in mnorm and any(w in mnorm for w in ("کی", "زمان", "دقیقه", "طول")):
        return "c2ctime"
    if "قیمت" in mnorm or "تعرفه" in mnorm or "پلن ها" in mnorm or "لیست پلن" in mnorm:
        return "plans"
    if "تست" in mnorm and any(w in mnorm for w in ("رایگان", "۲۰۰", "200", "مگ")):
        return "trial"
    if "تمدید" in mnorm:
        return "renew"
    if "برگشت" in mnorm and ("پول" in mnorm or "وجه" in mnorm):
        return "refund"
    if "سرعت" in mnorm or "لگ" in mnorm or "پینگ" in mnorm or "قطع قطع" in mnorm:
        return "speed"
    if "وصل نمی" in mnorm or "کانکت نمی" in mnorm or "اتصال برقرار نیست" in mnorm:
        return "notwork"
    if "تتر" in mnorm or "usdt" in mnorm or "رمزارز" in mnorm or "کریپتو" in mnorm:
        return "crypto"
    if "درگاه" in mnorm or "زرین" in mnorm:
        return "gateway"
    if "تیکت" in mnorm and any(w in mnorm for w in ("وضعیت", "پیگیری", "جواب", "کجا")):
        return "tickethow"
    return None


def assistant_reply(user, message, history):
    """Returns dict: mode=answer|suggest|escalate|greet, text, suggestions"""
    mnorm = norm(message)
    mtoks = toks(message)
    uname = user.get("fullName") or user["username"]

    # ---- pure greetings
    if not mtoks or mnorm in {"سلام", "درود", "سلام سلام", "سلام خوبی", "hi", "hello", "سلم", "درود"}:
        import random as _rnd
        g = _rnd.choice(GREET_VARIANTS).replace("{name}", " " + uname)
        return {"mode": "greet", "text": g, "confidence": 1.0}

    # ---- goodbyes
    if mnorm in BYE_WORDS or (len(mtoks) == 1 and mtoks[0] in BYE_WORDS):
        return {"mode": "greet", "text": "خداحافظ{}! 🌹 هر وقت سوالی داشتی همین‌جام.".format(" " + uname),
                "confidence": 1.0}

    # ---- explicit escalation
    if any(w in mnorm for w in ESCALATE_WORDS) or mnorm in {"تیکت", "پشتیبانی"}:
        e = next(x for x in KB if x["id"] == "human")
        return {"mode": "escalate", "text": e["a"], "confidence": 1.0}

    # ---- contextual yes/no follow-ups
    last_a = _last_topic(history)
    if mtoks and all(t in YES_WORDS | NO_WORDS for t in mtoks) and mnorm:
        if any(t in YES_WORDS for t in mtoks):
            if "حل شد" in last_a or "مشکلت حل شد" in last_a or "خوشحالم" in last_a:
                return {"mode": "greet", "text": "خوشحالم که حل شد! 🌹 اگر باز هم سوالی داشتی همین‌جام.",
                        "confidence": 1.0}
            e = next(x for x in KB if x["id"] == "human")
            return {"mode": "escalate", "text": "باشه، پس مستقیم تو را به اپراتور می‌رسانم.\n\n" + e["a"],
                    "confidence": 1.0}
        # user said no -> gently escalate
        return {"mode": "escalate",
                "text": "باشه، پس دستم به تنهایی کافی نیست — بگذار اپراتور بررسی کند.\n\nروی «تیکت به پشتیبانی انسانی» بزن؛ خلاصهٔ همین گفتگو خودکار به تیکت پیوست می‌شود. 🎫",
                "confidence": 1.0}

    # ---- "حل نشد" style follow-up to a previous answer -> escalate
    if any(t in NO_WORDS for t in mtoks) and len(mtoks) <= 4 and last_a:
        return {"mode": "escalate",
                "text": "متأسفم که جوابم کافی نبود 🙏\nبیا اپراتور انسانی بررسی کند: روی «تیکت به پشتیبانی انسانی» بزن — گفتگوی ما خودکار پیوست می‌شود.",
                "confidence": 1.0}

    # ---- amount-based plan suggestion
    amt = parse_amount(mnorm)
    if amt and any(t in {"شارژ", "بخرم", "پلن", "اشتراک", "گیگ", "تومان", "تومن"} for t in mtoks):
        sug = live_plan_for_amount(amt)
        if sug:
            return {"mode": "answer", "text": sug, "confidence": 0.9,
                    "topic": "plans", "category": "SUBSCRIPTION"}

    scored = []
    for e in KB:
        s = kb_score(e, mtoks, mnorm)
        if s > 0:
            scored.append((s, e))
    scored.sort(key=lambda x: -x[0])

    def _emit(e, s, soft=False):
        if e.get("live") == "plans":
            text = live_plans()
        elif e.get("live") == "wallet":
            text = live_wallet(user)
        elif e.get("live") == "subs":
            text = live_subs(user)
        elif e.get("live") == "lasttx":
            text = live_last_tx(user)
        elif e.get("live") == "tickets":
            text = live_tickets(user)
        elif e.get("live") == "card":
            text = live_card()
        elif e.get("live") == "configs":
            text = live_configs(user)
        else:
            text = e["a"]
        if e.get("escalate"):
            return {"mode": "escalate", "text": text, "confidence": 1.0}
        res = {"mode": "answer", "text": text, "confidence": min(1.0, s / 5.0),
               "topic": e["id"], "category": e["cat"]}
        if soft:
            sugg = [x[1]["q"][0] for x in scored[1:4] if x[1].get("q")]
            res["suggestions"] = sugg
            res["text"] = text + "\n\nاگر منظورت چیز دیگری بود، دقیق‌تر بنویس."
        return res

    # ---- high-precision intent rules first
    rid = _intent_rule(mnorm)
    if rid:
        e = next(x for x in KB if x["id"] == rid)
        return _emit(e, 4.5)

    if scored and scored[0][0] >= 3.2:
        return _emit(scored[0][1], scored[0][0])

    if scored and scored[0][0] >= 1.6:
        return _emit(scored[0][1], scored[0][0], soft=True)

    # ---- repeated unknown? -> proactive escalation
    recent_ai = _his(history, "a", back=4)
    unknown_before = sum(1 for a in recent_ai if "مطمئن نشدم" in a)
    if unknown_before >= 1:
        return {"mode": "escalate",
                "text": "انگار جواب‌های من کمکت نمی‌کند 🙏\nمستقیم به اپراتور وصلت کنم: روی «تیکت به پشتیبانی انسانی» بزن تا بررسی تخصصی انجام شود — گفتگوی ما به‌صورت خودکار به تیکت پیوست می‌شود. 🎫",
                "confidence": 0.0}

    # ---- low confidence -> suggestions
    sugg = [x[1]["q"][0] for x in scored[:3] if x[1].get("q")]
    return {"mode": "suggest", "confidence": 0.0,
            "text": "دقیق مطمئن نشدم منظورت چیست 🤔\nیکی از سوال‌های پرتکرار زیر را انتخاب کن یا سوالت را کامل‌تر بنویس.",
            "suggestions": sugg or ["چطور کیف پول شارژ کنم؟", "پلن‌ها و قیمت‌ها؟",
                                    "کانفیگ‌های فعال کجاست؟", "تمدید اشتراک چطوره؟",
                                    "آخرین واریزم چه وضعیتی دارد؟"]}


# ------------------------------------------------------------- handlers ----
def h_me(user):
    return {"id": user["id"], "username": user["username"],
            "fullName": user["fullName"], "role": user["role"],
            "walletToman": user["walletToman"]}


def ticket_row(r, with_user=False):
    d = {"id": r["id"], "subject": r["subject"], "category": r["category"],
         "priority": r["priority"], "status": r["status"],
         "createdAt": iso(r["createdAt"]), "updatedAt": iso(r["updatedAt"]),
         "unreadForAdmin": r["unreadForAdmin"], "unreadForUser": r["unreadForUser"]}
    if "username" in r.keys():
        d["username"] = r["username"]
        d["fullName"] = r["fullName"]
        d["telegram"] = r["telegram"]
    return d


def msg_row(r):
    return {"id": r["id"], "sender": r["sender"], "body": r["body"],
            "createdAt": iso(r["createdAt"])}


def list_tickets(user, scope, status, search):
    if user["role"] == "ADMIN" and scope == "all":
        sql = ('SELECT t.*, u.username, u.fullName, u.telegram FROM "Ticket" t '
               'JOIN "User" u ON u.id=t.userId WHERE 1=1')
        args = []
    else:
        sql = ('SELECT t.*, u.username, u.fullName, u.telegram FROM "Ticket" t '
               'JOIN "User" u ON u.id=t.userId WHERE t.userId=?')
        args = [user["id"]]
    if status in STATUSES:
        sql += " AND t.status=?"
        args.append(status)
    if search:
        sql += " AND (t.subject LIKE ? OR u.username LIKE ?)"
        args += ["%" + search + "%", "%" + search + "%"]
    sql += " ORDER BY t.updatedAt DESC LIMIT 200"
    return [ticket_row(r) for r in qall(sql, args)]


def get_ticket_full(user, tid):
    t = q1('SELECT t.*, u.username, u.fullName, u.telegram FROM "Ticket" t '
           'JOIN "User" u ON u.id=t.userId WHERE t.id=?', (tid,))
    if not t:
        return None, "تیکت پیدا نشد", 404
    if user["role"] != "ADMIN" and t["userId"] != user["id"]:
        return None, "دسترسی مجاز نیست", 403
    msgs = [msg_row(r) for r in qall(
        'SELECT * FROM "TicketMessage" WHERE ticketId=? ORDER BY createdAt ASC', (tid,))]
    if user["role"] == "ADMIN" and t["userId"] != user["id"]:
        run('UPDATE "Ticket" SET unreadForAdmin=0 WHERE id=?', (tid,))
    elif t["userId"] == user["id"]:
        run('UPDATE "Ticket" SET unreadForUser=0 WHERE id=?', (tid,))
    u = q1('SELECT username,fullName,telegram,walletToman,createdAt FROM "User" WHERE id=?',
           (t["userId"],))
    return {"ticket": ticket_row(t), "messages": msgs,
            "user": {"username": u["username"], "fullName": u["fullName"],
                     "telegram": u["telegram"], "walletToman": u["walletToman"],
                     "createdAt": iso(u["createdAt"])}}, None, 200


def create_ticket(user, body):
    subject = (body.get("subject") or "").strip()[:120]
    text = (body.get("body") or "").strip()[:4000]
    if not subject or not text:
        return None, "موضوع و متن تیکت الزامی است", 400
    category = body.get("category") if body.get("category") in CATEGORIES else "OTHER"
    priority = body.get("priority") if body.get("priority") in PRIORITIES else "NORMAL"
    tid = new_id("tk")
    run('INSERT INTO "Ticket" (id,userId,subject,category,priority,status,createdAt,updatedAt,'
        'unreadForAdmin,unreadForUser,aiAttempted) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
        (tid, user["id"], subject, category, priority, "OPEN",
         time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
         time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), 1, 0,
         1 if body.get("aiLog") else 0))
    ai_log = body.get("aiLog")
    if isinstance(ai_log, list) and ai_log:
        transcript = []
        for item in ai_log[-12:]:
            if not isinstance(item, dict):
                continue
            who = "کاربر" if item.get("r") == "u" else "دستیار"
            txt = str(item.get("t", ""))[:600]
            if txt.strip():
                transcript.append("{}: {}".format(who, txt.strip()))
        if transcript:
            run('INSERT INTO "TicketMessage" (id,ticketId,sender,body,createdAt) '
                'VALUES (?,?,?,?,?)',
                (new_id("tm"), tid, "AI",
                 "گفتگو با دستیار هوشمند (پیوست خودکار):\n" + "\n".join(transcript)[:3000],
                 time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())))
    run('INSERT INTO "TicketMessage" (id,ticketId,sender,body,createdAt) VALUES (?,?,?,?,?)',
        (new_id("tm"), tid, "USER", text,
         time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())))
    log.info("ticket %s created by %s cat=%s", tid, user["username"], category)
    notify_tg("new_ticket", ticket_id=tid, username=user["username"],
              full_name=user.get("fullName") or "", subject=subject,
              category=category, priority=priority, text=text[:700])
    return {"id": tid, "ok": True}, None, 200


def reply_ticket(user, tid, body):
    t = q1('SELECT * FROM "Ticket" WHERE id=?', (tid,))
    if not t:
        return None, "تیکت پیدا نشد", 404
    is_admin = user["role"] == "ADMIN"
    if not is_admin and t["userId"] != user["id"]:
        return None, "دسترسی مجاز نیست", 403
    text = (body.get("body") or "").strip()[:4000]
    if not text:
        return None, "متن خالی است", 400
    now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    run('INSERT INTO "TicketMessage" (id,ticketId,sender,body,createdAt) VALUES (?,?,?,?,?)',
        (new_id("tm"), tid, "ADMIN" if is_admin else "USER", text, now))
    if is_admin:
        run('UPDATE "Ticket" SET status=?, updatedAt=?, unreadForUser=unreadForUser+1 '
            'WHERE id=?', ("ANSWERED", now, tid))
    else:
        new_status = "OPEN" if t["status"] != "CLOSED" else "OPEN"
        run('UPDATE "Ticket" SET status=?, updatedAt=?, unreadForAdmin=unreadForAdmin+1 '
            'WHERE id=?', (new_status, now, tid))
        notify_tg("user_reply", ticket_id=tid, username=user["username"],
                  full_name=user.get("fullName") or "", subject=t["subject"],
                  text=text[:700])
    return {"ok": True}, None, 200


def set_ticket_status(user, tid, status):
    t = q1('SELECT * FROM "Ticket" WHERE id=?', (tid,))
    if not t:
        return None, "تیکت پیدا نشد", 404
    is_admin = user["role"] == "ADMIN"
    if not is_admin and t["userId"] != user["id"]:
        return None, "دسترسی مجاز نیست", 403
    if status not in ("OPEN", "CLOSED"):
        return None, "وضعیت نامعتبر", 400
    now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    run('UPDATE "Ticket" SET status=?, updatedAt=? WHERE id=?', (status, now, tid))
    if status == "CLOSED":
        who = "اپراتور" if is_admin else "کاربر"
        run('INSERT INTO "TicketMessage" (id,ticketId,sender,body,createdAt) '
            'VALUES (?,?,?,?,?)',
            (new_id("tm"), tid, "SYSTEM", "تیکت توسط {} بسته شد.".format(who), now))
    return {"ok": True, "status": status}, None, 200


def admin_stats():
    counts = {s: 0 for s in STATUSES}
    for r in qall('SELECT status, COUNT(*) c FROM "Ticket" GROUP BY status'):
        counts[r["status"]] = r["c"]
    unread = q1('SELECT COALESCE(SUM(unreadForAdmin),0) u FROM "Ticket"')["u"]
    total = q1('SELECT COUNT(*) c FROM "Ticket"')["c"]
    today = q1('SELECT COUNT(*) c FROM "Ticket" WHERE createdAt>=datetime("now","localtime","-1 day")')["c"]
    return {"counts": counts, "unread": unread, "total": total, "last24h": today}


# ------------------------------------------------------------ HTTP server --
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MojbanSupport/1.0"

    def log_message(self, fmt, *args):
        pass

    def _json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 131072:
            return {}
        try:
            raw = self.rfile.read(n)
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    # ---------------- routing
    def do_GET(self):
        try:
            self.route("GET")
        except Exception as e:
            log.exception("GET error")
            self._json(500, {"error": "خطای داخلی سرور"})

    def do_POST(self):
        try:
            self.route("POST")
        except Exception:
            log.exception("POST error")
            self._json(500, {"error": "خطای داخلی سرور"})

    def route(self, method):
        path = self.path.split("?")[0].rstrip("/") or "/"
        user = get_session_user(self.headers)
        qscope = ("", "", "")
        if "?" in self.path:
            qs = self.path.split("?")[1]
            from urllib.parse import parse_qs
            qq = parse_qs(qs)
            qscope = (qq.get("scope", [""])[0], qq.get("status", [""])[0],
                      qq.get("q", [""])[0])

        if path == "/support/api/health":
            return self._json(200, {"ok": True})

        if not user:
            log.info("401 %s %s (no/invalid session)", method, path)
            return self._json(401, {"error": "برای استفاده از پشتیبانی، ابتدا وارد حساب شوید"})

        if method == "GET" and path == "/support/api/me":
            return self._json(200, h_me(user))

        if method == "GET" and path == "/support/api/tickets":
            scope, status, search = qscope
            return self._json(200, {"tickets": list_tickets(user, scope, status, search)})

        if method == "GET" and path.startswith("/support/api/tickets/"):
            tid = path.rsplit("/", 1)[-1]
            data, err, code = get_ticket_full(user, tid)
            return self._json(code, err and {"error": err} or data)

        if method == "POST" and path == "/support/api/tickets":
            if not rate_ok("tc:" + user["id"], 6, 3600):
                return self._json(429, {"error": "تعداد تیکت‌های جدید زیاد است؛ کمی صبر کن"})
            data, err, code = create_ticket(user, self._body())
            return self._json(code, err and {"error": err} or data)

        if method == "POST" and path.startswith("/support/api/tickets/") and \
                path.endswith("/reply"):
            tid = path.split("/")[-2]
            if not rate_ok("tr:" + user["id"], 40, 3600):
                return self._json(429, {"error": "پیام‌ها زیاد است؛ کمی صبر کن"})
            data, err, code = reply_ticket(user, tid, self._body())
            return self._json(code, err and {"error": err} or data)

        if method == "POST" and path.startswith("/support/api/tickets/") and \
                path.endswith("/status"):
            tid = path.split("/")[-2]
            st = self._body().get("status")
            data, err, code = set_ticket_status(user, tid, st)
            return self._json(code, err and {"error": err} or data)

        if method == "POST" and path == "/support/api/assistant":
            if not rate_ok("ai:" + user["id"], 30, 60):
                return self._json(429, {"error": "چند لحظه صبر کن، دارم فکر می‌کنم 🤔"})
            b = self._body()
            msg = (b.get("message") or "")[:1000]
            res = assistant_reply(user, msg, b.get("history") or [])
            if res.get("topic"):
                log.info("ai %s -> %s (conf %.2f)", user["username"],
                         res["topic"], res.get("confidence", 0))
            return self._json(200, res)

        if method == "GET" and path == "/support/api/admin/stats":
            if user["role"] != "ADMIN":
                return self._json(403, {"error": "دسترسی مدیریتی لازم است"})
            return self._json(200, admin_stats())

        if method == "GET" and path == "/support/api/admin/plans":
            if user["role"] != "ADMIN":
                return self._json(403, {"error": "دسترسی مدیریتی لازم است"})
            return self._json(200, {"plans": admin_plans()})

        if method == "POST" and path == "/support/api/admin/plans":
            if user["role"] != "ADMIN":
                return self._json(403, {"error": "دسترسی مدیریتی لازم است"})
            data, err, code = plan_create(self._body())
            if err: log.info("plan create FAIL: %s", err)
            return self._json(code, err and {"error": err} or data)

        if method == "POST" and path == "/support/api/admin/plans/update":
            if user["role"] != "ADMIN":
                return self._json(403, {"error": "دسترسی مدیریتی لازم است"})
            data, err, code = plan_update(self._body())
            if err: log.info("plan update FAIL: %s", err)
            return self._json(code, err and {"error": err} or data)

        if method == "POST" and path == "/support/api/admin/plans/delete":
            if user["role"] != "ADMIN":
                return self._json(403, {"error": "دسترسی مدیریتی لازم است"})
            data, err, code = plan_delete(self._body())
            if not err: log.info("plan DELETED: %s (by %s)", data.get("deleted"), user["username"])
            return self._json(code, err and {"error": err} or data)

        return self._json(404, {"error": "مسیر پیدا نشد"})



PLAN_KINDS = ("VOLUME", "VIP")
FEAT_DEFAULT = ["بدون محدودیت زمانی — تا پایان حجم", "قابل استفاده روی همه دستگاه‌ها",
                "پشتیبانی داخل پنل", "قابلیت استفاده برای ۲ دستگاه هم‌زمان"]

def admin_plans():
    return [dict(r) for r in qall('SELECT id,kind,name,quotaGb,days,devices,priceToman,badge,features,sortOrder,active '
                'FROM "Plan" ORDER BY kind DESC, sortOrder ASC, priceToman ASC')]

def _plan_validate(b, partial=False):
    f = {}
    if not partial or "kind" in b:
        k = (str(b.get("kind") or "VOLUME")).strip().upper()
        if k not in PLAN_KINDS:
            return None, "kind باید VOLUME یا VIP باشد"
        f["kind"] = k
    if not partial or "name" in b:
        n = str(b.get("name") or "").strip()
        if not n or len(n) > 40:
            return None, "نام پلن الزامی است (حداکثر ۴۰ کاراکتر)"
        f["name"] = n
    kind = f.get("kind") or str(b.get("kind") or "VOLUME").strip().upper()
    if not partial or "quotaGb" in b or "days" in b:
        if kind == "VOLUME":
            try:
                q = int(b.get("quotaGb"))
            except (TypeError, ValueError):
                return None, "حجم (گیگابایت) باید عدد باشد"
            if not 1 <= q <= 10000:
                return None, "حجم باید بین ۱ تا ۱۰۰۰۰ گیگ باشد"
            f["quotaGb"], f["days"] = q, None
        else:
            try:
                d = int(b.get("days"))
            except (TypeError, ValueError):
                return None, "مدت (روز) باید عدد باشد"
            if not 1 <= d <= 365:
                return None, "مدت باید بین ۱ تا ۳۶۵ روز باشد"
            f["days"], f["quotaGb"] = d, None
    if not partial or "devices" in b:
        try:
            dv = int(b.get("devices", 2))
        except (TypeError, ValueError):
            return None, "تعداد دستگاه باید عدد باشد"
        if not 1 <= dv <= 10:
            return None, "تعداد دستگاه باید بین ۱ تا ۱۰ باشد"
        f["devices"] = dv
    if not partial or "priceToman" in b:
        try:
            p = int(b.get("priceToman"))
        except (TypeError, ValueError):
            return None, "قیمت باید عدد باشد"
        if not 1000 <= p <= 100000000:
            return None, "قیمت خارج از محدوده مجاز است"
        f["priceToman"] = p
    if "badge" in b or not partial:
        f["badge"] = (str(b.get("badge") or "").strip()[:24]) or None
    if "features" in b or not partial:
        fs = b.get("features")
        if isinstance(fs, str):
            fs = [x.strip() for x in fs.split("|") if x.strip()]
        if not isinstance(fs, list):
            return None, "features باید لیست رشته‌ها باشد"
        fs = [str(x).strip()[:120] for x in fs if str(x).strip()][:8]
        if "features" in b and not fs:
            return None, "لیست امکانات خالی است"
        if not fs:
            fs = list(FEAT_DEFAULT)
        f["features"] = json.dumps(fs, ensure_ascii=False)
    if "active" in b:
        f["active"] = 1 if b.get("active") in (True, 1, "1", "true", "on") else 0
    if "sortOrder" in b and b.get("sortOrder") not in ("", None):
        try:
            f["sortOrder"] = int(b.get("sortOrder"))
        except (TypeError, ValueError):
            return None, "ترتیب باید عدد باشد"
    return f, None

def plan_create(b):
    f, err = _plan_validate(b, partial=False)
    if err:
        return None, err, 400
    if "sortOrder" not in f:
        mx = q1('SELECT COALESCE(MAX(sortOrder), -1) m FROM "Plan" WHERE kind=?', (f["kind"],))["m"]
        f["sortOrder"] = mx + 1
    pid = "pln" + secrets.token_hex(8)
    run('INSERT INTO "Plan" (id,kind,name,quotaGb,days,devices,priceToman,badge,features,sortOrder,active) '
        'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
        (pid, f["kind"], f["name"], f.get("quotaGb"), f.get("days"), f.get("devices"),
         f["priceToman"], f.get("badge"), f.get("features"), f["sortOrder"], f.get("active", 1)))
    return {"ok": True, "id": pid}, None, 200

def plan_update(b):
    pid = str(b.get("id") or "").strip()
    if not pid:
        return None, "id پلن الزامی است", 400
    row = q1('SELECT id, kind FROM "Plan" WHERE id=?', (pid,))
    if not row:
        return None, "پلن پیدا نشد", 404
    f, err = _plan_validate(b, partial=True)
    if err:
        return None, err, 400
    if not f:
        return None, "چیزی برای تغییر ارسال نشده", 400
    if "kind" in f and f["kind"] != row["kind"]:
        if f["kind"] == "VIP" and "days" not in f:
            return None, "برای تبدیل به پلن اختصاصی، مدت روز را هم بفرست", 400
        if f["kind"] == "VOLUME" and "quotaGb" not in f:
            return None, "برای تبدیل به پلن حجمی، حجم گیگ را هم بفرست", 400
    sets = ", ".join('"%s"=?' % k for k in f)
    run('UPDATE "Plan" SET %s WHERE id=?' % sets, tuple(f.values()) + (pid,))
    return {"ok": True}, None, 200

def plan_delete(b):
    pid = str(b.get("id") or "").strip()
    if not pid:
        return None, "id پلن الزامی است", 400
    row = q1('SELECT name FROM "Plan" WHERE id=?', (pid,))
    if not row:
        return None, "پلن پیدا نشد", 404
    run('DELETE FROM "Plan" WHERE id=?', (pid,))
    return {"ok": True, "deleted": row["name"]}, None, 200


def main():
    # ensure schema
    run('''CREATE TABLE IF NOT EXISTS "Ticket" (
        "id" TEXT NOT NULL PRIMARY KEY,
        "userId" TEXT NOT NULL,
        "subject" TEXT NOT NULL,
        "category" TEXT NOT NULL DEFAULT 'OTHER',
        "priority" TEXT NOT NULL DEFAULT 'NORMAL',
        "status" TEXT NOT NULL DEFAULT 'OPEN',
        "aiAttempted" INTEGER NOT NULL DEFAULT 0,
        "createdAt" DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        "updatedAt" DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        "unreadForAdmin" INTEGER NOT NULL DEFAULT 0,
        "unreadForUser" INTEGER NOT NULL DEFAULT 0)''')
    run('CREATE INDEX IF NOT EXISTS idx_ticket_user ON "Ticket"(userId)')
    run('CREATE INDEX IF NOT EXISTS idx_ticket_status ON "Ticket"(status)')
    run('''CREATE TABLE IF NOT EXISTS "TicketMessage" (
        "id" TEXT NOT NULL PRIMARY KEY,
        "ticketId" TEXT NOT NULL,
        "sender" TEXT NOT NULL,
        "body" TEXT NOT NULL,
        "createdAt" DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    run('CREATE INDEX IF NOT EXISTS idx_tmsg_ticket ON "TicketMessage"(ticketId)')
    log.info("schema ok, starting on 127.0.0.1:%d", PORT)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.daemon_threads = True
    srv.serve_forever()


if __name__ == "__main__":
    main()
