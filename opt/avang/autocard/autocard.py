#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
autocard.py — تأیید خودکار شارژ کارت‌به‌کارت کیف پول mojban.ir
وبهوک پیامک بانک (فورواردشده از اندروید) -> پارس واریز -> مچ با Transaction های
PENDING از نوع TOPUP_CARD -> تأیید اتمیک + شارژ walletToman (همان الگوی خود اپ).
- مسیر ۱: بانک ملی (قالب «حساب… / واریز… / مانده…» بدون شماره کارت) با چک شمارهٔ حساب مقصد.
- مسیر ۲: فرمت بانکی معمولی (واریز به کارت ... از کارت ...) با چک ۴رقم آخر مقصد.
- مسیر ۳: فرمت بلو (سامان) «به حساب شما نشست» بدون شماره کارت + فرستندهٔ معتبر.
- ری‌مچ دوره‌ای: پیامک‌های مچ‌نخورده هر چند دقیقه دوباره با درخواست‌های جدید چک می‌شوند.
- (v3) امنیت تطبیق: مبلغ اعلام‌شده یکتاست (پسوند تصادفی سمت سایت)؛ پیامک‌های دارای شمارهٔ کارت
  فرستنده فقط با اعلامی که همان ۴رقم را داشته باشد تأیید می‌شوند وگرنه رد (tail_mismatch).
- (v3) انقضای خودکار اعلام‌های قدیمی‌تر از پنجره (status=EXPIRED).
- (v4) ضد تقلب: پیامک فقط اعلامی را تأیید می‌کند که قبل از واریز ثبت شده باشد (پنجرهٔ ۲ ساعته + تحمل ۱۸۰ ثانیه)
- (v3) ادمین: /admin/unmatched (لیست واریزهای بی‌صاحب) و /admin/credit (شارژ دستی به کاربر)
  با توکن bridge — از پنل ادمین سایت صدا زده می‌شود.
stdlib-only, no dependencies.
"""
import random
import hashlib
import hmac
import json
import os
import re
import sqlite3
import threading
import time
import urllib.parse
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(BASE, "config.json"), encoding="utf-8") as f:
    CFG = json.load(f)

APP_DB = CFG.get("app_db", "/opt/avang/data/app.db")
MY_DB = os.path.join(BASE, "autocard.db")
TOKEN = CFG["token"]
DEST_TAIL = str(CFG.get("dest_tail", "6417"))
DEST_TAILS = set(str(x) for x in CFG.get("dest_tails", [DEST_TAIL]))
DEST_ACCOUNT = re.sub(r"\D", "", str(CFG.get("dest_account", "")))
MELLI_UNIT = str(CFG.get("melli_unit", "auto"))  # auto | rial | toman
WINDOW_HOURS = int(CFG.get("window_hours", 2))
PORT = int(CFG.get("port", 8787))
LOG_PATH = os.path.join(BASE, "autocard.log")
REMATCH_SECS = int(CFG.get("rematch_secs", 120))
REMATCH_HOURS = int(CFG.get("rematch_hours", 2))
GRACE_SECS = int(CFG.get("grace_secs", 180))  # اعلام باید قبل از رسیدن پیامک (با این تحمل) ثبت شده باشد

LOG_LOCK = threading.Lock()


def log(msg):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    with LOG_LOCK:
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass
    print(line, flush=True)


# ---------------- normalization / parsing ----------------
_DIG = {}
for _i, _ch in enumerate("۰۱۲۳۴۵۶۷۸۹"):
    _DIG[_ch] = str(_i)
for _i, _ch in enumerate("٠١٢٣٤٥٦٧٨٩"):
    _DIG[_ch] = str(_i)
DIG_TRANS = str.maketrans(_DIG)

DEPOSIT_KEYWORDS = ("واریز", "وريز", "ايداع")

BLU_SIGN = "به حساب شما نشست"


def norm_sender(s):
    """0999 998 7641 / +989999987641 / 989999987641 -> 09999987641"""
    if not s:
        return ""
    d = str(s).translate(DIG_TRANS)
    d = re.sub(r"[^\d+]", "", d)
    if d.startswith("+98"):
        d = "0" + d[3:]
    elif d.startswith("0098"):
        d = "0" + d[4:]
    elif d.startswith("98") and len(d) == 12:
        d = "0" + d[2:]
    return d


TRUSTED_SENDERS = set()
for _s in CFG.get("trusted_senders", []):
    _n = norm_sender(_s)
    if _n:
        TRUSTED_SENDERS.add(_n)


def norm(text):
    t = (text or "").translate(DIG_TRANS)
    t = t.replace("،", ",").replace("٬", ",").replace("٫", ".")
    t = t.replace("ريال", "ریال")
    return t


def tail_after(txt, marker, stop_words, maxlen=48):
    """4 رقم آخرِ شماره کارت بعد از marker (با پشتیبانی از ماسک * و فرم ۱۶ رقمی پیوسته)."""
    i = txt.find(marker)
    if i < 0:
        return None
    seg = txt[i + len(marker): i + len(marker) + maxlen]
    cut = len(seg)
    for w in stop_words:
        j = seg.find(w)
        if 0 <= j < cut:
            cut = j
    seg = seg[:cut]
    runs = re.findall(r"\d{4,}", seg)
    if runs:
        return runs[-1][-4:]
    m = re.findall(r"(\d{4})(?!\d)", seg)
    return m[-1] if m else None


def parse_deposit(raw, sender=""):
    """Return dict or None.
    1) مسیر بانک ملی: قالب «حساب… / واریز… / مانده…» بدون شماره کارت + چک حساب مقصد.
    2) مسیر بلو (سامان): پیامک «به حساب شما نشست» یا فرستندهٔ معتبر — بدون شماره کارت.
    3) مسیر بانکی معمولی: واریز به کارت ... از کارت ... با چک ۴رقم آخر کارت مقصد.
    """
    t = norm(raw)
    ns = norm_sender(sender)

    # ---- مسیر بانک ملی: واریز به حساب (بدون شماره کارت، با واژهٔ «مانده») ----
    if (any(k in t for k in DEPOSIT_KEYWORDS) and "مانده" in t
            and "کارت" not in t):
        if "برداشت" in t:
            return None  # پیامک برداشت بانک ملی
        acct = None
        ma = re.search(r"حساب\s*[:\s]*([\d][\d\.,\- ]{4,})", t)
        if ma:
            acct = re.sub(r"\D", "", ma.group(1))
        if DEST_ACCOUNT:
            if not acct:
                log("parse-melli: شماره حساب در پیامک نبود؛ رد شد (dest_account تنظیم است)")
                return None
            if acct != DEST_ACCOUNT:
                log(f"parse-melli: حساب {acct} متعلق به ما نیست (dest={DEST_ACCOUNT})")
                return None
        amt = None
        for kw in DEPOSIT_KEYWORDS:
            i = t.find(kw)
            if i < 0:
                continue
            m = re.search(r"([\d,]+(?:\.\d+)?)", t[i + len(kw): i + len(kw) + 32])
            if m:
                amt = float(m.group(1).replace(",", ""))
                break
        if not amt or amt <= 0:
            return None
        mu = MELLI_UNIT.lower()
        if mu == "toman":
            toman, unit = int(amt), "تومان(ملی)"
        elif mu == "rial":
            toman, unit = int(amt // 10), "ریال(ملی)"
        else:  # auto: بانک‌ها معمولاً ریال می‌فرستند
            if amt % 10 == 0 and amt >= 1000:
                toman, unit = int(amt // 10), "ریال(ملی-فرض)"
            else:
                toman, unit = int(amt), "تومان(ملی-فرض)"
        if toman <= 0:
            return None
        log(f"parse-melli: account={acct or '-'} amount={amt:g} unit={unit} toman={toman}")
        return {"toman": toman,
                "dest_tail": DEST_TAIL if (acct == DEST_ACCOUNT or not DEST_ACCOUNT) else None,
                "sender_tail": None, "unit": unit}

    is_blu = (BLU_SIGN in t) or (ns and ns in TRUSTED_SENDERS)

    if is_blu:
        if not any(k in t for k in DEPOSIT_KEYWORDS):
            return None
        if "برداشت" in t:
            return None  # پیامک برداشت/خرید بلو
        pre = t.split("موجودی")[0]
        m = (re.search(r"([\d,]+(?:\.\d+)?)\s*ریال\s*به حساب", pre)
             or re.search(r"([\d,]+(?:\.\d+)?)\s*ریال", pre))
        if not m:
            return None
        amt = float(m.group(1).replace(",", ""))
        toman = int(amt // 10)
        if toman <= 0:
            return None
        return {"toman": toman, "dest_tail": DEST_TAIL, "sender_tail": None,
                "unit": "ریال(بلو)"}

    # ---- مسیر معمولی (قالب با شماره کارت) ----
    if not any(k in t for k in DEPOSIT_KEYWORDS):
        return None
    if "کارت" not in t:
        return None
    dest_tail = tail_after(t, "به کارت", ("به مبلغ", "مبلغ", "از کارت", "تاریخ", "ساعت"))
    if dest_tail not in DEST_TAILS:
        return None  # واریز به کارت دیگری یا قالب ناشناخته
    m = re.search(r"مبلغ\s*[^0-9]{0,14}([\d,]+(?:\.\d+)?)", t)
    raw_amt = None
    unit = None
    if m:
        raw_amt = m.group(1)
        after = t[m.end(): m.end() + 14]
        if "ریال" in after:
            unit = "ریال"
        elif "تومان" in after:
            unit = "تومان"
    if raw_amt is None:
        m2 = re.search(r"(\d{1,3}(?:,\d{3})+|\d{4,})", t)
        if not m2:
            return None
        raw_amt = m2.group(1)
        after = t[m2.end(): m2.end() + 14]
        unit = "ریال" if "ریال" in after else ("تومان" if "تومان" in after else None)
    amt = float(raw_amt.replace(",", ""))
    if unit == "تومان":
        toman = int(amt)
    elif unit == "ریال":
        toman = int(amt // 10)
    else:
        # واحد ذکر نشده — بانک‌ها معمولا ریال می‌فرستند
        log(f"parse: واحد نامشخص برای مبلغ {raw_amt}؛ فرض=ریال")
        toman = int(amt // 10) if (amt % 10 == 0 and amt >= 1000) else int(amt)
    if toman <= 0:
        return None
    sender_tail = tail_after(t, "از کارت", ("تاریخ", "ساعت", "حساب", "شعبه", "به مبلغ", "مبلغ"))
    return {"toman": toman, "dest_tail": dest_tail, "sender_tail": sender_tail,
            "unit": unit or "(ریال-فرض)"}


# ---------------- DB helpers ----------------
def my_conn():
    con = sqlite3.connect(MY_DB, timeout=10)
    con.execute("PRAGMA busy_timeout=8000")
    con.execute("""CREATE TABLE IF NOT EXISTS messages(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL DEFAULT (datetime('now')),
        sender TEXT, body TEXT NOT NULL, bodyhash TEXT UNIQUE,
        action TEXT, detail TEXT)""")
    return con


def insert_message(sender, body):
    bh = hashlib.sha256(((sender or "") + "|" + body).encode("utf-8")).hexdigest()
    con = my_conn()
    cur = con.execute(
        "INSERT OR IGNORE INTO messages(sender, body, bodyhash, action) VALUES(?,?,?,'RECEIVED')",
        (sender, body, bh))
    con.commit()
    if cur.rowcount == 0:
        row = con.execute("SELECT id FROM messages WHERE bodyhash=?", (bh,)).fetchone()
        con.close()
        return row[0], True
    con.close()
    return cur.lastrowid, False


def update_message(msgid, action, detail):
    con = my_conn()
    con.execute("UPDATE messages SET action=?, detail=? WHERE id=?", (action, detail, msgid))
    con.commit()
    con.close()


def confirm_topup(toman, sender_tail, msgid):
    con = sqlite3.connect(APP_DB, timeout=15)
    con.execute("PRAGMA busy_timeout=10000")
    try:
        con.execute("BEGIN IMMEDIATE")
        cutoff_ms = int((time.time() - WINDOW_HOURS * 3600) * 1000)
        cutoff_txt = time.strftime("%Y-%m-%d %H:%M:%S",
                                   time.gmtime(time.time() - WINDOW_HOURS * 3600))
        rows = con.execute(
            'SELECT id, userId, amountToman, note, ref, createdAt FROM "Transaction" '
            "WHERE type='TOPUP_CARD' AND status='PENDING' AND confirmedAt IS NULL "
            "AND amountToman=? "
            "ORDER BY createdAt ASC",
            (toman,)).fetchall()

        def _in_window(v):
            if v is None:
                return True
            if isinstance(v, (int, float)):
                return v >= cutoff_ms
            return str(v) >= cutoff_txt

        rows = [r for r in rows if _in_window(r[5])]
        # (v4) ضد ادعای گذشته‌نگر: اعلام باید «قبل از» رسیدن پیامک ثبت شده باشد
        # (با تحمل GRACE_SECS ثانیه برای تأخیر پیامک). این فیلتر هم در تطبیق اولیه
        # و هم در rematch جلوی شارژشدن کیف اعلام‌های بعد از واریز واقعی را می‌گیرد.
        try:
            _mcon = sqlite3.connect(MY_DB, timeout=10)
            _mrow = _mcon.execute("SELECT ts FROM messages WHERE id=?", (msgid,)).fetchone()
            _mcon.close()
            _sms_ms = None
            if _mrow and _mrow[0]:
                from datetime import datetime as _dtv
                _t = str(_mrow[0]).replace(" ", "T")
                if not _t.endswith("Z"):
                    _t += "Z"
                _sms_ms = int(_dtv.fromisoformat(_t.replace("Z", "+00:00")).timestamp() * 1000)
            if _sms_ms:
                _grace_ms = GRACE_SECS * 1000

                def _created_ms(v):
                    if v is None:
                        return None
                    if isinstance(v, (int, float)):
                        return int(v)
                    s = str(v).replace(" ", "T")
                    try:
                        if not s.endswith("Z"):
                            s += "Z"
                        return int(_dtv.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000)
                    except Exception:
                        return None

                def _preexists(r):
                    cm = _created_ms(r[5])
                    return cm is None or cm <= _sms_ms + _grace_ms

                rows = [r for r in rows if _preexists(r)]
        except Exception as _ge:
            log(f"GRACE-CHECK SKIP msg={msgid}: {_ge}")
        if not rows:
            con.rollback()
            return None, "no_pending"
        if sender_tail:
            # پیامک شمارهٔ کارت فرستنده دارد؛ فقط اعلامی که همین ۴رقم را ثبت کرده
            # (در ref یا note) قابل تأیید است — وگرنه هیچ‌کس شارژ نمی‌شود (امن‌تر).
            def _has_tail(r):
                return ((r[3] and sender_tail in str(r[3]))
                        or (r[4] and sender_tail in str(r[4])))
            flt = [r for r in rows if _has_tail(r)]
            if flt:
                rows = flt
            else:
                con.rollback()
                return None, "tail_mismatch"
        if len(rows) != 1:
            con.rollback()
            reason = "no_pending" if not rows else f"ambiguous({len(rows)})"
            return None, reason
        tid, uid, amt, _note = rows[0][:4]
        con.execute(
            'UPDATE "Transaction" SET status=?, confirmedAt=CURRENT_TIMESTAMP, '
            "ref=?, note=COALESCE(note,'')||? WHERE id=?",
            ("CONFIRMED", f"sms-auto:{msgid}", " | تأیید خودکار پیامک بانک", tid))
        con.execute(
            "UPDATE \"User\" SET walletToman=walletToman+?, updatedAt=CURRENT_TIMESTAMP WHERE id=?",
            (amt, uid))
        con.commit()
        log(f"CONFIRMED tx={tid} user={uid} amount={amt} toman (msg {msgid})")
        return {"tx": tid, "user": uid, "credited": amt}, None
    except Exception as e:
        try:
            con.rollback()
        except Exception:
            pass
        log(f"DB ERROR: {e}")
        return None, f"db_error:{e}"
    finally:
        con.close()


def expire_pass():
    """اعلام‌های PENDING قدیمی‌تر از پنجره را EXPIRED می‌کند (فقط تمیزی داده)."""
    con = sqlite3.connect(APP_DB, timeout=15)
    con.execute("PRAGMA busy_timeout=10000")
    try:
        con.execute("BEGIN IMMEDIATE")
        cutoff_ms = int((time.time() - WINDOW_HOURS * 3600) * 1000)
        rows = con.execute(
            'SELECT id FROM "Transaction" WHERE type=\'TOPUP_CARD\' '
            "AND status='PENDING' AND confirmedAt IS NULL "
            "AND CAST(createdAt AS BIGINT) < ?",
            (cutoff_ms,)).fetchall()
        if not rows:
            con.rollback()
            return 0
        ids = [r[0] for r in rows]
        q = ",".join("?" * len(ids))
        con.execute(
            f'UPDATE "Transaction" SET status=?, '
            f'note=COALESCE(note,\'\')||? WHERE id IN ({q})',
            ("EXPIRED", " | منقضی‌شده (مهلت تطبیق ۲۴ ساعته)", *ids))
        con.commit()
        log(f"EXPIRED {len(ids)} stale TOPUP_CARD declarations")
        return len(ids)
    except Exception as e:
        try:
            con.rollback()
        except Exception:
            pass
        log(f"EXPIRE ERROR: {e}")
        return 0
    finally:
        con.close()


def rematch_pass():
    """واریزی‌های مچ‌نخوردهٔ اخیر را دوباره با درخواست‌های جدید چک می‌کند
    (سناریو: مشتری اول واریز کرده بعد درخواست ثبت کرده)."""
    try:
        expire_pass()
    except Exception as e:
        log(f"EXPIRE PASS ERROR: {e}")
    con = my_conn()
    rows = con.execute(
        "SELECT id, body, sender FROM messages "
        "WHERE action='UNMATCHED' AND ts >= datetime('now', ?) "
        "ORDER BY id ASC", (f"-{REMATCH_HOURS} hours",)).fetchall()
    con.close()
    if not rows:
        return
    for mid, body, sender in rows:
        p = parse_deposit(body, sender or "")
        if not p:
            continue
        result, reason = confirm_topup(p["toman"], p["sender_tail"], mid)
        if result:
            update_message(mid, "MATCHED",
                           f"tx={result['tx']} user={result['user']} "
                           f"credited={result['credited']} (rematch)")
            log(f"REMATCH CONFIRMED msg={mid} tx={result['tx']} "
                f"amount={result['credited']}")


def rematch_loop():
    while True:
        time.sleep(REMATCH_SECS)
        try:
            rematch_pass()
        except Exception as e:
            log(f"REMATCH ERROR: {e}")


RATE = defaultdict(lambda: deque(maxlen=64))
RATE_LOCK = threading.Lock()


def rate_ok(ip):
    now = time.time()
    with RATE_LOCK:
        q = RATE[ip]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= 30:
            return False
        q.append(now)
        return True


def _json_repair(s):
    """MacroDroid inside JSON strings leaves raw newlines; escape control chars."""
    out = []
    i, n = 0, len(s)
    in_str = False
    while i < n:
        c = s[i]
        if not in_str:
            if c == '"':
                in_str = True
            out.append(c)
        else:
            if c == '\\':
                out.append(c)
                if i + 1 < n:
                    out.append(s[i + 1])
                    i += 1
            elif c == '"':
                in_str = False
                out.append(c)
            elif c == '\n':
                out.append('\\n')
            elif c == '\r':
                out.append('\\r')
            elif c == '\t':
                out.append('\\t')
            else:
                out.append(c)
        i += 1
    return "".join(out)


_SALVAGE_RE = re.compile(
    r'"text"\s*:\s*"(.*)"\s*,\s*"from"\s*:\s*"(.*?)"', re.S)


def _unescape(t):
    return (t.replace('\\r\\n', '\n').replace('\\n', '\n')
             .replace('\\r', '\n').replace('\\t', '\t').replace('\\"', '"'))


def extract_text(raw):
    raw = (raw or "").strip()
    if raw.startswith("{"):
        try:
            j = json.loads(_json_repair(raw))
            if isinstance(j, dict):
                for k in ("text", "body", "message", "sms", "content"):
                    if j.get(k):
                        return str(j.get("from") or j.get("sender") or ""), str(j[k])
        except Exception:
            pass
        m = _SALVAGE_RE.search(raw)
        if m:
            return _unescape(m.group(2)), _unescape(m.group(1))
    if "text=" in raw[:24] or raw.startswith("from=") or "&from=" in raw:
        q = urllib.parse.parse_qs(raw)
        for k in ("text", "body", "message"):
            if k in q:
                return (q.get("from") or q.get("sender") or [""])[0], q[k][0]
    try:
        decoded = urllib.parse.unquote_plus(raw)
        return "", decoded if decoded else raw
    except Exception:
        return "", raw



# ---------------- panel bridge (تمدید اشتراک) ----------------
import ssl as _ssl
import math as _math
import urllib.request as _ureq
from datetime import datetime as _dt, timedelta as _td

PANEL_URL = str(CFG.get("panel_url", "https://64.49.13.130:8443")).rstrip("/")
PANEL_USER = str(CFG.get("panel_user", ""))
PANEL_PASS = str(CFG.get("panel_pass", ""))
BRIDGE_TOKEN = str(CFG.get("bridge_token", ""))
_SSL_CTX = _ssl.create_default_context()
_SSL_CTX.check_hostname = False
_SSL_CTX.verify_mode = _ssl.CERT_NONE
_PTOK = {"tok": None, "exp": 0.0}


def _panel_req(method, path, body=None, token=None, timeout=20):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = _ureq.Request(PANEL_URL + path, data=data, headers=headers, method=method)
    with _ureq.urlopen(req, timeout=timeout, context=_SSL_CTX) as r:
        return r.status, json.loads(r.read().decode("utf-8", "replace") or "{}")


def _panel_login():
    if _PTOK["tok"] and _PTOK["exp"] > time.time():
        return _PTOK["tok"]
    st, js = _panel_req("POST", "/api/login",
                        {"username": PANEL_USER, "password": PANEL_PASS})
    if st != 200 or not js.get("access_token"):
        raise RuntimeError("panel login failed (%s)" % st)
    _PTOK["tok"] = js["access_token"]
    _PTOK["exp"] = time.time() + 3600
    return _PTOK["tok"]


def panel_renew(panel_user_id, add_bytes, extend_days, dry=False):
    """تمدید روی پنل کاوه: add_bytes>0 افزودن حجم، extend_days>0 تمدید زمان.
    برمی‌گرداند: (body اعمال‌شده، انقضای جدید ISO، لیمیت جدید بایت)"""
    tok = _panel_login()
    st, js = _panel_req("GET", "/api/users", token=tok)
    if st != 200:
        raise RuntimeError("panel users list failed (%s)" % st)
    row = None
    for u in js.get("users", []):
        try:
            if int(u.get("id", -1)) == int(panel_user_id):
                row = u
                break
        except Exception:
            continue
    if row is None:
        raise RuntimeError("panel user not found: %s" % panel_user_id)
    body = {"status": "active"}
    new_limit = None
    new_expiry = None
    if add_bytes and int(add_bytes) > 0:
        cur = int(row.get("traffic_limit") or 0)
        new_limit = cur + int(add_bytes)
        body["traffic_limit_gb"] = round(new_limit / 1073741824.0, 6)
    if extend_days and int(extend_days) > 0:
        now = _dt.now()
        base = now
        raw = row.get("expiry_date")
        if raw:
            try:
                ex = _dt.strptime(str(raw)[:10], "%Y-%m-%d")
                if ex > now:
                    base = ex
            except Exception:
                pass
        desired = base + _td(days=int(extend_days))
        days_send = max(1, int(_math.ceil((desired - now).total_seconds() / 86400.0)))
        body["expiry_days"] = days_send
        new_expiry = (now + _td(days=days_send)).isoformat(timespec="seconds")
    if dry:
        return body, new_expiry, new_limit
    st, js = _panel_req("PUT", "/api/users/%d" % int(panel_user_id), body=body, token=tok)
    if st != 200:
        raise RuntimeError("panel update failed (%s): %s" % (st, str(js.get("detail", ""))[:120]))
    log("BRIDGE renew panelUserId=%s body=%s" % (panel_user_id, body))
    return body, new_expiry, new_limit


def handle_panel_renew(headers, body_bytes):
    """بررسی توکن و اجرای درخواست تمدید — خروجی: (code, dict)"""
    tok = headers.get("X-Auth", "")
    if not BRIDGE_TOKEN or not tok or not hmac.compare_digest(tok, BRIDGE_TOKEN):
        return 401, {"ok": False, "error": "bad bridge token"}
    if not body_bytes or len(body_bytes) > 8192:
        return 400, {"ok": False, "error": "bad size"}
    try:
        j = json.loads(body_bytes.decode("utf-8", "replace"))
    except Exception:
        return 400, {"ok": False, "error": "bad json"}
    try:
        puid = int(j.get("panelUserId") or 0)
    except Exception:
        puid = 0
    if puid <= 0:
        return 400, {"ok": False, "error": "panelUserId required"}
    try:
        add_bytes = int(j.get("addBytes") or 0)
        extend_days = int(j.get("extendDays") or 0)
    except Exception:
        return 400, {"ok": False, "error": "bad numbers"}
    dry = bool(j.get("dry"))
    if add_bytes <= 0 and extend_days <= 0:
        return 400, {"ok": False, "error": "nothing to do"}
    try:
        body, new_expiry, new_limit = panel_renew(puid, add_bytes, extend_days, dry)
    except Exception as e:
        log("BRIDGE ERROR panelUserId=%s: %s" % (puid, e))
        return 502, {"ok": False, "error": str(e)[:200]}
    return 200, {"ok": True, "applied": body, "newExpiry": new_expiry,
                 "newLimitGb": (round(new_limit / 1073741824.0, 4) if new_limit else None),
                 "dry": dry}


MAX_MANUAL_CREDIT = int(CFG.get("max_manual_credit_toman", 10_000_000))


def handle_admin_unmatched(headers):
    """لیست پیامک‌های واریزِ مچ‌نشدهٔ اخیر — برای پنل ادمین سایت."""
    tok = headers.get("X-Auth", "")
    if not BRIDGE_TOKEN or not tok or not hmac.compare_digest(tok, BRIDGE_TOKEN):
        return 401, {"ok": False, "error": "bad bridge token"}
    con = my_conn()
    rows = con.execute(
        "SELECT id, ts, sender, detail, substr(body,1,220) FROM messages "
        "WHERE action='UNMATCHED' AND ts >= datetime('now', ?) "
        "ORDER BY id DESC LIMIT 50", (f"-{WINDOW_HOURS} hours",)).fetchall()
    con.close()
    out = []
    for mid, ts, sender, detail, body in rows:
        p = parse_deposit(body, sender or "")
        out.append({"id": mid, "ts": ts,
                    "toman": (p or {}).get("toman"),
                    "senderTail": (p or {}).get("sender_tail"),
                    "detail": (detail or "")[:80], "body": body})
    return 200, {"ok": True, "messages": out}


def handle_admin_credit(headers, body_bytes):
    """شارژ دستی کیف پول یک کاربر از روی یک واریز مچ‌نشده (تأیید ادمین)."""
    tok = headers.get("X-Auth", "")
    if not BRIDGE_TOKEN or not tok or not hmac.compare_digest(tok, BRIDGE_TOKEN):
        return 401, {"ok": False, "error": "bad bridge token"}
    if not body_bytes or len(body_bytes) > 4096:
        return 400, {"ok": False, "error": "bad size"}
    try:
        j = json.loads(body_bytes.decode("utf-8", "replace"))
    except Exception:
        return 400, {"ok": False, "error": "bad json"}
    try:
        amt = int(j.get("amountToman") or 0)
    except Exception:
        return 400, {"ok": False, "error": "bad amount"}
    if amt <= 0 or amt > MAX_MANUAL_CREDIT:
        return 400, {"ok": False, "error": f"مبلغ باید بین ۱ و {MAX_MANUAL_CREDIT} تومان باشد"}
    uid = str(j.get("userId") or "").strip()
    uname = str(j.get("username") or "").strip()
    note = str(j.get("note") or "").strip()[:200]
    msgid = j.get("messageId")
    con = sqlite3.connect(APP_DB, timeout=15)
    con.execute("PRAGMA busy_timeout=10000")
    try:
        con.execute("BEGIN IMMEDIATE")
        if not uid and uname:
            row = con.execute('SELECT id FROM "User" WHERE username=?',
                              (uname,)).fetchone()
            if not row:
                con.rollback()
                return 404, {"ok": False, "error": "کاربر پیدا نشد"}
            uid = row[0]
        else:
            row = con.execute('SELECT id FROM "User" WHERE id=?', (uid,)).fetchone()
            if not row:
                con.rollback()
                return 404, {"ok": False, "error": "کاربر پیدا نشد"}
        txid = "man%d%04d" % (int(time.time() * 1000), random.randint(0, 9999))
        con.execute(
            'INSERT INTO "Transaction"(id,userId,type,amountToman,status,method,'
            "ref,note,meta,createdAt,confirmedAt) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (txid, uid, "TOPUP_CARD", amt, "CONFIRMED", "CARD", "manual",
             note or "شارژ دستی توسط ادمین (واریز مچ‌نشده)",
             json.dumps({"manual": True, "by": "admin"}, ensure_ascii=False),
             int(time.time() * 1000),
             time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())))
        con.execute(
            'UPDATE "User" SET walletToman=walletToman+?, '
            "updatedAt=CURRENT_TIMESTAMP WHERE id=?", (amt, uid))
        con.commit()
    except Exception as e:
        try:
            con.rollback()
        except Exception:
            pass
        log(f"MANUAL CREDIT ERROR: {e}")
        return 500, {"ok": False, "error": f"db_error:{e}"}
    finally:
        con.close()
    if msgid:
        try:
            c2 = my_conn()
            c2.execute("UPDATE messages SET action='MANUAL-MATCHED', detail=? "
                       "WHERE id=? AND action='UNMATCHED'",
                       (f"credited user={uid} amount={amt}", msgid))
            c2.commit()
            c2.close()
        except Exception as e:
            log(f"MANUAL MSG UPDATE ERROR: {e}")
    log(f"MANUAL CREDIT tx={txid} user={uid} amount={amt} (msg {msgid})")
    return 200, {"ok": True, "credited": amt, "userId": uid, "txId": txid}


class H(BaseHTTPRequestHandler):
    server_version = "autocard/1.2"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _authed(self):
        tok = self.headers.get("X-Token", "")
        if not tok:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            tok = (q.get("token") or [""])[0]
        return hmac.compare_digest(tok, TOKEN)

    def _handle_sms(self, sender, text):
        rid, dup = insert_message(sender, text)
        if dup:
            return self._send(200, {"ok": True, "action": "duplicate_ignored"})
        p = parse_deposit(text, sender)
        if not p:
            update_message(rid, "IGNORED", "not-a-deposit-to-target-card")
            log(f"IGNORED msg {rid} from={sender}")
            return self._send(200, {"ok": True, "action": "ignored"})
        result, reason = confirm_topup(p["toman"], p["sender_tail"], rid)
        if result:
            update_message(rid, "MATCHED",
                           f"tx={result['tx']} user={result['user']} credited={result['credited']}")
            return self._send(200, {"ok": True, "action": "credited",
                                    "credited": result["credited"], "tx": result["tx"]})
        update_message(rid, "UNMATCHED", reason)
        log(f"UNMATCHED msg {rid} amount={p['toman']} sender_tail={p['sender_tail']} reason={reason}")
        return self._send(200, {"ok": True, "action": "unmatched", "reason": reason,
                                "toman": p["toman"]})

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/health":
            return self._send(200, {"ok": True, "service": "autocard"})
        if u.path == "/admin/unmatched":
            code0, obj0 = handle_admin_unmatched(self.headers)
            return self._send(code0, obj0)
        if u.path in ("/hook", "/sms"):
            if not self._authed():
                log(f"AUTH FAIL GET {u.path} from {self.client_address[0]}")
                return self._send(401, {"ok": False, "error": "bad token"})
            text = (q.get("text") or q.get("body") or q.get("message") or [""])[0]
            sender = (q.get("from") or q.get("sender") or [""])[0]
            if not text:
                return self._send(400, {"ok": False, "error": "empty text"})
            return self._handle_sms(sender, text)
        if u.path == "/list" and self._authed():
            con = my_conn()
            rows = con.execute(
                "SELECT id, ts, sender, action, detail, substr(body,1,160) body "
                "FROM messages ORDER BY id DESC LIMIT 30").fetchall()
            con.close()
            return self._send(200, {"ok": True, "messages": rows})
        return self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        ip = self.client_address[0]
        if not rate_ok(ip):
            return self._send(429, {"ok": False, "error": "rate limited"})
        if u.path == "/panel/renew":
            try:
                n2 = int(self.headers.get("Content-Length", "0") or 0)
            except Exception:
                n2 = 0
            raw2 = self.rfile.read(n2) if 0 < n2 <= 65536 else b""
            code, obj = handle_panel_renew(self.headers, raw2)
            return self._send(code, obj)
        if u.path == "/admin/credit":
            try:
                n3 = int(self.headers.get("Content-Length", "0") or 0)
            except Exception:
                n3 = 0
            raw3 = self.rfile.read(n3) if 0 < n3 <= 65536 else b""
            code3, obj3 = handle_admin_credit(self.headers, raw3)
            return self._send(code3, obj3)
        if u.path not in ("/hook", "/sms"):
            return self._send(404, {"ok": False, "error": "not found"})
        if not self._authed():
            log(f"AUTH FAIL POST {u.path} from {self.client_address[0]}")
            return self._send(401, {"ok": False, "error": "bad token"})
        try:
            n = int(self.headers.get("Content-Length", "0") or 0)
        except Exception:
            n = 0
        if n <= 0 or n > 16384:
            return self._send(400, {"ok": False, "error": "bad size"})
        raw = self.rfile.read(n).decode("utf-8", "replace")
        sender, text = extract_text(raw)
        if not text:
            return self._send(400, {"ok": False, "error": "empty text"})
        return self._handle_sms(sender, text)


SAMPLES = [
    ("ملت ریال استاندارد",
     "بانک ملت\nواریز به کارت 621986********6333\nبه مبلغ 250,000 ریال\nاز کارت 603799********1234",
     25000, "1234"),
    ("ملت تومان",
     "بانک ملت: واریز به کارت 6219-86**-****-6333 به مبلغ 50,000 تومان از کارت 6104-33**-**-9876",
     50000, "9876"),
    ("ارقام فارسی",
     "بانک ملت واریز به کارت ۶۲۱۹۸۶******۶۳۳۳ به مبلغ ۱,۰۰۰,۰۰۰ ریال از کارت ۵۰۲۲۲۹******۴۵۶۷",
     100000, "4567"),
    ("کارت ۱۶ رقمی پیوسته",
     "واریز به کارت 6219861921426333 به مبلغ 15,000 ریال از کارت 5859831111223334",
     1500, "3334"),
    ("بدون کارت فرستنده",
     "واریز به کارت 6219861921426333 مبلغ 15,000 ریال",
     1500, None),
    ("کارت مقصد متفاوت",
     "واریز به کارت 6037991111111111 به مبلغ 100,000 ریال از کارت 6219861921426333",
     None, None),
    ("پیامک انتقال خروجی",
     "بانک ملت: انتقال از کارت 621986********6333 به کارت 603799********9999 به مبلغ 100,000 ریال",
     None, None),
    ("کد تایید",
     "بانک ملت کد تایید: 448211 برای ورود به اینترنت بانک",
     None, None),
    ("بلو واریز واقعی",
     "بلو\nواریز پول\n ایوب عزیز، 560,000 ریال به حساب شما نشست.\n موجودی: 10,639,905 ریال\n۱۷:۵۷\n۱۴۰۵.۰۷.۰۷",
     56000, None),
    ("بلو فرستنده معتبر بدون امضا",
     "واریز پول\n ایوب عزیز، 1,200,000 ریال به حسابت نشست.\nموجودی: 11,000,000 ریال",
     120000, None, "0999 998 7641"),
    ("بلو برداشت (نادیده)",
     "بلو\nبرداشت پول\n ایوب عزیز، 120,000 ریال از حسابت خارج شد.\n موجودی: 10,000,000 ریال",
     None, None, "09999987641"),
    ("ملی واریز واقعی (نمونه کاربر)",
     "حساب9046710658\nواریز100,000\nمانده159,622\n05/08/08-02:10",
     10000, None),
    ("ملی با فاصله و دونقطه",
     "حساب: 9046710658\nواریز: 500,000\nمانده: 700,000\n05/08/08-14:22",
     50000, None),
    ("ملی با کلمه ریال",
     "حساب9046710658 واریز250,000 ریال مانده400,000",
     25000, None),
    ("ملی برداشت (نادیده)",
     "حساب9046710658\nبرداشت100,000\nمانده59,622\n05/08/08-02:10",
     None, None),
    ("ملی حساب متفاوت (نادیده)",
     "حساب9999888877\nواریز100,000\nمانده159,622\n05/08/08-02:10",
     None, None),
]


def selftest():
    ok = True
    for s in SAMPLES:
        name, body, exp_toman, exp_tail = s[0], s[1], s[2], s[3]
        sender = s[4] if len(s) > 4 else ""
        p = parse_deposit(body, sender)
        if exp_toman is None:
            good = p is None
            print(f"[{'PASS' if good else 'FAIL'}] {name} -> expect None got {p}")
            ok = ok and good
        else:
            good = bool(p) and p["toman"] == exp_toman and (
                exp_tail is None or p["sender_tail"] == exp_tail)
            print(f"[{'PASS' if good else 'FAIL'}] {name} -> {p}")
            ok = ok and good
    print("SELFTEST", "OK" if ok else "FAILED")
    return 0 if ok else 1


def main():
    if "--selftest" in os.sys.argv:
        raise SystemExit(selftest())
    con = my_conn()
    con.close()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    threading.Thread(target=rematch_loop, daemon=True).start()
    log(f"autocard v3 started on 0.0.0.0:{PORT} dest_tails={sorted(DEST_TAILS)} "
        f"dest_account={DEST_ACCOUNT or '-'} melli_unit={MELLI_UNIT} "
        f"window={WINDOW_HOURS}h rematch every {REMATCH_SECS}s "
        f"strict_tail=yes admin_endpoints=yes")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
