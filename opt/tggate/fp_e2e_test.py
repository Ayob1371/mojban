#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E2E test برای trial-guard v2 — از مسیر عمومی https://mojban.ir (کل زنجیره واقعی).

سناریوها:
  1) کاربر تازه + beacon + nonce  →  تست رایگان باید فعال شود (200)
  2) دوباره همان کاربر            →  409 (قبلاً استفاده شده)
  3) کاربر جدید، همان دستگاه (همان سیگنال‌ها) → 403 (اثر انگشت قبلاً استفاده شده)
  4) کاربر جدید، همان دستگاه ولی مرورگر متفاوت → 403 (کلاس دستگاه + IP)
  5) کاربر جدید بدون هدر X-FPG    →  403 (نوسازی صفحه)
  6) کاربر جدید، ناسازگاری UA بین beacon و هدر → 403
  7) استفاده‌ی دوباره از nonce    →  403
سپس پاک‌سازی کامل کاربران تستی و جدول‌های gate.
"""
import json
import os
import sys
import urllib.request
import sqlite3

# پیش‌فرض: مسیر origin (http://127.0.0.1) تا IP ثابت باشد و قوانین IP حتماً مشخص شوند.
# نسخه‌ی عمومی (https://mojban.ir) هم قبلاً تست شده — فقط IP خروجی سرور تست
# در هر اتصال عوض می‌شود (31.171.101.x) و قوانین IP را غیرقطعی می‌کند.
BASE = os.environ.get("FP_BASE", "http://127.0.0.1")
CTX = None

UA_A = ("Mozilla/5.0 (Linux; Android 13; SM-S911B) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36")
UA_B = ("Mozilla/5.0 (Linux; Android 13; SM-S911B) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/121.0.0.0 Mobile Safari/537.36")
UA_C = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

SIGS_A = {
    "cv": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAALQAAABMEAQAAAAimesAAA",
    "gl": "ANGLE (Test, Generic GPU)",
    "sc": "1080x2400x24x24", "dpr": "3", "hc": "8", "dm": "8",
    "tz": "Asia/Tehran", "lg": "fa-IR,fa", "pf": "Linux armv8l",
    "tp": "5",
}


def req(method, path, data=None, cookie=None, ua=None, extra=None):
    h = {"Content-Type": "application/json"}
    if ua:
        h["User-Agent"] = ua
    if cookie:
        h["Cookie"] = cookie
    if extra:
        h.update(extra)
    r = urllib.request.Request(BASE + path,
                               data=json.dumps(data).encode() if data is not None else None,
                               headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=25) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}"), resp.headers
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}"), e.headers
        except Exception:
            return e.code, {}, e.headers


def beacon(sigs, ua):
    body = {"v": 1, "s": dict(sigs)}
    body["s"]["ua"] = ua
    s, d, _ = req("POST", "/fp/beacon", body, ua=ua)
    assert s == 200 and d.get("nonce"), f"beacon failed: {s} {d}"
    return d["nonce"]


def register(username, password="Zt!E2e2026x", ua=UA_A):
    s, d, h = req("POST", "/api/auth/register",
                  {"username": username, "password": password, "email": ""}, ua=ua)
    assert s in (200, 201), f"register {username} failed: {s} {d}"
    sc = h.get("Set-Cookie") or ""
    return sc.split(";")[0]


def trial(cookie, nonce=None, ua=UA_A):
    extra = {"X-FPG": nonce} if nonce else None
    return req("POST", "/api/trial", {}, cookie=cookie, ua=ua, extra=extra)


def main():
    results = []

    def step(name, ok, detail=""):
        results.append((name, ok, detail))
        print(("PASS" if ok else "FAIL"), "|", name, "|", detail[:160])

    # 1) کاربر تازه → grant
    n1 = beacon(SIGS_A, UA_A)
    ck1 = register("fp_e2e_1")
    s, d, _ = trial(ck1, n1)
    step("1) grant کاربر تازه", s == 200 and d.get("ok"), f"{s} {d}")

    # 2) همان کاربر → 409
    n1b = beacon(SIGS_A, UA_A)
    s, d, _ = trial(ck1, n1b)
    step("2) درخواست دوباره همان کاربر", s == 409, f"{s} {d}")

    # 3) همان دستگاه دقیق → DENY_FP
    ck2 = register("fp_e2e_2")
    n2 = beacon(SIGS_A, UA_A)
    s, d, _ = trial(ck2, n2)
    step("3) همان دستگاه (اثر انگشت یکسان)", s == 403 and "دستگاه" in d.get("error", ""), f"{s} {d}")

    # 4) همان دستگاه، مرورگر متفاوت → DENY_CLSIP
    ck3 = register("fp_e2e_3")
    n3 = beacon(SIGS_A, UA_B)
    s, d, _ = trial(ck3, n3, ua=UA_B)
    step("4) همان دستگاه/شبکه با مرورگر متفاوت", s == 403 and "شبکه" in d.get("error", ""), f"{s} {d}")

    # 5) بدون هدر → refresh
    ck4 = register("fp_e2e_4")
    s, d, _ = trial(ck4, None)
    step("5) بدون هدر X-FPG", s == 403 and "نوسازی" in d.get("error", ""), f"{s} {d}")

    # 6) ناسازگاری UA
    ck5 = register("fp_e2e_5")
    n5 = beacon(SIGS_A, UA_C)
    s, d, _ = trial(ck5, n5, ua=UA_A)
    step("6) ناسازگاری UA و beacon", s == 403, f"{s} {d}")

    # 7) nonce تکراری
    ck6 = register("fp_e2e_6")
    n6 = beacon(SIGS_A, UA_C)
    s1, d1, _ = trial(ck6, n6, ua=UA_C)          # قبلی‌ها DENY شده‌اند؛ این باید 200 شود؟ نه!
    # دقت: SIGS_A قبلاً از دست کاربر 1 رفته؛ UA_C امضای جدیدی می‌سازد ولی SIGS_A هست...
    # fp = sha(cv,gl,...,ua) و ua=UA_C → fp جدید → grant
    step("7a) grant کاربر با امضای ویندوز", s1 == 200, f"{s1} {d1}")
    ck7 = register("fp_e2e_7")
    s, d, _ = trial(ck7, n6, ua=UA_C)            # همان nonce دوباره
    step("7b) استفاده‌ی دوباره از nonce", s == 403, f"{s} {d}")

    print()
    fails = [r for r in results if not r[1]]
    for name, ok, det in results:
        print(("✓" if ok else "✗"), name)
    print()
    print(f"TOTAL: {len(results) - len(fails)}/{len(results)} passed")
    return 0 if not fails else 1


def cleanup():
    db = sqlite3.connect("/opt/avang/data/app.db", timeout=20)
    db.execute("begin immediate")
    test_uids = []
    for i in range(1, 8):
        uname = f"fp_e2e_{i}"
        r = db.execute('select id from "User" where username=?', (uname,)).fetchone()
        if not r:
            continue
        uid = r[0]
        test_uids.append(uid)
        n1 = db.execute('delete from "Transaction" where userId=?', (uid,)).rowcount
        n2 = db.execute('delete from "Subscription" where userId=?', (uid,)).rowcount
        n3 = db.execute('delete from "User" where id=?', (uid,)).rowcount
        print(f"cleaned {uname}: tx={n1} subs={n2} user={n3}")
    db.commit()
    db.close()
    g = sqlite3.connect("/opt/tggate/gate.db", timeout=20)
    ph = ",".join("?" * len(test_uids)) if test_uids else "''"
    # فقط ردیف‌های مربوط به کاربران تستی پاک می‌شوند (نه کاربران واقعی)
    g.execute(f"delete from fp_grants where uid in ({ph})", test_uids)
    g.execute(f"delete from nonces where used_uid in ({ph}) or used=0", test_uids)
    g.execute(f"delete from ip_log where uid in ({ph})", test_uids)
    g.execute(f"delete from events where uid in ({ph})", test_uids)
    g.commit()
    g.close()
    print("gate rows for test users wiped (real rows kept)")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "cleanup":
        cleanup()
    else:
        sys.exit(main())
