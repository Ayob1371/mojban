#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mojban usage sync — v3
منبع واحد حقیقت مصرف: traffic_stats.db دیمن پنل روی TR (شمارنده جمع‌شوندهٔ
IR + TR + FR + DE — بدون رقابت -reset با هیچ‌کس).

v2 (قبلی) آمار xray ایران را با -reset می‌خواند و با دیمن پنل سر همان
شمارنده‌ها جنگید → app.db کم‌شماری می‌شد و قطع سهمیه دیر می‌رسید.

v3: از IR با کلید avang_rev به TR می‌رود، جدول traffic را می‌خواند و
Subscription.usedBytes فروشگاه را (فقط صعودی) به‌روز می‌کند.
اجرا: mojban-usage-sync.timer — یا دستی: python3 usage_sync.py
"""
import json
import sqlite3
import subprocess
import time
from datetime import datetime

DB_PATH = "/opt/avang/data/app.db"
LOG_FILE = "/opt/avang/usage_sync.log"
TR_SSH = ["ssh", "-i", "/root/.ssh/avang_rev", "-o", "BatchMode=yes",
          "-o", "ConnectTimeout=12", "-o", "StrictHostKeyChecking=accept-new",
          "root@64.49.13.130"]
READ_CMD = ("python3 -c \"import sqlite3,json;c=sqlite3.connect("
            "'file:/opt/vpn-panel/traffic_stats/traffic_stats.db?mode=ro',uri=True);"
            "print(json.dumps(dict(c.execute('select email,total_bytes from traffic'))))\"")


def log(msg: str) -> None:
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass


def fetch_daemon_totals() -> dict | None:
    try:
        p = subprocess.run(TR_SSH + [READ_CMD], capture_output=True, text=True, timeout=30)
        if p.returncode != 0 or not p.stdout.strip():
            log(f"ERR daemon read rc={p.returncode} {p.stderr.strip()[:120]}")
            return None
        return json.loads(p.stdout.strip().splitlines()[-1])
    except Exception as e:
        log(f"ERR daemon fetch: {e}")
        return None


def main() -> int:
    totals = fetch_daemon_totals()
    if totals is None:
        return 1
    db = sqlite3.connect(DB_PATH, timeout=20)
    db.row_factory = sqlite3.Row
    rows = db.execute(
        "select subUuid, quotaBytes, usedBytes, status from Subscription "
        "where status in ('ACTIVE','TRIAL')").fetchall()
    updated = over = 0
    for r in rows:
        u = r["subUuid"]
        if not u:
            continue
        t = totals.get(f"{u}@user.ir")
        if t is None:
            continue
        t = int(t)
        cur = int(r["usedBytes"] or 0)
        if t > cur:
            db.execute("update Subscription set usedBytes=?, updatedAt=? where subUuid=?",
                       (t, int(time.time() * 1000), u))
            updated += 1
            cur = t
        q = int(r["quotaBytes"] or 0)
        if q > 0 and cur >= q:
            over += 1
    db.commit()
    db.close()
    log(f"SYNC-DONE updated={updated} over-quota={over} of {len(rows)} subs (source: daemon)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
