#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""سرویس ساب موج‌بان v4 — نام بدون کد + ریمارک مسیر-اول (پرچم‌ها همیشه دیده می‌شوند)
GET /sub/<subUuid> → base64(vless links) + Subscription-Userinfo
پورت 127.0.0.1:8077

تغییرات v4 نسبت به v3:
  ۱) نام کاربر تمیز می‌شود: mojban-forough_gh1759-b0b73c → forough_gh1759 (حذف کامل کد)
  ۲) ریمارک: مسیر/پرچم در ابتدای نام گره — مثال:  IR>🇹🇷 • forough_gh1759 • 💎0.0/300GB • ⏳∞
     (قبلاً مسیر آخرِ ریمارک طولانی بود و در کلاینت بریده می‌شد)
  ۳) برچسب زنجیره اصلی اصلاح شد: خروجی واقعی ایستانبول است (تأیید E2E) → IR>🇹🇷
  ۴) ترتیب: هر دو زنجیره ایران اول، بعد خانواده CF، بعد مستقیم‌ها
"""
import base64, json, re, sqlite3, time, urllib.parse, uuid as uuidlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB_RO = "file:/opt/avang/data/app.db?mode=ro"
LISTEN = ("127.0.0.1", 8077)

# ---------- گیت ایران (ورودی اصلی) ----------
IR_HOST = "ir.ayob1371.ir"
IR_PUB  = "Hdfan8ZfsI1sywNXMlqn72Bsm07wjAcbTZLC1jsEVUI"
IR_SID  = "90c35f5d"
SNI_IR  = "aparat.com"

# ---------- خروجی‌ها ----------
CF_DOMAIN = "kaveh.ayob1371.ir"          # فرانت کلادفلر → nginx ترکیه
CF_WS_PORT  = 2053
CF_WS2_PORT = 2083
CF_CLEAN_IPS = ["104.17.0.1", "104.16.0.1"]   # لبه‌های تمیز CF (تست TLS از داخل ایران 2026-11-12)
CF_WS_PATH    = "/cdn-w7k2"
CF_XH_PATH    = "/xh-9k4m7q"             # → TR xhttp 8081
CF_XH_FR_PATH = "/xh-fr-9k4m7q"          # → TR xhttp-fr 8082 → رله فرانسه

TR_HOST = "tr.ayob1371.ir"
TR_PUB  = "s8mas8OhvyNncMrVj9jpFWAFvCg9zlzj__nqiWu7Tzo"
TR_SID  = "2ddc287f16423f96"
SNI_TR  = "aparat.com"

FR_HOST = "fr.ayob1371.ir"
FR_PUB  = "tELjJb55g3b_XIRMHr4q5ML60Y-by9IsM_WOBYQLWjI"
FR_SID  = "d520367b"
SNI_FR  = "www.samsung.com"

DE_HOST = "153.76.112.200"
DE_PUB  = "yRr7iUyrSX1gkmKRFoFx7pFGiVMlNwd0_qeU9-jgJB8"
DE_SID  = "f70e5f31"
SNI_DE  = "www.samsung.com"

XRAY_BIN = "/opt/ayob/xray/bin/xray"
XRAY_API = "127.0.0.1:10085"
IDENTITIES  = "/opt/ayob/sub/identities.json"
SHIM_STORE  = "/opt/ayob/sub/panel_shim_store.json"
NAMES_FILE  = "/opt/ayob/sub/sub_names.json"

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

# برچسب مسیر — در ابتدای ریمارک قرار می‌گیرد (پرچم همیشه دیده می‌شود)
ROUTE_LABELS = {
    "chain-de":    "IR>🇹🇷",           # زنجیره اصلی گیت → خروجی ترکیه (تأیید E2E 2026-11-23)
    "chain-irl-de": "IR>🇩🇪",          # زنجیرهٔ مستقیم ایران→آلمان با هویت de
    "chain":       "IR>🇹🇷 اختصاصی",   # با هویت اختصاصی (تفکیک مصرف)
    "chain-fr":    "IR>🇫🇷",
    "cf-xh":     "CF>🇹🇷 XH",
    "cf-xh-fr":  "CF>🇫🇷 XH",
    "cf":        "CF>🇹🇷",
    "direct-tr": "🇹🇷 مستقیم",
    "direct-fr": "🇫🇷 مستقیم",
    "direct-de": "🇩🇪 مستقیم",
}

_xray_cache = {"ts": 0.0, "rows": {}}
_gate_cache = {"ts": 0.0, "uuids": set()}
_ident_cache = {"ts": 0.0, "map": {}}
_shim_cache = {"ts": 0.0, "map": {}}
_names_cache = {"ts": 0.0, "map": {}}


def clean_name(n):
    """حذف کامل کد از نام: mojban-forough_gh1759-b0b73c → forough_gh1759"""
    n = str(n or "").strip()
    n = re.sub(r"^mojban-", "", n)
    n = re.sub(r"-[0-9a-f]{6,}$", "", n)
    n = n.strip(" -_")
    return n or "موج‌بان"


def gate_uuids():
    """uuid های روی گیت‌های ایران (برای کاربران قدیمی خارج از دیتابیس فروشگاه)"""
    now = time.time()
    if now - _gate_cache["ts"] < 60:
        return _gate_cache["uuids"]
    ids = set()
    try:
        d = json.load(open("/opt/ayob/xray/config/config.json"))
        for ib in d.get("inbounds", []):
            for cl in ib.get("settings", {}).get("clients", []):
                i = cl.get("id", "")
                if UUID_RE.match(i):
                    ids.add(i.lower())
    except Exception:
        pass
    _gate_cache["ts"] = now
    _gate_cache["uuids"] = ids
    return ids


def identities():
    """نقشه uuid کاربر → هویت‌های زنجیره ({p8, fr, tr})"""
    now = time.time()
    if now - _ident_cache["ts"] < 60:
        return _ident_cache["map"]
    m = {}
    try:
        m = json.load(open(IDENTITIES))
    except Exception:
        pass
    _ident_cache["ts"] = now
    _ident_cache["map"] = m
    return m


def shim_names():
    """نام کاربران فروشگاه از shim (mojban-xxxx-xxxxxx) — با clean_name تمیز می‌شود"""
    now = time.time()
    if now - _shim_cache["ts"] < 60:
        return _shim_cache["map"]
    m = {}
    try:
        s = json.load(open(SHIM_STORE))
        for u in s.get("users", []):
            if u.get("uuid"):
                m[str(u["uuid"]).lower()] = clean_name(u.get("name"))
    except Exception:
        pass
    _shim_cache["ts"] = now
    _shim_cache["map"] = m
    return m


def sub_names():
    """نام‌های کاربران از دیتابیس پنل قدیمی — با clean_name تمیز می‌شود"""
    now = time.time()
    if now - _names_cache["ts"] < 60:
        return _names_cache["map"]
    m = {}
    try:
        raw = json.load(open(NAMES_FILE))
        for k, v in raw.items():
            m[str(k).lower()] = clean_name(v)
    except Exception:
        pass
    _names_cache["ts"] = now
    _names_cache["map"] = m
    return m


def xray_usage():
    """مصرف هر کاربر از stats خود xray ایران (ایمیل گیت‌ها: <uuid>@user.ir)"""
    now = time.time()
    if now - _xray_cache["ts"] < 60:
        return _xray_cache["rows"]
    rows = {}
    try:
        import subprocess
        p = subprocess.run(
            [XRAY_BIN, "api", "statsquery", "--server=" + XRAY_API, "-pattern", "user>>"],
            capture_output=True, timeout=8)
        d = json.loads(p.stdout.decode(errors="replace") or "{}")
        for st in d.get("stat", d.get("stats", [])):
            name = st.get("name", "")
            parts = [x for x in name.split(">") if x]
            if len(parts) == 4 and parts[0] == "user" and parts[2] == "traffic" \
                    and parts[3] in ("uplink", "downlink") and parts[1].endswith("@user.ir"):
                uid = parts[1][: -len("@user.ir")].lower()
                rows.setdefault(uid, 0)
                rows[uid] += int(st.get("value", 0))
    except Exception:
        pass
    _xray_cache["ts"] = now
    _xray_cache["rows"] = rows
    return rows


def db_read():
    try:
        db = sqlite3.connect(DB_RO, uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        return db
    except Exception:
        db = sqlite3.connect("/opt/avang/data/app.db", timeout=5)
        db.row_factory = sqlite3.Row
        return db


def fr_uuid(p8: str) -> str:
    """هویت زنجیره فرانسه — همان فرمول پنل قدیمی (uuid5 ayob-fr)"""
    return str(uuidlib.uuid5(uuidlib.NAMESPACE_URL, "ayob-fr:" + p8))


def build_remark(name: str, used: int, total: int, exp_ms, route: str, blocked: bool = False) -> str:
    """v4: مسیر/پرچم در ابتدای ریمارک تا در کلاینت همیشه دیده شود"""
    route_part = ROUTE_LABELS.get(route, route)
    if blocked:
        if total and total > 0 and used >= total:
            return f"⛔ {route_part} • {name} — حجم به پایان رسیده • تمدید: mojban.ir"
        if exp_ms:
            try:
                if int(exp_ms) < int(time.time() * 1000):
                    return f"⌛ {route_part} • {name} — اشتراک منقضی شده • تمدید: mojban.ir"
            except Exception:
                pass
        return f"🔴 {route_part} • {name} — اشتراک غیرفعال، تمدید کنید"
    if total and total > 0:
        volume_part = f"💎{round(used / 1024**3, 1)}/{round(total / 1024**3):.0f}GB"
        pct = used / total * 100
        if pct >= 95:
            warn = f" ⚠️{pct:.0f}%"
        elif pct >= 80:
            warn = f" ⚠️{pct:.0f}%"
        else:
            warn = ""
    else:
        volume_part = f"💎{round(used / 1024**3, 1)}/∞"
        warn = ""
    if exp_ms:
        try:
            days = max(int((int(exp_ms) / 1000 - time.time()) // 86400), 0)
            time_part = f"⏳{days}روز"
        except Exception:
            time_part = ""
    else:
        time_part = "⏳∞"
    return f"{route_part} • {name} • {volume_part}{warn} • {time_part}"


def reality_link(host, port, uid, sni, pbk, sid, rem):
    """build_chain_link پنل قدیمی — fp=firefox و spx=/"""
    q = (f"encryption=none&type=tcp&security=reality&pbk={pbk}&fp=firefox&sni={sni}"
         f"&sid={sid}&spx=%2F&flow=xtls-rprx-vision")
    return f"vless://{uid}@{host}:{port}?{q}#{urllib.parse.quote(rem)}"


def cf_ws_link(uid, rem, port=CF_WS_PORT, host=None):
    """ws پشت کلادفلر (host= برای واریانت IP تمیز)"""
    addr = host or CF_DOMAIN
    path = urllib.parse.quote(CF_WS_PATH, safe="")
    return (f"vless://{uid}@{addr}:{port}?encryption=none&type=ws&security=tls"
            f"&path={path}&host={CF_DOMAIN}&sni={CF_DOMAIN}&fp=chrome&alpn=http%2F1.1"
            f"#{urllib.parse.quote(rem)}")


def cf_xh_link(uid, rem, fr=False):
    """xhttp پشت کلادفلر"""
    path = urllib.parse.quote(CF_XH_FR_PATH if fr else CF_XH_PATH, safe="")
    return (f"vless://{uid}@{CF_DOMAIN}:{CF_WS_PORT}?encryption=none&type=xhttp&security=tls"
            f"&path={path}&host={CF_DOMAIN}&sni={CF_DOMAIN}&fp=chrome&mode=auto"
            f"#{urllib.parse.quote(rem)}")


def build_links(uuid, name, used, total, exp_ms, blocked=False):
    """v4 — ترتیب: زنجیره‌های ایران اول، بعد CF، بعد مستقیم"""
    def r(route):
        return build_remark(name, used, total, exp_ms, route, blocked)

    links = [
        # ۱) زنجیره اصلی گیت ایران (خروجی: ترکیه — تأیید E2E)
        reality_link(IR_HOST, 443, uuid, SNI_IR, IR_PUB, IR_SID, r("chain-de")),
    ]
    # ۲) زنجیرهٔ مستقیم ایران→آلمان — هویت de مثل الگوی fr (وقتی روی گیت پرووژن شده باشد)
    de_uuid = str(uuidlib.uuid5(uuidlib.NAMESPACE_URL, "ayob-de:" + uuid))
    if de_uuid.lower() in gate_uuids():
        links.append(reality_link(IR_HOST, 443, de_uuid, SNI_IR, IR_PUB, IR_SID, r("chain-irl-de")))
    # ۳) زنجیره فرانسه — 2026-12-04 حذف شد (سرور فرانسه کنار گذاشته شد)
    # ۴) زنجیره ترکیه با هویت اختصاصی — فقط برای کاربرانی که هویت دارند (تفکیک مصرف)
    tr_id = str((identities().get(uuid.lower()) or {}).get("tr") or "")
    if tr_id and UUID_RE.match(tr_id):
        links.append(reality_link(IR_HOST, 443, tr_id, SNI_IR, IR_PUB, IR_SID, r("chain")))
    # ۴) خانواده کلادفلر (ضد-DPI) — وقتی reality گیر فیلترینگ است
    links += [
        cf_xh_link(uuid, r("cf-xh")),
    ]
    # ۶) خانواده مستقیم — بدون عبور از ایران
    links += [
        reality_link(TR_HOST, 443, uuid, SNI_TR, TR_PUB, TR_SID, r("direct-tr")),
        reality_link(DE_HOST, 443, uuid, SNI_DE, DE_PUB, DE_SID, r("direct-de")),
    ]
    return links


class H(BaseHTTPRequestHandler):
    server_version = "MojbanSub/4.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _text(self, code, body):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        parts = path.strip("/").split("/")
        if len(parts) >= 2 and parts[0] == "sub" and UUID_RE.match(parts[1]):
            self.serve_sub(parts[1])
        elif path == "/health":
            self._text(200, "ok")
        else:
            self._text(404, "کاربر یافت نشد")

    def do_HEAD(self):
        """برخی کلاینت‌ها قبل از GET یک HEAD می‌زنند — بدون بدنه پاسخ بده"""
        path = self.path.split("?")[0]
        parts = path.strip("/").split("/")
        if len(parts) >= 2 and parts[0] == "sub" and UUID_RE.match(parts[1]):
            u = parts[1].lower()
            ok = u in gate_uuids()
            if not ok:
                try:
                    db = db_read()
                    row = db.execute(
                        "select status from Subscription where subUuid=?", (parts[1],)).fetchone()
                    db.close()
                    ok = bool(row)
                except Exception:
                    ok = False
            self.send_response(200 if ok else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif path == "/health":
            self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()
        else:
            self.send_response(404); self.send_header("Content-Length", "0"); self.end_headers()

    def serve_sub(self, sub_uuid):
        sub_uuid = sub_uuid.lower()
        row = None
        try:
            db = db_read()
            row = db.execute(
                "select subUuid,status,quotaBytes,usedBytes,expiresAt,name from Subscription "
                "where subUuid=?", (sub_uuid,)).fetchone()
            db.close()
        except Exception:
            self._text(500, "db error")
            return

        if row is not None:
            name = (sub_names().get(sub_uuid) or shim_names().get(sub_uuid)
                    or clean_name(row["name"]))
            used = int(row["usedBytes"] or 0)
            total = int(row["quotaBytes"] or 0)
            exp = row["expiresAt"]
            active = str(row["status"] or "").upper() in ("ACTIVE", "TRIAL")
            expired = bool(exp) and int(exp) < int(time.time() * 1000)
            blocked = not (active and not expired)
            if not blocked:
                used = max(used, xray_usage().get(sub_uuid, 0))
        else:
            # کاربران قدیمیِ خارج از دیتابیس فروشگاه — ساب از روی گیت
            if sub_uuid not in gate_uuids():
                self._text(404, "کاربر یافت نشد")
                return
            name = sub_names().get(sub_uuid) or shim_names().get(sub_uuid) or "موج‌بان"
            used = xray_usage().get(sub_uuid, 0)
            total = 0
            exp = None
            blocked = False

        links = build_links(sub_uuid, name, used, total, exp, blocked)
        payload = base64.b64encode(("\n".join(links)).encode()).decode()
        info = ["upload=0", f"download={used}"]
        if total > 0:
            info.append(f"total={total}")
        info.append("expire=1" if blocked else (f"expire={int(int(exp) / 1000)}" if exp else ""))
        ui = "; ".join([x for x in info if x])
        safe_name = str(name).replace('"', "'")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Subscription-Userinfo", ui)
        self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload.encode())


if __name__ == "__main__":
    srv = ThreadingHTTPServer(LISTEN, H)
    print("mojban sub-server v4.1 on " + LISTEN[0] + ":" + str(LISTEN[1]))
    srv.serve_forever()
