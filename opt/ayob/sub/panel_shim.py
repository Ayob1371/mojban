#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""پنل شیم موج‌بان v2 — پروکسی شفاف به پنل واقعی ترکیه + fallback محلی

تاریخچه:
  v1: پنل TR از دسترس خارج شده بود؛ فروشگاه به این شیم محلی وصل شد و کاربران
      فقط در panel_shim_store.json ساخته می‌شدند (از دید اپ مدیریت پنهان).
  v2: اتصال IR→TR برقرار است؛ این شیم حالا «پروکسی» پنل واقعی است:
      - هر درخواست اول به پنل واقعی https://64.49.13.130:8443 می‌رود
      - اگر پنل واقعی در دسترس نبود، محلی می‌سازد و در صف همگام‌سازی می‌گذارد
      - reconciler هر ۵ دقیقه کاربرانِ unsynced را با همان uuid به پنل واقعی می‌پوشد
        (پنل بعد از ساخت، xray ترکیه + کلون + ایران + فرانسه + آلمان را خودش همگام می‌کند)

همان API که فروشگاه انتظار دارد:
  POST /api/login  {username,password} -> {access_token}
  POST /api/users  {name,traffic_limit_gb,...} -> {uuid,id,sub_link}
  GET  /api/users                       -> {users:[...]}
"""
import json, ssl, subprocess, hashlib, os, time, threading, urllib.request, urllib.error
import uuid as uuidlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ENV_FILE = "/opt/avang/env"
STORE = "/opt/ayob/sub/panel_shim_store.json"
LOG = "/opt/ayob/sub/panel_shim.log"
LISTEN = ("127.0.0.1", 18443)
REAL_PANEL_URL = os.environ.get("REAL_PANEL_URL", "https://64.49.13.130:8443")
UPSTREAM_TIMEOUT = 12          # کمتر از timeout 15s کلاینت فروشگاه
SESSION_TTL = 1800             # کش توکن پنل واقعی: ۳۰ دقیقه
RECONCILE_EVERY = 300          # چرخه پوش کاربران unsynced: ۵ دقیقه

_lock = threading.Lock()
_session = {"token": None, "exp": 0.0}
_health = {"real_panel": "unknown", "last_check": 0.0}


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}"
    try:
        with open(LOG, "a") as f: f.write(line + "\n")
    except Exception:
        pass
    print(line, flush=True)


def load_env():
    env = {}
    with open(ENV_FILE) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def load_store():
    try:
        return json.load(open(STORE))
    except Exception:
        return {"next_id": 100, "users": []}


def save_store(s):
    tmp = STORE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, indent=1)
    os.replace(tmp, STORE)


# ═══════════════ پرووژن گیت ایران+آلمان ═══════════════

def provision(uuid_str):
    """uuid را روی گیت ایران+آلمان پرووژن می‌کند (پس‌زمینه؛ تایمر uuid-sync هم پشتیبان است)"""
    def _run():
        try:
            p = subprocess.run(["python3", "/opt/ayob/scripts/uuid_sync.py", "--one", uuid_str],
                               capture_output=True, text=True, timeout=150)
            log(f"provision {uuid_str[:8]}.. rc={p.returncode} {p.stdout.strip()[-120:]}")
        except Exception as e:
            log(f"provision {uuid_str[:8]}.. EXC {e}")
    threading.Thread(target=_run, daemon=True).start()


# ═══════════════ کلاینت پنل واقعی ═══════════════

def _upstream(method, path, body=None, token=None, timeout=UPSTREAM_TIMEOUT):
    """یک درخواست HTTPS به پنل واقعی؛ خروجی (status, dict)"""
    url = REAL_PANEL_URL.rstrip("/") + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        raw = r.read().decode(errors="replace")
        return r.status, (json.loads(raw) if raw.strip() else {})


def panel_token(force=False):
    """توکن ادمین پنل واقعی (کش ۳۰ دقیقه)"""
    now = time.time()
    if not force and _session["token"] and _session["exp"] > now:
        return _session["token"]
    env = load_env()
    st, resp = _upstream("POST", "/api/login",
                         {"username": env.get("PANEL_ADMIN_USER", ""),
                          "password": env.get("PANEL_ADMIN_PASS", "")})
    if st != 200 or not resp.get("access_token"):
        raise RuntimeError(f"panel login status={st}")
    _session["token"] = resp["access_token"]
    _session["exp"] = now + SESSION_TTL
    return _session["token"]


def panel_call(method, path, body=None, retry_login=True):
    """فراخوانی پنل واقعی با سشن خودکار؛ روی 401 یک‌بار لاگین مجدد"""
    tok = panel_token()
    try:
        st, resp = _upstream(method, path, body, token=tok)
    except urllib.error.HTTPError as e:
        if e.code == 401 and retry_login:
            tok = panel_token(force=True)
            st, resp = _upstream(method, path, body, token=tok)
        else:
            st, resp = e.code, _safe_json(e)
    _health["real_panel"] = "up" if st < 500 else f"http{st}"
    _health["last_check"] = time.time()
    return st, resp


def _safe_json(e):
    try:
        return json.loads(e.read().decode(errors="replace") or "{}")
    except Exception:
        return {"detail": str(e)}


def panel_down(exc):
    _health["real_panel"] = "down"
    _health["last_check"] = time.time()
    log(f"real panel unreachable: {exc}")


# ═══════════════ reconciler: پوش کاربران unsynced ═══════════════

def reconcile_once():
    """همه کاربران محلیِ unsynced را با همان uuid به پنل واقعی می‌پوشد"""
    s = load_store()
    pending = [u for u in s.get("users", [])
               if not u.get("synced") and "selftest" not in (u.get("name") or "")]
    if not pending:
        return 0
    try:
        panel_token()
    except Exception as e:
        panel_down(e)
        return 0
    pushed = 0
    for u in pending:
        body = {
            "name": u.get("name", ""),
            "traffic_limit_gb": u.get("traffic_limit_gb", 0),
            "expiry_days": u.get("expiry_days", 0),
            "max_devices": u.get("max_devices", 1),
            "plan_kind": u.get("plan_kind", ""),
            "plan_name": u.get("plan_name", ""),
            "uuid": u.get("uuid", ""),
        }
        try:
            st, resp = panel_call("POST", "/api/users", body)
            if st in (200, 409):  # 409 = از قبل در پنل هست
                with _lock:
                    s = load_store()
                    for rec in s.get("users", []):
                        if rec.get("uuid") == u.get("uuid"):
                            rec["synced"] = 1
                            rec["panel_id"] = resp.get("id") if st == 200 else rec.get("panel_id")
                    save_store(s)
                pushed += 1
                log(f"reconcile push {u.get('name')} uuid={u.get('uuid','')[:8]}.. "
                    f"{'created id=' + str(resp.get('id')) if st == 200 else 'already-in-panel(409)'}")
            else:
                log(f"reconcile push {u.get('name')} FAILED http{st}: {str(resp)[:150]}")
        except Exception as e:
            panel_down(e)
            break
    return pushed


def reconciler_loop():
    time.sleep(8)  # فرصت بالا آمدن سرویس
    while True:
        try:
            n = reconcile_once()
            if n:
                log(f"reconciler: pushed {n} user(s)")
        except Exception as e:
            log(f"reconciler EXC {e}")
        time.sleep(RECONCILE_EVERY)


# ═══════════════ HTTP ═══════════════

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MojbanPanelShim/2.0"

    def log_message(self, *a): pass

    def _json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw.decode() or "{}")
        except Exception:
            return {}

    def _authed(self):
        auth = self.headers.get("Authorization", "")
        return auth.startswith("Bearer ") and len(auth) > 7

    def _mirror(self, rec):
        with _lock:
            s = load_store()
            if not any(x.get("uuid") == rec.get("uuid") for x in s.get("users", [])):
                s.setdefault("users", []).append(rec)
                save_store(s)

    def do_GET(self):
        if self.path == "/health":
            return self._json(200, {"ok": True, "real_panel": _health["real_panel"]})
        if self.path.rstrip("/") == "/api/users":
            if not self._authed():
                return self._json(401, {"detail": "unauthorized"})
            try:
                st, resp = panel_call("GET", "/api/users")
                if st == 200 and "users" in resp:
                    return self._json(200, resp)
                log(f"GET /api/users upstream http{st} — fallback local")
            except Exception as e:
                panel_down(e)
            s = load_store()
            return self._json(200, {"users": s.get("users", [])})
        return self._json(404, {"detail": "not found"})

    def do_POST(self):
        path = self.path.rstrip("/")

        if path == "/api/login":
            b = self._body()
            env = load_env()
            if b.get("username") == env.get("PANEL_ADMIN_USER") and \
               b.get("password") == env.get("PANEL_ADMIN_PASS", ""):
                try:
                    st2, resp2 = _upstream("POST", "/api/login", b)
                    if st2 == 200 and resp2.get("access_token"):
                        _session["token"] = resp2["access_token"]
                        _session["exp"] = time.time() + SESSION_TTL
                        _health["real_panel"] = "up"
                        _health["last_check"] = time.time()
                        return self._json(200, resp2)
                    log(f"upstream login http{st2} — shim token issued")
                except Exception as e:
                    panel_down(e)
                tok = "shim-" + hashlib.sha256(
                    f"{b.get('username')}:{b.get('password')}".encode()).hexdigest()[:24]
                return self._json(200, {"access_token": tok, "token_type": "bearer"})
            log(f"login FAIL user={b.get('username')}")
            return self._json(401, {"detail": "bad credentials"})

        if path == "/api/users":
            if not self._authed():
                return self._json(401, {"detail": "unauthorized"})
            b = self._body()

            # ── مسیر اصلی: فوروارد به پنل واقعی ──
            try:
                st, resp = panel_call("POST", "/api/users", b)
                if st == 200 and resp.get("uuid") and resp.get("sub_link"):
                    self._mirror({
                        "id": resp.get("id"), "uuid": resp.get("uuid"),
                        "name": b.get("name", ""),
                        "traffic_limit_gb": b.get("traffic_limit_gb", 0),
                        "expiry_days": b.get("expiry_days", 0),
                        "max_devices": b.get("max_devices", 1),
                        "plan_kind": b.get("plan_kind", ""),
                        "plan_name": b.get("plan_name", ""),
                        "used_gb": 0, "created_at": int(time.time()), "synced": 1,
                    })
                    provision(resp["uuid"])
                    log(f"proxied create '{b.get('name','')}' -> panel id={resp.get('id')} "
                        f"uuid={resp['uuid'][:8]}..")
                    return self._json(200, resp)
                log(f"create upstream http{st} {str(resp)[:150]} — local fallback")
            except Exception as e:
                panel_down(e)

            # ── fallback محلی (پنل واقعی در دسترس نیست) ──
            u = str(uuidlib.uuid4())
            with _lock:
                s = load_store()
                pid = s.get("next_id", 100); s["next_id"] = pid + 1
                rec = {
                    "id": pid, "uuid": u, "name": b.get("name", ""),
                    "traffic_limit_gb": b.get("traffic_limit_gb", 0),
                    "expiry_days": b.get("expiry_days", 0),
                    "max_devices": b.get("max_devices", 1),
                    "plan_kind": b.get("plan_kind", ""), "plan_name": b.get("plan_name", ""),
                    "used_gb": 0, "created_at": int(time.time()), "synced": 0,
                }
                s.setdefault("users", []).append(rec)
                save_store(s)
            provision(u)
            log(f"local create id={pid} name={b.get('name','')} (pending push)")
            return self._json(200, {
                "id": pid, "uuid": u,
                "sub_link": f"https://mojban.ir/sub/{u}",
                "status_link": f"https://mojban.ir/sub/{u}",
                "name": rec["name"], "status": "active",
            })

        return self._json(404, {"detail": "not found"})


if __name__ == "__main__":
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain("/opt/ayob/sub/shim.crt", "/opt/ayob/sub/shim.key")
    srv = ThreadingHTTPServer(LISTEN, H)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=reconciler_loop, daemon=True).start()
    log(f"panel-shim v2 up on {LISTEN} (proxy -> {REAL_PANEL_URL})")
    srv.serve_forever()
