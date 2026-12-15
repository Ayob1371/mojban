#!/bin/bash
# apply_iran_config.sh — دریافت کانفیگ جدید Xray ایران از stdin
# تست → نصب اتمیک → ری‌استارت فقط در صورت تغییر → بکاپ رولینگ → rollback خودکار
set -u
BIN=/opt/ayob/xray/bin/xray
CFG=/opt/ayob/xray/config/config.json
NEW=/tmp/iran_cfg_new.json
BK=/opt/ayob/backup
LOG=/tmp/iran_cfg_test.log

cat > "$NEW" 2>/dev/null || { echo "STDIN_FAIL"; exit 2; }

# اعتبارسنجی با خود باینری — هرگز کانفیگ خراب نصب نمی‌شود
"$BIN" run -test -config "$NEW" >"$LOG" 2>&1 || { echo "TEST_FAIL"; tail -5 "$LOG"; exit 3; }

# اگر محتوا عیناً همان فعلی است، ری‌استارت نکن
if cmp -s "$NEW" "$CFG"; then echo "NO_CHANGE"; rm -f "$NEW"; exit 0; fi

mkdir -p "$BK"
TS=$(date +%Y%m%d_%H%M%S)
cp "$CFG" "$BK/config_$TS.json"
# بکاپ رولینگ: حداکثر ۲۰ نسخه
ls -t "$BK"/config_*.json 2>/dev/null | tail -n +21 | xargs -r rm -f

install -m 644 "$NEW" "$CFG" && rm -f "$NEW"
systemctl restart xray
# انتظار تا ۱۲ ثانیه — sleep 1 کوتاه بود و پوش‌های سالم را START_FAIL می‌گرفت
ok=""
for i in $(seq 1 12); do
    sleep 1
    if systemctl is-active --quiet xray; then ok=1; break; fi
done
if [ -n "$ok" ]; then
    echo "APPLIED"
else
    echo "START_FAIL — rollback به کانفیگ قبلی"
    cp "$BK/config_$TS.json" "$CFG"
    systemctl restart xray
    exit 4
fi
