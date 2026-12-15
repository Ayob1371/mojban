#!/data/data/com.termux/files/usr/bin/env bash
# =====================================================================
# نصاب «فورواردر پیامک واریز موج‌بان» — برای گوشی جدید (Termux)
# کاری که می‌کند: پیامک‌های واریز بانک را می‌خواند و به سرور موج‌بان
# (autocard) می‌فرستد تا شارژ کیف پول کاربران خودکار تأیید شود.
# اجرا:  bash install_sms_autocard.sh
# =====================================================================
set -e
PREFIX=${PREFIX:-/data/data/com.termux/files/usr}
export PATH="$PREFIX/bin:$PATH"
FWDIR="$HOME/.smsfw"
SVC="$PREFIX/var/service/smsfw"

echo "=== [1/5] نصب بسته‌ها (termux-api، python، termux-services)"
pkg install -y termux-api python termux-services >/dev/null 2>&1 || {
  apt update -y >/dev/null 2>&1
  pkg install -y termux-api python termux-services
}
command -v termux-sms-list >/dev/null && command -v python3 >/dev/null && command -v sv >/dev/null \
  && echo "    بسته‌ها OK" || { echo "    ❌ نصب بسته‌ها ناموفق — اینترنت Termux را چک کنید"; exit 1; }

echo "=== [2/5] گرفتن مجوز پیامک (یک پنجرهٔ اندروید باز می‌شود — Allow بزنید)"
if ! termux-sms-list -l 1 >/dev/null 2>&1; then
  echo "    ❌ اجازهٔ پیامک داده نشد. از تنظیمات اندروید: Apps → Termux:API → Permissions → SMS → Allow، بعد دوباره نصاب را اجرا کنید"
  exit 1
fi
echo "    مجوز پیامک OK"

echo "=== [3/5] نوشتن فورواردر"
mkdir -p "$FWDIR"
cat > "$FWDIR/smsfw.py" <<'FWPYEOF'
#!/data/data/com.termux/files/usr/bin/env python3
# -*- coding: utf-8 -*-
"""smsfw.py — فورواردر پیامک واریز (سمت گوشی) برای autocard موج‌بان.

هر ۲۰ ثانیه آخرین پیامک‌های inbox را می‌خواند؛ فقط پیامک‌هایی که کلیدواژهٔ
واریز/ايداع/نشست دارند یا از فرستنده‌های بانکی لیست‌شده هستند به وبهوک سرور
پست می‌شوند (server خودش پارس و مچ می‌کند). dedup با hash + فایل state.
"""
import hashlib
import json
import os
import re
import subprocess
import time
import urllib.request

HOOK = "http://109.68.217.76:8787/hook"
TOKEN = "b3147aec13777c9ff0e6cd07c8a7ca1907356a210bf972bc"
FWDIR = os.path.expanduser("~/.smsfw")
STATE = os.path.join(FWDIR, "state")
LOG = os.path.join(FWDIR, "smsfw.log")

# کلیدواژه‌های واریز (فارسی/عربی) + علامت بلو
KEY_RE = re.compile(r"واریز|وريز|ايداع|نشست")
# فرستنده‌های بانکی که همیشه فوروارد می‌شوند (در لاگ سرور دیده شده‌اند)
BANK_SENDERS = {"DIGIPAY", "+989170916448", "+985000310403", "5000310403", "9170916448"}

POLL_SECS = 20
LOOKBACK = 30          # چند پیامک آخر هر بار بررسی شود
STATE_CAP = 3000


def log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    print(line, flush=True)


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return set(x.strip() for x in f if x.strip())
    except Exception:
        return set()


def save_state(seen):
    try:
        if len(seen) > STATE_CAP:
            keep = sorted(seen)[-STATE_CAP:]
            seen.clear(); seen.update(keep)
        with open(STATE, "w", encoding="utf-8") as f:
            f.write("\n".join(seen))
    except Exception:
        pass


def post_sms(sender, text):
    body = json.dumps({"from": sender, "text": text}).encode("utf-8")
    req = urllib.request.Request(
        HOOK, data=body,
        headers={"Content-Type": "application/json", "X-Token": TOKEN},
        method="POST")
    try:
        r = urllib.request.urlopen(req, timeout=15)
        return r.status, r.read().decode("utf-8", "replace")[:200]
    except Exception as e:
        code = getattr(e, "code", None)
        detail = ""
        if hasattr(e, "read"):
            try:
                detail = e.read().decode("utf-8", "replace")[:200]
            except Exception:
                pass
        return code or 0, detail or str(e)


def poll_once(seen):
    try:
        out = subprocess.run(["termux-sms-list", "-t", "inbox", "-l", str(LOOKBACK)],
                             capture_output=True, text=True, timeout=30)
        msgs = json.loads(out.stdout or "[]")
    except Exception as e:
        log("sms-list error: %r" % (e,))
        return
    if not isinstance(msgs, list):
        return
    for m in reversed(msgs):  # قدیمی‌ترین اول
        sender = str(m.get("number") or "")
        body = str(m.get("body") or "")
        ts = str(m.get("date_sent") or m.get("date") or "")
        mid = hashlib.md5(("%s|%s|%s" % (sender, ts, body)).encode("utf-8")).hexdigest()
        if mid in seen:
            continue
        if not (KEY_RE.search(body) or sender in BANK_SENDERS):
            continue  # پیامک بی‌ربط — فوروارد نمی‌شود (و در state هم ثبت نمی‌شود)
        code, resp = post_sms(sender, body)
        if code == 200:
            seen.add(mid)
            save_state(seen)
            log("sent: from=%s resp=%s" % (sender, resp))
        else:
            log("POST failed (%s): %s — دفعهٔ بعد دوباره تلاش می‌شود" % (code, resp))
            time.sleep(5)


def main():
    os.makedirs(FWDIR, exist_ok=True)
    subprocess.run(["termux-wake-lock"], capture_output=True)
    seen = load_state()
    log("smsfw started — hook=%s keywords=واریز/ايداع/نشست banks=%s" % (HOOK, ",".join(sorted(BANK_SENDERS))[:60]))
    while True:
        poll_once(seen)
        time.sleep(POLL_SECS)


if __name__ == "__main__":
    main()

FWPYEOF
chmod +x "$FWDIR/smsfw.py"
echo "    نوشته شد: $FWDIR/smsfw.py"

echo "=== [4/5] ساخت سرویس دائمی (smsfw)"
mkdir -p "$SVC/log"
cat > "$SVC/run" <<'RUNEOF'
#!/data/data/com.termux/files/usr/bin/sh
PREFIX=${PREFIX:-/data/data/com.termux/files/usr}
export PATH="$PREFIX/bin:$PATH"
exec python3 "$HOME/.smsfw/smsfw.py" 2>&1
RUNEOF
chmod +x "$SVC/run"
# نکته: runsvdir فقط در نشستِ تازهٔ ترموکس از profile بالا می‌آید؛ اگر
# termux-services همین الان نصب شده باشد، دستی بالا می‌آوریم و صبر می‌کنیم.
# sv در نشست‌های قدیمی SVDIR را ندارد — اینجا صریح ست می‌شود.
export SVDIR="$PREFIX/var/service"
pgrep -x runsvdir >/dev/null 2>&1 || { runsvdir "$PREFIX/var/service" >/dev/null 2>&1 & }
for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
  sv status smsfw >/dev/null 2>&1 && break
  sleep 1
done
sv down smsfw 2>/dev/null || true
sv up smsfw 2>/dev/null || true
sleep 2
SVSTATE=$(sv status smsfw 2>/dev/null | head -1)
echo "    سرویس: $SVSTATE"
if ! sv status smsfw >/dev/null 2>&1; then
  echo "    ⚠️ سرویس بالا نیامد — ترموکس را کامل ببندید و باز کنید، بعد بزنید: sv up smsfw"
fi

echo "=== [5/5] تست اتصال به سرور"
RESP=$(python3 - <<'PYEOF'
import json, urllib.request
body = json.dumps({"from": "INSTALLER-TEST", "text": "تست اتصال نصاب — پیامک واقعی نیست"}).encode()
req = urllib.request.Request("http://109.68.217.76:8787/hook", data=body,
    headers={"Content-Type": "application/json", "X-Token": "b3147aec13777c9ff0e6cd07c8a7ca1907356a210bf972bc"}, method="POST")
try:
    r = urllib.request.urlopen(req, timeout=15)
    print("HTTP", r.status, r.read().decode()[:120])
except Exception as e:
    print("FAIL", getattr(e, "code", ""), str(e)[:120])
PYEOF
)
case "$RESP" in
  HTTP\ 200*) echo "    ✅ اتصال به سرور OK ($RESP)" ;;
  *)          echo "    ❌ اتصال ناموفق: $RESP — اینترنت/فیلترشکن گوشی را چک کنید"; exit 1 ;;
esac

echo
echo "=== نصب کامل شد ==="
echo "  لاگ:        tail -f ~/.smsfw/smsfw.log"
echo "  وضعیت:      sv status smsfw"
echo "  توقف/روشن:  sv down smsfw | sv up smsfw"
echo
echo "  ⚠️ دو نکتهٔ مهم اندروید:"
echo "  1) تنظیمات → Battery → Termux → Unrestricted (تا در پس‌زمینه کشته نشود)"
echo "  2) برای شروع خودکار پس از ری‌استارت، اپ Termux:Boot را هم نصب کنید"
echo "     (از F-Droid) و در آن یک اسکریپت با محتوای «sv up smsfw» بگذارید."
